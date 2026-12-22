"""The AI planner: the server's raw action list (v1) planned by the rule, not by a route search.

The rule (the associate's flow, as the latest app shows it):
  1. Identify and remove first, for all bays.
  2. Bay by bay, in bay-number order. Every phase of a bay is finished before the next bay is started.
  3. Inside a bay, in this order: set aside (hold a product to make room in this bay), fix in bay, pick from other
     bays, add items, restock.
  4. Nothing is set aside to be put back in a later bay. A product that belongs in another bay is fetched in the
     bay where it is needed ("pick from other bays"), so it is never carried across bays.
  5. At most one product in the hand at a time; nothing is left in the cart when a bay is finished.

Inside one phase of one bay, the order is chosen for the walk: serpentine along the shelves (up one shelf, along it,
down the next), so the associate walks the shelf once per phase and does not go back and forth.

The result is the same rows, in another order, through the same phone pipeline as the server's plan. Nothing is
added, dropped or split.
"""

import time
from typing import Any, Dict, List, Sequence, Tuple

from core import ai_planner, planner_compare as pc, reset_compare
from core.reset_optimizer import _final_shelf
from core.backend_shelf_actions import _location, _position, _sort_num

PHASE_RANK = {phase: n for n, phase in enumerate(ai_planner.PHASES)}


def _placement(row: Dict[str, Any]) -> Dict[str, Any]:
    """Where the card works: the expected place for a move, placement or restock, else the current place."""
    expected = _location(_position(row.get("expected_position")))
    current = _location(_position(row.get("current_position")))
    return expected or current or {}


def _bay_key(row: Dict[str, Any]) -> int:
    return _sort_num(_placement(row).get("bay"))


def _serpentine(place: Dict[str, Any], index: int) -> Tuple:
    """Shelf by shelf; along each shelf the positions go one way, then back on the next shelf."""
    shelf = _sort_num(place.get("shelf"))
    position = _sort_num(place.get("position"))
    along = position if shelf % 2 == 0 else -position
    return (shelf, along, index)


def _fetch_source(row: Dict[str, Any]) -> Dict[str, Any]:
    return _location(_position(row.get("current_position"))) or {}


def _order_key(row: Dict[str, Any], phase: str, index: int) -> Tuple:
    """Inside a phase of a bay: a fetch goes out to its source bay once, so fetches from the same bay are one trip.
    Every other card is taken shelf by shelf, serpentine, from the place it works at."""
    if phase == "pick_from":
        source = _fetch_source(row)
        return (_sort_num(source.get("bay")),) + _serpentine(source, index)
    return _serpentine(_placement(row), index)


def one_card_per_action(raw_rows: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One card per action id, as the app and the backend plan show it. The repeated rows of an id are its other
    units (facings), which the card carries; the first row is the card."""
    seen, out = set(), []
    for row in raw_rows:
        if row.get("action") in ("ACTION_REMOVE", "ACTION_IDENTIFY", "ACTION_IDENTIFIED", "ACTION_UNIDENTIFIED"):
            out.append(row)
            continue
        if row.get("id") in seen:
            continue
        seen.add(row.get("id"))
        out.append(row)
    return out


def rule_order(raw_rows: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The rule's order with the fetch trips labelled, ready for the phone."""
    return _with_fetch_trips(rule_sequence(raw_rows))


def rule_sequence(raw_rows: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The raw rows in the rule's order. Identify and remove first; then bays in number order, phases in order."""
    front: List[Dict[str, Any]] = []
    body: List[Tuple[int, Dict[str, Any]]] = []
    for index, row in enumerate(raw_rows):
        action = row.get("action")
        if action in ("ACTION_REMOVE", "ACTION_IDENTIFY", "ACTION_IDENTIFIED", "ACTION_UNIDENTIFIED"):
            front.append(row)
        else:
            body.append((index, row))
    removes = sorted(front, key=lambda r: (_bay_key(r), _sort_num(_placement(r).get("shelf")), _sort_num(_placement(r).get("position"))))
    phased: Dict[Tuple[int, int], List[Tuple[Tuple, Dict[str, Any]]]] = {}
    for index, row in body:
        phase_name = pc._row_phase(row)
        phase = PHASE_RANK.get(phase_name, 1)
        phased.setdefault((_bay_key(row), phase), []).append((_order_key(row, phase_name, index), row))
    ordered: List[Dict[str, Any]] = []
    for bay, phase in sorted(phased):
        ordered.extend(row for _key, row in sorted(phased[(bay, phase)], key=lambda pair: pair[0]))
    return removes + ordered


def _with_fetch_trips(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The fetches a bay needs are one trip: the associate walks out to the source bays in order, collects them and comes
    back to the bay he is working in. A trip serves one bay only, so nothing is carried into another bay."""
    out: List[Dict[str, Any]] = []
    trip, previous, count = None, None, 0
    for row in rows:
        if pc._row_phase(row) != "pick_from":
            trip, previous = None, None
            out.append(row)
            continue
        key = _bay_key(row)
        if key != previous:
            count += 1
            trip, previous = f"rule-trip-{count}", key
        labelled = dict(row)
        labelled["ir_action_group"] = {"execution_group_id": trip, "sub_type": "fetch_trip", "subhead": "pick_from", "direction": None}
        out.append(labelled)
    return out


def rule_problems(rows: Sequence[Dict[str, Any]], shelf_products=None, plan_order: bool = True) -> Dict[str, Any]:
    """Rule breaks in a plan as the phone runs it: bays out of order, phases out of order inside a bay."""
    steps = pc.phone_steps(rows, plan_order, shelf_products)["steps"]
    body = [s for s in steps if s["type"] not in ("identify", "remove")]
    bay_back, phase_back, last_bay, last_phase, seen = 0, 0, None, -1, []
    for step in body:
        bay, phase = step.get("phone_bay"), PHASE_RANK.get(step.get("plan_phase"), 1)
        if bay != last_bay:
            if last_bay is not None and bay is not None and bay < last_bay:
                bay_back += 1
            if bay not in seen:
                seen.append(bay)
            last_bay, last_phase = bay, -1
        if phase < last_phase:
            phase_back += 1
        last_phase = max(last_phase, phase)
    return {"bay_goes_back": bay_back, "phase_goes_back": phase_back, "bay_order": seen}


MAX_EVALUATIONS = 400
TIME_BUDGET_SECONDS = 120.0


def _run(sequence: Sequence[Dict[str, Any]], shelf_products):
    steps = pc.phone_steps(_with_fetch_trips(list(sequence)), True, shelf_products)["steps"]
    total = reset_compare.aggregate(reset_compare.sequence_metrics(steps))
    return steps, total


def _candidates(sequence: List[Dict[str, Any]], steps: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """Within one bay and phase: the card that takes a blocking product away goes just ahead of the blocked place."""
    position = {}
    for i, row in enumerate(sequence):
        position.setdefault(row.get("id"), i)
    out, seen = [], set()
    for step in steps:
        occupancy = step.get("target_occupancy") or {}
        if not occupancy.get("blocking"):
            continue
        occupant, blocked = occupancy.get("blocked_by_id"), step.get("id")
        if occupant is None or occupant == blocked or occupant not in position or blocked not in position:
            continue
        src, dst = position[occupant], position[blocked]
        if src < dst or (occupant, blocked) in seen:
            continue
        if (_bay_key(sequence[src]), pc._row_phase(sequence[src])) != (_bay_key(sequence[dst]), pc._row_phase(sequence[dst])):
            continue  # the rule: a card never moves to another bay or phase
        seen.add((occupant, blocked))
        order = list(sequence)
        row = order.pop(src)
        order.insert(dst, row)
        out.append(order)
    return out


def improve(sequence: Sequence[Dict[str, Any]], shelf_products=None) -> Dict[str, Any]:
    """Shorter, faster and fewer blocked places, inside the rule. A change is kept only when the final shelf is the same
    as before, every rule check still holds, and the estimated time gets lower."""
    started = time.time()
    current = list(sequence)
    steps, total = _run(current, shelf_products)
    final = _final_shelf(steps)
    accepted, evaluations = 0, 0
    while True:
        improved = False
        for order in _candidates(current, steps):
            if evaluations >= MAX_EVALUATIONS or time.time() - started > TIME_BUDGET_SECONDS:
                break
            evaluations += 1
            cand_steps, cand_total = _run(order, shelf_products)
            if _final_shelf(cand_steps) != final or cand_total["est_seconds"] >= total["est_seconds"] - 1e-9:
                continue
            if rule_problems(_with_fetch_trips(order), shelf_products)["phase_goes_back"] or \
                    rule_problems(_with_fetch_trips(order), shelf_products)["bay_goes_back"]:
                continue
            current, steps, total = order, cand_steps, cand_total
            accepted += 1
            improved = True
            break
        if not improved or evaluations >= MAX_EVALUATIONS or time.time() - started > TIME_BUDGET_SECONDS:
            break
    return {"sequence": current, "accepted": accepted, "evaluations": evaluations, "seconds": round(time.time() - started, 1)}
