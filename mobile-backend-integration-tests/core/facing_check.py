"""Facing check: the planogram's facings per product and shelf, against what the before photo shows.

The check compares counts per section, shelf, and product, not positions. A position in the scan
is a product ordinal that shifts whenever an unidentified or unplanned item sits earlier on the
shelf, so a position-by-position join drifts. Positions are kept only to show where a facing was
seen.

For each (section, shelf, product) line:
  ok              detected facings equal the planned facings
  extra_facing    more facings than planned on a shelf that plans this product (remove the extra)
  short_facing    fewer facings than planned on a shelf that plans this product
  missing         planned here, nothing detected
  unplanned       detected here, the planogram does not plan this product on this shelf

`moves` pair an unplanned surplus with a shortfall of the same product in the same section: the
product is on the wrong shelf and should move to the planned one. `not_generated` lists shortfalls
that no move fills and that have no action row anywhere in the task, so the backend gave the
associate nothing to do about them. The check is read-only: it never changes an action or a step.
"""

from collections import defaultdict
from typing import Any, Dict, Iterable, List, Set, Tuple

LineKey = Tuple[str, int, str]


def planogram_facing_rows(rows: Iterable[Dict[str, Any]], upc_by_product_id: Dict[str, Dict[str, str]]) -> List[Dict[str, Any]]:
    """Planogram item rows to places. Position is the product order within a section and shelf."""
    grouped: Dict[Tuple[str, int], List[Dict[str, Any]]] = defaultdict(list)
    for row in rows:
        section = str(row.get("section") or "")
        if not section or row.get("shelf") is None:
            continue
        grouped[(section, int(row["shelf"]))].append(row)
    out: List[Dict[str, Any]] = []
    for (section, shelf), items in grouped.items():
        for ordinal, row in enumerate(sorted(items, key=lambda r: int(r.get("position") or 0)), start=1):
            product = row.get("product") if isinstance(row.get("product"), dict) else {}
            meta = upc_by_product_id.get(str(product.get("id")), {})
            out.append({
                "section": section,
                "shelf": shelf,
                "position": ordinal,
                "upc": str(meta.get("upc") or ""),
                "name": str(meta.get("title") or product.get("name") or ""),
                "facings": max(1, int(row.get("horizontal_facing") or 1)),
            })
    return out


def scan_detections(payloads: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Every facing the before photos detected, with its section, shelf, and scan position."""
    found: List[Dict[str, Any]] = []
    for payload in payloads or []:
        section = str(payload.get("section") or "")
        for item in payload.get("items") or []:
            upc = str(item.get("upc") or "")
            shelf = item.get("display_shelf")
            position = item.get("position")
            if not upc or shelf is None or position is None:
                continue
            found.append({
                "section": section,
                "shelf": int(shelf),
                "position": int(position),
                "upc": upc,
                "name": str(item.get("label") or ""),
                "type": str(item.get("type") or ""),
                "action_type": str(item.get("action_type") or ""),
                "x_min": item.get("x_min"),
                "x_max": item.get("x_max"),
            })
    return found


def horizontal_facings(detections: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One detection per horizontal facing. A product stacked vertically is one box per level in the photo,
    so boxes that share a column (their x ranges overlap) are one facing."""
    grouped: Dict[Tuple[str, int, int, str], List[Dict[str, Any]]] = defaultdict(list)
    for d in detections:
        grouped[(d["section"], d["shelf"], d["position"], d["upc"])].append(d)
    out: List[Dict[str, Any]] = []
    for key in grouped:
        boxes = sorted(grouped[key], key=lambda d: (d.get("x_min") is None, d.get("x_min") or 0))
        columns: List[Dict[str, Any]] = []
        for box in boxes:
            x0, x1 = box.get("x_min"), box.get("x_max")
            if x0 is None or x1 is None:
                columns.append({"x0": None, "x1": None, "box": box})
                continue
            for column in columns:
                if column["x0"] is None:
                    continue
                overlap = min(x1, column["x1"]) - max(x0, column["x0"])
                narrower = min(x1 - x0, column["x1"] - column["x0"])
                if narrower > 0 and overlap >= 0.5 * narrower:
                    column["x0"] = min(column["x0"], x0)
                    column["x1"] = max(column["x1"], x1)
                    break
            else:
                columns.append({"x0": x0, "x1": x1, "box": box})
        out.extend(dict(column["box"]) for column in columns)
    return out


def _label(section: str, shelf: int) -> str:
    return f"Section {section} · shelf {shelf}"


def facing_check(
    planogram: Iterable[Dict[str, Any]],
    detections: Iterable[Dict[str, Any]],
    backend_upcs: Iterable[str] = (),
) -> Dict[str, Any]:
    planned: Dict[LineKey, Dict[str, Any]] = {}
    planned_positions: Dict[LineKey, List[int]] = defaultdict(list)
    names: Dict[str, str] = {}
    for p in planogram:
        if not p.get("upc"):
            continue
        key = (p["section"], p["shelf"], p["upc"])
        entry = planned.setdefault(key, {"facings": 0})
        entry["facings"] += int(p.get("facings") or 1)
        planned_positions[key].append(p["position"])
        names.setdefault(p["upc"], p.get("name") or "")

    seen: Dict[LineKey, Dict[str, Any]] = {}
    for d in horizontal_facings(detections):
        key = (d["section"], d["shelf"], d["upc"])
        entry = seen.setdefault(key, {"facings": 0, "positions": set()})
        entry["facings"] += 1
        entry["positions"].add(d["position"])
        names.setdefault(d["upc"], d.get("name") or "")

    has_action: Set[str] = {str(u) for u in backend_upcs if u}
    keys = sorted(set(planned) | set(seen), key=lambda k: (int(k[0]) if k[0].isdigit() else 0, k[1], k[2]))

    lines: List[Dict[str, Any]] = []
    for key in keys:
        section, shelf, upc = key
        p_fac = planned.get(key, {}).get("facings", 0)
        d_fac = seen.get(key, {}).get("facings", 0)
        if p_fac and d_fac == p_fac:
            status = "ok"
        elif p_fac and d_fac > p_fac:
            status = "extra_facing"
        elif p_fac and 0 < d_fac < p_fac:
            status = "short_facing"
        elif p_fac and not d_fac:
            status = "missing"
        else:
            status = "unplanned"
        lines.append({
            "section": section,
            "shelf": shelf,
            "upc": upc,
            "name": names.get(upc, ""),
            "planned_facings": p_fac,
            "detected_facings": d_fac,
            "delta": d_fac - p_fac,
            "planned_positions": sorted(planned_positions.get(key, [])),
            "detected_positions": sorted(seen.get(key, {}).get("positions", set())),
            "status": status,
        })

    extra = [
        {"place": _label(l["section"], l["shelf"]), "upc": l["upc"], "name": l["name"], "extra": l["delta"]}
        for l in lines if l["status"] == "extra_facing"
    ]

    # Pair each unplanned surplus with a shortfall of the same product in the same section.
    surplus = defaultdict(list)
    shortfall = defaultdict(list)
    for l in lines:
        if l["status"] == "unplanned":
            surplus[(l["section"], l["upc"])].append([l, l["detected_facings"]])
        elif l["status"] in ("missing", "short_facing"):
            shortfall[(l["section"], l["upc"])].append([l, -l["delta"]])
    moves: List[Dict[str, Any]] = []
    for group, sources in surplus.items():
        for target in shortfall.get(group, []):
            for source in sources:
                if target[1] <= 0 or source[1] <= 0:
                    continue
                n = min(source[1], target[1])
                source[1] -= n
                target[1] -= n
                moves.append({
                    "upc": group[1],
                    "name": names.get(group[1], ""),
                    "from": _label(group[0], source[0]["shelf"]),
                    "to": _label(group[0], target[0]["shelf"]),
                    "facings": n,
                })
    not_generated: List[Dict[str, Any]] = []
    for group, targets in shortfall.items():
        for target, left in targets:
            if left > 0 and group[1] not in has_action:
                not_generated.append({
                    "place": _label(group[0], target["shelf"]),
                    "upc": group[1],
                    "name": names.get(group[1], ""),
                    "missing_facings": left,
                    "reason": "Planned on this shelf but not detected, and no action row for it exists in this task.",
                })
    unplaced = [
        {"place": _label(group[0], source[0]["shelf"]), "upc": group[1], "name": names.get(group[1], ""), "facings": source[1]}
        for group, sources in surplus.items() for source in sources if source[1] > 0
    ]

    # Slot rule: increase and decrease are only for a product found in its planned slot (planned and found
    # on the same shelf). Everything else is listed in not_in_slot with what was expected and what was found.
    planned_where: Dict[Tuple[str, str], List[str]] = defaultdict(list)
    for l in lines:
        if l["planned_facings"]:
            planned_where[(l["section"], l["upc"])].append(
                f"{_label(l['section'], l['shelf'])} ({l['planned_facings']} planned)")
    increase: List[Dict[str, Any]] = []
    decrease: List[Dict[str, Any]] = []
    not_in_slot: List[Dict[str, Any]] = []
    for l in lines:
        place = _label(l["section"], l["shelf"])
        base = {"place": place, "upc": l["upc"], "name": l["name"]}
        if l["status"] == "short_facing":
            increase.append({**base, "expected": l["planned_facings"], "found": l["detected_facings"],
                             "to_add": -l["delta"], "in_slot": True})
        elif l["status"] == "extra_facing":
            decrease.append({**base, "expected": l["planned_facings"], "found": l["detected_facings"],
                             "to_remove": l["delta"], "in_slot": True})
        elif l["status"] == "missing":
            not_in_slot.append({**base, "kind": "planned_not_found", "expected": l["planned_facings"],
                                "found": 0, "has_action": l["upc"] in has_action})
        elif l["status"] == "unplanned":
            not_in_slot.append({**base, "kind": "found_off_plan", "expected": 0,
                                "found": l["detected_facings"],
                                "planned_on": planned_where.get((l["section"], l["upc"]), []),
                                "has_action": l["upc"] in has_action})

    summary: Dict[str, int] = defaultdict(int)
    for l in lines:
        summary[l["status"]] += 1
    return {
        "lines": lines,
        "summary": dict(summary),
        "extra_facings": extra,
        "moves": moves,
        "not_generated": not_generated,
        "unplaced": unplaced,
        "increase": increase,
        "decrease": decrease,
        "not_in_slot": not_in_slot,
    }


def _number(value: Any) -> str:
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    return str(int(digits)) if digits else ""


def annotate_facing_items(flow: Dict[str, Any], lines: Iterable[Dict[str, Any]]) -> int:
    """Put the expected and found facings on each increase or decrease facing action item of a flow.

    The expected count is the planogram's facings for the product on that shelf, and the found count is the
    before photo's. Each item says whether it is in its planned slot, with a note. Returns how many items changed.
    """
    index: Dict[Tuple[str, int, str], Dict[str, Any]] = {}
    for line in lines:
        index[(_number(line.get("section")), int(line["shelf"]), str(line.get("upc") or ""))] = line
    changed = 0
    for batch in (flow.get("action_batches") or {}).values():
        for item in batch.get("items") or []:
            if "FACING" not in str(item.get("action_type") or "").upper():
                continue
            bay = _number(item.get("to_bay") or item.get("from_bay"))
            shelf = item.get("to_shelf") if item.get("to_shelf") is not None else item.get("from_shelf")
            try:
                shelf_no = int(shelf)
            except (TypeError, ValueError):
                shelf_no = None
            line = index.get((bay, shelf_no, str(item.get("upc") or ""))) if bay and shelf_no is not None else None
            planned = int(line["planned_facings"]) if line else 0
            found = int(line["detected_facings"]) if line else 0
            if planned and found:
                note = "In its planned slot"
            elif planned:
                note = "Planned on this shelf, not found on the photo"
            elif found:
                note = "Found here, but the planogram does not plan it on this shelf"
            else:
                note = "Not planned here and not on the photo"
            item["expected_facings"] = planned
            item["found_facings"] = found
            item["in_planned_slot"] = bool(planned and found)
            item["slot_note"] = note
            changed += 1
    return changed
