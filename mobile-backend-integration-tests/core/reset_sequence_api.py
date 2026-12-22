"""Request handling for POST /api/runner/shelf_reset/optimize_sequence and /compare_sequences.

Where the rows come from, in this order:
1. `raw_actions` in the request (an offline snapshot the page or a test sends),
2. the rows the last backend_actions load fetched for this task (kept in memory, with its shelf scan),
3. a saved raw_backend_actions_task_<id>.json snapshot in the repo.
This module never calls a retailer API. Set SHELF_RESET_AI_SEQUENCE=off to turn both endpoints off.
"""

import os
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from core import reset_ai_explain, reset_compare, reset_optimizer

_LAST_LOAD: Dict[str, Tuple[List[Dict[str, Any]], Any, float]] = {}
_LOCK = threading.Lock()
_MAX_REMEMBERED = 20


def enabled() -> bool:
    return str(os.environ.get("SHELF_RESET_AI_SEQUENCE", "on")).strip().lower() not in ("0", "off", "false", "no")


def remember_load(task_id: Any, raw_items: List[Dict[str, Any]], shelf_products: Any = None) -> None:
    """Keep the rows and shelf scan of the last backend_actions load, so the AI order uses the same data."""
    if not task_id:
        return
    with _LOCK:
        _LAST_LOAD[str(task_id)] = (list(raw_items or []), shelf_products, time.time())
        while len(_LAST_LOAD) > _MAX_REMEMBERED:
            _LAST_LOAD.pop(min(_LAST_LOAD, key=lambda key: _LAST_LOAD[key][2]))


def _rows(payload: Dict[str, Any]) -> Tuple[Optional[List[Dict[str, Any]]], Any, str]:
    raw = payload.get("raw_actions")
    if isinstance(raw, list):
        return raw, None, "request"
    task_id = str(payload.get("task_id") or "").strip()
    if not task_id:
        return None, None, "none"
    with _LOCK:
        remembered = _LAST_LOAD.get(task_id)
    if remembered and payload.get("source") != "snapshot":
        return remembered[0], remembered[1], "last_load"
    snapshot = reset_optimizer.load_snapshot(task_id)
    if snapshot is not None:
        return snapshot, None, "snapshot"
    return None, None, "none"


def _strip(optimized: Dict[str, Any]) -> Dict[str, Any]:
    return {key: value for key, value in optimized.items() if key != "baseline"}


def engine_info(why: Dict[str, Any]) -> Dict[str, Any]:
    """What produced the order and the wording, so the page and the shared report can say it plainly."""
    model = why.get("model") if why.get("source") == "model" else ""
    return {
        "order_by": "Rule-based optimizer (core/reset_optimizer.py)",
        "language_model_used_for_order": False,
        "wording_by": f"Language model: {model}" if model else "Computed text (no language model configured)",
        "wording_model": model or "",
    }


def _list_rows(steps: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Only what the action list needs from each step, so the response stays small."""
    rows = []
    for step in steps:
        move = step.get("move") or {}
        rows.append({
            "index": step.get("index"),
            "key": step.get("seq_key"),
            "flow_label": step.get("flow_label"),
            "sequence_label": step.get("sequence_label"),
            "step_role": step.get("step_role"),
            "type": step.get("type"),
            "item": step.get("item"),
            "productTitle": step.get("productTitle"),
            "facings": step.get("facings"),
            "move": {key: move.get(key) for key in ("via", "kind", "from", "to", "goes_to") if key in move},
            "target_occupancy": {"blocking": bool((step.get("target_occupancy") or {}).get("blocking"))},
            "hold_in_hand": bool(step.get("hold_in_hand")),
            "merged": bool(step.get("collapsed_from")),
        })
    return rows


def handle(payload: Dict[str, Any], compare: bool) -> Dict[str, Any]:
    payload = payload or {}
    if not enabled():
        return {"status": "disabled", "message": "The AI minimum-effort order is turned off (SHELF_RESET_AI_SEQUENCE)."}
    raw, shelf_products, source = _rows(payload)
    task_id = payload.get("task_id")
    if raw is None:
        return {
            "status": "error",
            "message": (
                f"No rows for Task #{task_id or '?'}: load it with backend_actions first, "
                "send raw_actions, or save a raw_backend_actions_task_<id>.json snapshot."
            ),
        }
    if str(payload.get("phone_order") or "latest").lower() == "plan":
        return {"status": "error", "message": "The AI order is compared with the latest phone order only, not the action plan order."}
    started = time.time()
    include_handled = payload.get("include_handled", True) is not False
    optimized, comparison = reset_compare.compare_raw(raw, shelf_products, include_handled)
    result: Dict[str, Any] = {
        "status": "success",
        "task_id": task_id,
        "data_source": source,
        "action_count": len(raw),
        "optimized": _strip(optimized),
        "parity": comparison["parity"],
        "rule_parity_verified": bool(comparison["parity"]["ok"]),
        "fallback_triggered": bool(comparison["parity"]["fallback_triggered"]),
        "elapsed_s": round(time.time() - started, 3),
    }
    if compare:
        if not payload.get("include_per_step"):
            comparison = {key: value for key, value in comparison.items() if key != "per_step"}
        comparison["why"] = reset_ai_explain.explain(comparison, task_id, use_model=payload.get("use_model", True) is not False)
        comparison["engine"] = engine_info(comparison["why"])
        result["comparison"] = comparison
        result["order_lists"] = {
            "backend": _list_rows(optimized["baseline"]["steps"]),
            "ai": _list_rows(optimized["steps"]),
        }
    return result
