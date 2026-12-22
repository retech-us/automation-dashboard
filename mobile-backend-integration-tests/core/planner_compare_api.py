"""POST /api/runner/shelf_reset/planner_compare: backend planner (v2) against the AI planner, for one task.

Reads two lists from the instance: the raw action list (no version), which the AI plans from, and the version 2
list, which is the backend planner's plan. Both are saved as snapshots so the comparison can be replayed offline.
"""

import json
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from core import planner_compare, reset_ai_explain
from core.reset_sequence_api import _list_rows

REPORTS_DIR = Path(__file__).resolve().parent.parent / "test-reports"
RAW_QUERY = "limit=1000"
V2_QUERY = "limit=1000&stage=pre_photo&type=set_bay&version=2"


def raw_snapshot(task_id: Any) -> Path:
    return REPORTS_DIR / f"plan_raw_actions_task_{task_id}.json"


def shared_raw_snapshot(task_id: Any) -> Path:
    return REPORTS_DIR / f"raw_backend_actions_task_{task_id}.json"


def v2_snapshot(task_id: Any) -> Path:
    return REPORTS_DIR / f"plan_v2_actions_task_{task_id}.json"


def fetch_pages(base_url: str, token: str, task_id: Any, query: str, ssl_context=None,
                timeout: int = 40) -> Tuple[List[Dict[str, Any]], Dict[str, Any], str]:
    """Every page of one action-list request: (rows, the response fields other than results, first URL)."""
    first = f"{base_url}/api/v1/tasks/{task_id}/action-list/retailer/?{query}"
    url: Optional[str] = first
    rows: List[Dict[str, Any]] = []
    meta: Dict[str, Any] = {}
    seen = set()
    while url and url not in seen:
        seen.add(url)
        request = urllib.request.Request(url, headers={"Authorization": f"Token {token}", "Accept": "application/json"})
        with urllib.request.urlopen(request, context=ssl_context, timeout=timeout) as response:
            body = json.loads(response.read().decode("utf-8"))
        if isinstance(body, list):
            rows += body
            break
        meta = {key: value for key, value in body.items() if key != "results"}
        rows += [row for row in body.get("results") or [] if isinstance(row, dict)]
        url = urllib.parse.urljoin(base_url + "/", body["next"]) if body.get("next") else None
    return rows, meta, first


def _load(task_id: Any) -> Tuple[Optional[list], Optional[list], Dict[str, Any]]:
    raw = v2 = None
    meta: Dict[str, Any] = {}
    for path in (raw_snapshot(task_id), shared_raw_snapshot(task_id)):
        if path.exists():
            raw = json.loads(path.read_text(encoding="utf-8"))
            break
    if v2_snapshot(task_id).exists():
        document = json.loads(v2_snapshot(task_id).read_text(encoding="utf-8"))
        v2, meta = document.get("results") or [], document.get("meta") or {}
    return raw, v2, meta


def shelf_snapshot(task_id: Any) -> Path:
    return REPORTS_DIR / f"plan_shelf_task_{task_id}.json"


def shelf_to_json(products: Optional[Dict[Any, Any]]) -> Optional[list]:
    """Shelf occupancy as JSON rows: [bay, shelf, position, product fields]. JSON has no tuple keys."""
    if products is None:
        return None
    return [[*key, value] for key, value in products.items()]


def shelf_from_json(rows: Optional[list]) -> Optional[Dict[Tuple, Dict[str, str]]]:
    if rows is None:
        return None
    return {tuple(row[:3]): row[3] for row in rows}


def handle(payload: Dict[str, Any], fetch: Optional[Callable[[str], Tuple[list, dict, str]]] = None,
           shelf: Optional[Callable[[list], Optional[Dict[Tuple, Dict[str, str]]]]] = None) -> Dict[str, Any]:
    """`fetch(query)` reads one action-list request live; without it, or when it fails, the snapshots are used.

    `shelf(raw_rows)` reads the shelf occupancy the page uses (what the before photo saw). Without it, the
    occupancy saved with the snapshots is used, so the comparison sees the same occupied places as the page.
    """
    payload = payload or {}
    task_id = str(payload.get("task_id") or "").strip()
    if not task_id.isdigit():
        return {"status": "error", "message": "Give a task id."}
    started = time.time()
    source, urls, live_error = "snapshot", {}, ""
    raw = v2 = None
    meta: Dict[str, Any] = {}
    shelf_products = None
    occupancy_source = "none"
    if fetch is not None and payload.get("live", True) is not False:
        try:
            raw, _, urls["raw"] = fetch(RAW_QUERY)
            v2, meta, urls["v2"] = fetch(V2_QUERY)
            if not raw:
                raise ValueError("the instance returned no actions for this task")
            source = "live"
            REPORTS_DIR.mkdir(parents=True, exist_ok=True)
            raw_snapshot(task_id).write_text(json.dumps(raw, indent=1), encoding="utf-8")
            v2_snapshot(task_id).write_text(json.dumps({"meta": meta, "results": v2}, indent=1), encoding="utf-8")
            if shelf is not None:
                try:
                    shelf_products = shelf(raw)
                except Exception:  # the before photo is optional: the snapshot's occupancy is used instead
                    shelf_products = None
                if shelf_products is not None:
                    shelf_snapshot(task_id).write_text(json.dumps(shelf_to_json(shelf_products), indent=1), encoding="utf-8")
                    occupancy_source = "live"
        except Exception as error:  # the instance is down or the sign-in expired: use what was saved
            live_error = str(error)
            raw = v2 = None
            shelf_products = None
    if raw is None or v2 is None:
        raw, v2, meta = _load(task_id)
        source = "snapshot"
        shelf_products, occupancy_source = None, "none"
    if shelf_products is None and shelf_snapshot(task_id).exists():
        shelf_products = shelf_from_json(json.loads(shelf_snapshot(task_id).read_text(encoding="utf-8")))
        occupancy_source = "snapshot"
    if not raw or v2 is None:
        message = f"No action list for Task #{task_id}."
        if live_error:
            message += f" Reading it from the instance failed: {live_error}."
        else:
            message += " Sign in to the instance first, or save plan_raw_actions_task_<id>.json and plan_v2_actions_task_<id>.json."
        return {"status": "error", "message": message}

    # "latest" = the latest app order; anything else = action plan on (the default, as before).
    plan_order = str(payload.get("phone_order") or "plan").lower() != "latest"
    out = planner_compare.compare_plans(raw, v2, meta, plan_order=plan_order, shelf_products=shelf_products)
    comparison = out["comparison"]
    if not payload.get("include_per_step"):
        comparison = {key: value for key, value in comparison.items() if key != "per_step"}
    comparison["why"] = planner_compare.plan_words(
        reset_ai_explain.explain(comparison, task_id, use_model=payload.get("use_model", True) is not False))
    comparison["engine"]["wording_by"] = (
        f"Language model ({comparison['why'].get('model')})" if comparison["why"].get("source") == "model" else "Computed text"
    )
    plans = out["plans"]
    blocked = comparison["parity"]["checks"]["blocked"]
    return {
        "status": "success",
        "task_id": task_id,
        "phone_order": comparison["phone_order"],
        "occupancy": {"source": occupancy_source, "positions": len(shelf_products or {})},
        "data_source": source,
        "live_error": live_error,
        "urls": urls,
        "comparison": comparison,
        "parity": comparison["parity"],
        "rule_parity_verified": bool(comparison["parity"]["ok"]),
        "fallback_triggered": bool(comparison["parity"]["fallback_triggered"]),
        "order_lists": {"backend": _list_rows(plans["backend"]["steps"]), "ai": _list_rows(plans["ai"]["steps"])},
        "optimized": {
            "steps": plans["ai"]["steps"], "hidden": plans["ai"]["hidden"], "summary": plans["ai"]["summary"],
            "validation": {"checks": {"blocked": blocked}},
        },
        "backend_plan": {
            "steps": plans["backend"]["steps"], "hidden": plans["backend"]["hidden"], "summary": plans["backend"]["summary"],
            "validation": {"checks": {"blocked": {"ai": blocked["latest"]}}},
        },
        "elapsed_s": round(time.time() - started, 3),
    }
