"""Corrected order for the backend shelf reset list (KRCS emulator phase 1).

The phone keeps the backend's order; nothing here changes it. This module answers the question
the KRCS emulator asks: if every step runs as soon as its destination is empty, in what order do
the steps run, which steps wait for which, and which steps no order can run.

It uses the backend's own occupancy rules (`_initial_occupants`, `_same_product`, `_takes_away`,
`_mutual_blocks`): a pair of products that trade places is a swap, not a block, and a backend
swap or slide is not gated, because the backend names how that move is done.
"""

from typing import Any, Dict, List, Optional

from core.backend_shelf_actions import (
    _FILL_ROLES,
    _initial_occupants,
    _mutual_blocks,
    _phone_units,
    _same_product,
    _takes_away,
)


def _gated(unit: Dict[str, Any], swaps: set) -> bool:
    """A step that must wait for its destination to be empty (or hold its own product)."""
    return (
        unit["role"] in _FILL_ROLES
        and unit["role"] != "backend_shelf_move"
        and unit["target"] is not None
        and unit["index"] not in swaps
    )


def _apply(unit: Dict[str, Any], occupants: Dict[Any, Dict[str, Any]]) -> None:
    """One step runs: it takes its product away from its source, and fills its destination."""
    source = unit.get("source")
    if unit.get("clears_source") and source is not None and source in occupants:
        if _takes_away(unit, occupants[source]):
            del occupants[source]
    if unit["role"] in _FILL_ROLES and unit["target"] is not None:
        holder = occupants.get(unit["target"])
        if holder is None or not _same_product(holder, unit):
            occupants[unit["target"]] = {
                "index": unit["index"],
                "id": unit.get("id"),
                "product": unit.get("product"),
                "upc": unit.get("upc"),
            }


def _clearers(slot: Any, holder: Dict[str, Any], units: List[Dict[str, Any]], exclude: int) -> List[Dict[str, Any]]:
    """The steps that take the holder away from this slot."""
    return [
        other for other in units
        if other["index"] != exclude
        and other.get("source") == slot
        and other.get("clears_source")
        and _takes_away(other, holder)
    ]


def _slot_text(slot: Any) -> str:
    bay, shelf, position = slot
    return f"Bay {bay}, Shelf {shelf}, Position {position}"


def _step_ref(unit: Dict[str, Any]) -> Dict[str, Any]:
    return {"step": unit["index"], "action_id": unit.get("id"), "product": unit.get("product")}


def corrected_order(
    raw_items: List[Dict[str, Any]],
    shelf_products: Optional[Dict[Any, Dict[str, str]]] = None,
    plan_order: bool = False,
) -> Dict[str, Any]:
    """Return the corrected run order, the blockers, and the steps each blocked step waits for.

    order: phone step numbers in the order they can run (each as soon as its place is empty).
    out_of_place: runnable steps whose corrected position differs from their phone number.
    blockers: steps no order can run, with the step or product that holds their place and why.
    do_first: for each phone step whose place starts occupied, the steps that must run before it
        (every step that clears its place, and the steps those wait for), in corrected order.
    """
    units = _phone_units(raw_items, include_handled=True, plan_order=plan_order)[0]
    occupants0 = _initial_occupants(raw_items, shelf_products)
    swaps = {unit["index"] for group in _mutual_blocks(units, occupants0) for unit in group}

    # Phone-order pass: which step waits for which, using the occupancy the phone's order gives.
    phone_occ = dict(occupants0)
    waits_phone: Dict[int, List[Dict[str, Any]]] = {}
    for unit in units:
        if _gated(unit, swaps):
            holder = phone_occ.get(unit["target"])
            if holder is not None and not _same_product(holder, unit):
                waits_phone[unit["index"]] = _clearers(unit["target"], holder, units, unit["index"])
        _apply(unit, phone_occ)

    # Corrected pass: run each step as soon as it can, in phone order where possible.
    pending = list(units)
    occ = dict(occupants0)
    run: List[Dict[str, Any]] = []
    while True:
        for at, unit in enumerate(pending):
            if not _gated(unit, swaps) or _same_product_or_empty(occ, unit):
                _apply(unit, occ)
                run.append(unit)
                del pending[at]
                break
        else:
            break

    position = {unit["index"]: at for at, unit in enumerate(run, start=1)}
    by_index = {unit["index"]: unit for unit in units}

    # Blockers: each waits on the pending steps that would clear the holder of its place.
    blocked_waits: Dict[int, List[int]] = {}
    holder_of: Dict[int, Dict[str, Any]] = {}
    for unit in pending:
        holder = occ.get(unit["target"]) if unit["target"] is not None else None
        holder_of[unit["index"]] = holder or {}
        waits = _clearers(unit["target"], holder, pending, unit["index"]) if holder else []
        blocked_waits[unit["index"]] = [other["index"] for other in waits]

    blockers = []
    for unit in pending:
        waits = blocked_waits[unit["index"]]
        holder = holder_of[unit["index"]]
        if not waits:
            reason = "never_cleared"
        elif _reaches(unit["index"], blocked_waits):
            reason = "cycle"
        else:
            reason = "waits"
        blockers.append({
            "step": unit["index"],
            "action_id": unit.get("id"),
            "product": unit.get("product"),
            "target": _slot_text(unit["target"]),
            "holder_step": holder.get("index") or None,
            "holder_product": holder.get("product") or None,
            "waits_on": sorted(waits),
            "reason": reason,
        })

    # do_first: the transitive set of steps a blocked step waits for, in corrected order.
    def key(index: int) -> tuple:
        return (position.get(index, len(position) + 1), index)

    # A blocked step follows the waits of the corrected run (the steps that really stay pending);
    # every other step follows the phone order's waits.
    edges = {index: [c["index"] for c in clearers] for index, clearers in waits_phone.items()}
    edges.update({index: waits for index, waits in blocked_waits.items() if waits})
    do_first: Dict[str, List[Dict[str, Any]]] = {}
    for index in sorted(edges):
        needed = _closure(index, edges)
        needed.discard(index)
        ordered = sorted(needed, key=key)
        if ordered:
            do_first[str(index)] = [_step_ref(by_index[n]) for n in ordered]

    return {
        "order": [unit["index"] for unit in run],
        "out_of_place": sum(1 for at, unit in enumerate(run, start=1) if unit["index"] != at),
        "blockers": blockers,
        "do_first": do_first,
    }


def _same_product_or_empty(occ: Dict[Any, Dict[str, Any]], unit: Dict[str, Any]) -> bool:
    holder = occ.get(unit["target"])
    return holder is None or _same_product(holder, unit)


def _closure(start: int, edges: Dict[int, List[int]]) -> set:
    """Every step reachable from start by following the 'waits for' edges."""
    seen: set = set()
    stack = list(edges.get(start, []))
    while stack:
        index = stack.pop()
        if index in seen:
            continue
        seen.add(index)
        stack.extend(edges.get(index, []))
    return seen


def _reaches(start: int, edges: Dict[int, List[int]]) -> bool:
    """True when following the waits from start leads back to start (a cycle of steps)."""
    return start in _closure(start, edges)
