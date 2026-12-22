"""AI minimum-effort order for the Shelf Reset phone steps.

Same steps as the latest Android order (`mobile_display_actions`), same rules, less effort:

1. A same-bay "Set aside" + "Add to bay" pair that does not have to break a cycle becomes one
   "Fix in bay" card (pick it up, put it straight on its new place). Both backend halves stay on the
   card as `collapsed_from`, so each original action id still maps 1:1 to a completion.
2. When such moves wait on each other in a ring, one product is held in the hand (`hold_in_hand`),
   never staged in the cart. At most one product is held at a time.
3. Inside each phase and bay the steps are reordered to walk less, never before a step they wait on.

The phases stay as the phone has them (R1, R2): Identify every bay, Remove every bay, then per bay
Set aside, Fix in bay, Pick from, Add items, Restock. `validate_sequence` checks every rule against
the latest order and `optimize_sequence` returns that order instead whenever a check fails.
"""

import json
import os
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from core import reset_effort_model as effort
from core.backend_shelf_actions import (
    _FILL_ROLES,
    _PHONE_TYPE_ORDER,
    _apply_cart_checks,
    _apply_planner_groups,
    _initial_occupants,
    _mobile_band,
    _mutual_blocks,
    _pair_cart_steps,
    _phone_sort_key,
    _phone_units,
    _photo_upcs,
    _place,
    _planner_groups,
    _present_units,
    _same_product,
    _slot_words,
    _step_upc,
    _takes_away,
    _walk_occupancy,
    blocked_summary,
)

Unit = Dict[str, Any]
SlotKey = Tuple[str, str, str]

MAX_CYCLE = 4          # R5: one held pivot may break a ring of at most this many moves
MAX_REPAIR_ROUNDS = 4  # bays put back to the latest order before giving up and falling back
REFINE_PASSES = 4      # passes of single-step moves inside one bucket
REFINE_WINDOW = 10     # how far a step may move inside its bucket in one try
REFINE_BUDGET_S = 3.0  # time allowed for the whole refinement of one plan
GUARDED_CODES = ("LEFT_IN_CART", "SET_ASIDE_NOT_PUT_BACK", "REDUNDANT_SAME_SLOT_MOVE")
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_SNAPSHOT_DIRS = (_REPO_ROOT, os.path.join(_REPO_ROOT, "mobile-backend-integration-tests", "test-reports"))


# ---------------------------------------------------------------- snapshots

def snapshot_path(task_id: Any) -> Optional[str]:
    name = f"raw_backend_actions_task_{str(task_id).strip()}.json"
    for folder in _SNAPSHOT_DIRS:
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            return path
    return None


def load_snapshot(task_id: Any) -> Optional[List[Dict[str, Any]]]:
    """Rows saved from an earlier backend_actions load, or None when no snapshot exists."""
    path = snapshot_path(task_id)
    if not path:
        return None
    with open(path) as handle:
        data = json.load(handle)
    if isinstance(data, dict):
        data = data.get("raw_actions") or data.get("results") or data.get("actions") or []
    return data if isinstance(data, list) else None


# ---------------------------------------------------------------- units

def unit_key(unit: Unit) -> str:
    return f"{unit['origin']}:{unit['half']}"


def _bucket(unit: Unit) -> Tuple:
    kind = _PHONE_TYPE_ORDER.get(unit["phone_type"], 7)
    if kind <= 1:
        return (0, kind, unit["phone_bay"])
    return (1, unit["phone_bay"], kind)


def _fresh_units(raw: List[Dict[str, Any]], shelf_products, include_handled: bool) -> Tuple[List[Unit], List[Unit]]:
    """The phone's cards in the latest order, with facings, exactly as `mobile_display_actions` builds them."""
    shown, hidden = _phone_units(raw, include_handled, False)
    repeats: Dict[Tuple[Any, str], int] = {}
    repeat_upcs: Dict[Tuple[Any, str], List[str]] = {}
    photo = _photo_upcs(shelf_products)
    for unit in hidden:
        if unit["mobile_note"].startswith("The same action id"):
            key = (unit["id"], unit["role"])
            repeats[key] = repeats.get(key, 0) + 1
            upc = _step_upc(unit, photo)[0]
            if upc and upc not in repeat_upcs.setdefault(key, []):
                repeat_upcs[key].append(upc)
    for unit in shown:
        unit["facings"] = 1 + repeats.get((unit["id"], unit["role"]), 0)
        own = _step_upc(unit, photo)[0]
        unit["facing_upcs"] = [upc for upc in repeat_upcs.get((unit["id"], unit["role"]), []) if upc != own]
        unit["key"] = unit_key(unit)
    for unit in hidden:
        unit["key"] = unit_key(unit)
    return shown, hidden


def collapse_candidates(shown: List[Unit]) -> List[int]:
    """Rows whose set aside and add to bay stay in one bay and land somewhere else: one direct move will do."""
    halves: Dict[int, Dict[int, Unit]] = {}
    for unit in shown:
        halves.setdefault(unit["origin"], {})[unit["half"]] = unit
    found = []
    for origin, pair in halves.items():
        pick, place = pair.get(0), pair.get(1)
        if not pick or not place or pick["role"] != "set_aside" or place["role"] != "add_to_shelf":
            continue
        if not pick["source"] or not place["target"] or pick["source"] == place["target"]:
            continue
        if pick["source"][0] != place["target"][0] or pick["phone_bay"] != place["phone_bay"]:
            continue
        found.append(origin)
    return sorted(found)


def _apply_plan(shown: List[Unit], collapse: Set[int], hold: Set[int]) -> List[Unit]:
    """Turn collapsed rows into one Fix in bay card and held rows into a pick and a place inside Fix in bay."""
    by_key = {unit["key"]: unit for unit in shown}
    out = []
    for unit in shown:
        origin = unit["origin"]
        if origin in collapse:
            if unit["half"] == 0:
                continue
            pick = by_key.get(f"{origin}:0")
            unit["collapsed_from"] = {
                "keys": [f"{origin}:0", f"{origin}:1"],
                "action_ids": [pick["id"], unit["id"]],
                "roles": ["set_aside", "add_to_shelf"],
                "backend_actions": [pick["raw_name"], unit["raw_name"]],
            }
            unit["role"] = "fix_in_bay"
            unit["phone_type"] = "fix_in_bay"
            unit["raw_name"] = "fix_position_fix_in_bay"
            unit["clears_source"] = True
            unit["place"] = _place("fix_in_bay", unit["current"], unit["expected"])
        elif origin in hold:
            unit["phone_type"] = "fix_in_bay"
            unit["hold_in_hand"] = True
        out.append(unit)
    return out


# ---------------------------------------------------------------- ordering inside one bucket

def _ends(unit: Unit):
    return effort.endpoints(unit["role"], unit["current"], unit["expected"])


def _travel(units: List[Unit], start) -> Tuple[float, Any]:
    total, here = 0.0, start
    for unit in units:
        begin, end = _ends(unit)
        total += effort.leg_seconds(here, begin) + effort.leg_seconds(begin, end)
        here = end or here
    return total, here


def _holder_blockers(unit: Unit, bucket: List[Unit], occ: Dict[SlotKey, Any]) -> List[Unit]:
    """Steps in this bucket that must empty this step's target first."""
    if unit["role"] not in _FILL_ROLES or not unit["target"]:
        return []
    holder = occ.get(unit["target"])
    if holder is None or _same_product(holder, unit):
        return []
    return [
        other for other in bucket
        if other is not unit and other["source"] == unit["target"] and other.get("clears_source") and _takes_away(other, holder)
    ]


def _deps(bucket: List[Unit], occ, swap_keys: Set[str]) -> Dict[str, Set[str]]:
    needs: Dict[str, Set[str]] = {unit["key"]: set() for unit in bucket}
    for unit in bucket:
        for other in _holder_blockers(unit, bucket, occ):
            if unit["key"] in swap_keys and other["key"] in swap_keys:
                continue  # a backend swap the associate does by hand, in any order
            needs[unit["key"]].add(other["key"])
        if unit.get("hold_in_hand") and unit["half"] == 1:
            needs[unit["key"]].add(f"{unit['origin']}:0")
    for key in needs:
        needs[key] &= set(needs)
    return needs


def _cycles(needs: Dict[str, Set[str]]) -> List[List[str]]:
    """Strongly connected groups of two or more steps (Tarjan, iterative)."""
    index: Dict[str, int] = {}
    low: Dict[str, int] = {}
    stack: List[str] = []
    on: Set[str] = set()
    out: List[List[str]] = []
    counter = 0
    for root in needs:
        if root in index:
            continue
        work = [(root, iter(sorted(needs[root])))]
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on.add(root)
        while work:
            node, children = work[-1]
            advanced = False
            for child in children:
                if child not in index:
                    index[child] = low[child] = counter
                    counter += 1
                    stack.append(child)
                    on.add(child)
                    work.append((child, iter(sorted(needs[child]))))
                    advanced = True
                    break
                if child in on:
                    low[node] = min(low[node], index[child])
            if advanced:
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[node])
            if low[node] == index[node]:
                group = []
                while True:
                    item = stack.pop()
                    on.discard(item)
                    group.append(item)
                    if item == node:
                        break
                if len(group) > 1:
                    out.append(group)
    return out


def _snake(units: List[Unit], top_down: bool) -> Dict[str, int]:
    def key(unit: Unit):
        begin = _ends(unit)[0] or (0, 0, 0)
        shelf = begin[1] if top_down else -begin[1]
        position = begin[2] if begin[1] % 2 == 0 else -begin[2]
        return (begin[0], shelf, position, unit["seq"])
    return {unit["key"]: rank for rank, unit in enumerate(sorted(units, key=key))}


def _toposort(bucket: List[Unit], needs: Dict[str, Set[str]], rank: Optional[Dict[str, int]], start) -> List[Unit]:
    """Every step after the steps it waits on; among ready steps the best by `rank`, or nearest when no rank.

    A held product is picked up only when nothing else can go first, and put down as soon as its place is free.
    Only one product is held at a time.
    """
    by_key = {unit["key"]: unit for unit in bucket}
    waiting = {key: set(value) for key, value in needs.items()}
    done: Set[str] = set()
    order: List[Unit] = []
    hand: Optional[str] = None
    here = start

    def score(unit: Unit):
        if rank is not None:
            return (rank[unit["key"]],)
        return (effort.leg_seconds(here, _ends(unit)[0]), unit["seq"])

    while len(order) < len(bucket):
        ready = [by_key[key] for key in by_key if key not in done and not waiting[key]]
        if hand:
            place = by_key.get(hand.replace(":0", ":1"))
            if place is not None and place["key"] in [unit["key"] for unit in ready]:
                ready = [place]
        picks = [unit for unit in ready if unit.get("hold_in_hand") and unit["half"] == 0]
        others = [unit for unit in ready if unit not in picks]
        if others:
            choice = min(others, key=score)
        elif picks and not hand:
            choice = min(picks, key=score)
        else:
            # Nothing is free: the steps wait on each other. Take the best one left; the check reports it.
            choice = min((by_key[key] for key in by_key if key not in done), key=score)
        order.append(choice)
        done.add(choice["key"])
        for value in waiting.values():
            value.discard(choice["key"])
        if choice.get("hold_in_hand"):
            hand = choice["key"] if choice["half"] == 0 else None
        here = _ends(choice)[1] or here
    return order


def _simulate(units: List[Unit], occ: Dict[SlotKey, Any], swap_keys: Set[str]) -> int:
    """Steps whose place is still taken when they come up (the walk's rule, without the wording). Updates `occ`."""
    blocked = 0
    for position, unit in enumerate(units):
        target = unit["target"] if unit["role"] in _FILL_ROLES else None
        is_blocked = False
        if target:
            holder = occ.get(target)
            if holder is not None and not _same_product(holder, unit):
                is_blocked = True
                if unit["key"] in swap_keys and any(
                    later["key"] in swap_keys and later["source"] == target and later.get("clears_source")
                    and _takes_away(later, holder) for later in units[position + 1:]
                ):
                    is_blocked = False
        blocked += is_blocked
        if unit["source"] and unit.get("clears_source"):
            holder = occ.get(unit["source"])
            if holder is not None and _takes_away(unit, holder):
                occ.pop(unit["source"], None)
        if target and not is_blocked:
            occ[target] = unit
    return blocked


def _order_bucket(bucket: List[Unit], occ, swap_keys: Set[str], start, frozen: bool) -> Tuple[List[Unit], str]:
    """The best legal order for one bucket: fewest blocked steps, then least walking. The latest order is a candidate."""
    baseline = sorted(bucket, key=_phone_sort_key)
    if frozen or len(bucket) < 2:
        return baseline, "latest"
    needs = _deps(bucket, occ, swap_keys)
    base_rank = {unit["key"]: rank for rank, unit in enumerate(baseline)}
    candidates = {
        "latest": baseline,
        "latest_repaired": _toposort(bucket, needs, base_rank, start),
        "nearest": _toposort(bucket, needs, None, start),
        "snake_top_down": _toposort(bucket, needs, _snake(bucket, True), start),
        "snake_bottom_up": _toposort(bucket, needs, _snake(bucket, False), start),
    }
    best_name, best_score = "latest", None
    for name, order in candidates.items():
        score = (_simulate(order, dict(occ), swap_keys), round(_travel(order, start)[0], 3))
        if best_score is None or score < best_score:
            best_name, best_score = name, score
    return candidates[best_name], best_name


# ---------------------------------------------------------------- presentation (the same pipeline as mobile_display_actions)

def present(
    raw: List[Dict[str, Any]],
    shown: List[Unit],
    hidden: List[Unit],
    shelf_products=None,
) -> Dict[str, Any]:
    for index, unit in enumerate(shown, start=1):
        unit["index"] = index
    groups = _planner_groups(raw)
    _apply_planner_groups(shown, groups)
    _apply_planner_groups(hidden, groups)
    _pair_cart_steps(shown, hidden)
    _apply_cart_checks(shown)
    _mark_holds(shown)
    occupancy = _walk_occupancy(raw, shown, shelf_products)
    steps = _present_units(shown, occupancy, _mobile_band, shelf_products)
    for unit, step in zip(shown, steps):
        step["seq_key"] = unit["key"]
        step["phone_type"] = unit["phone_type"]
        step["phone_bay"] = unit["phone_bay"]
        step["phase_bucket"] = list(_bucket(unit))
        step["hold_in_hand"] = bool(unit.get("hold_in_hand"))
        step["ai_strategy"] = unit.get("strategy")
        step["ai_waits_for"] = list(unit.get("waits_for") or [])
        if unit.get("collapsed_from"):
            step["collapsed_from"] = dict(unit["collapsed_from"])
            step["move"]["collapsed"] = True
        if unit.get("hold_in_hand"):
            # Same shape as the planner's holds (`via` stays the tray name the page animates); `hold` says it is in the hand.
            step["move"]["hold"] = True
    return {
        "steps": steps,
        "hidden": _present_units(hidden, [None] * len(hidden), _mobile_band, shelf_products),
        "swaps": len(_mutual_blocks(shown, _initial_occupants(raw, shelf_products))),
    }


def _mark_holds(shown: List[Unit]) -> None:
    """A held pivot names both halves the way the planner's holds do, so the phone shows the holding banner."""
    by_key = {unit["key"]: unit for unit in shown}
    for unit in shown:
        if not unit.get("hold_in_hand"):
            continue
        pick = by_key.get(f"{unit['origin']}:0")
        place = by_key.get(f"{unit['origin']}:1")
        taker = next(
            (other for other in shown if not other.get("hold_in_hand") and other["target"] == unit["source"]
             and other["role"] in _FILL_ROLES),
            None,
        )
        unit["hold"] = {
            "role": "pick" if unit["half"] == 0 else "place",
            "pick_step": (pick or {}).get("index"),
            "place_step": (place or {}).get("index"),
            "pick_from": _slot_words(unit["current"]),
            "place_at": _slot_words(unit["expected"]),
            "makes_room_step": (taker or {}).get("index"),
            "makes_room_for": (taker or {}).get("product", ""),
            "waits_for": "",
            "group": "cycle",
            "in_hand": True,
        }


# ---------------------------------------------------------------- the optimizer

def _baseline_units(raw, shelf_products, include_handled):
    shown, hidden = _fresh_units(raw, shelf_products, include_handled)
    shown.sort(key=_phone_sort_key)
    return shown, hidden


def baseline_sequence(raw, shelf_products=None, include_handled: bool = True) -> Dict[str, Any]:
    """The latest phone order, through the same pipeline, keyed by row and half for the comparison."""
    shown, hidden = _baseline_units(raw, shelf_products, include_handled)
    return present(raw, shown, hidden, shelf_products)


def _plan_order(raw, shelf_products, include_handled, collapse: Set[int], hold: Set[int], frozen_bays: Set[int]):
    """Build the cards for this plan, find rings that need a held pivot, and order every bucket."""
    notes: List[Dict[str, Any]] = []
    base_shown, _ = _baseline_units(raw, shelf_products, include_handled)
    for index, unit in enumerate(base_shown, start=1):
        unit["index"] = index
    occ0 = _initial_occupants(raw, shelf_products)
    swap_keys = {unit["key"] for group in _mutual_blocks(base_shown, occ0) for unit in group}

    for _ in range(2 * len(collapse) + 2):
        shown, hidden = _fresh_units(raw, shelf_products, include_handled)
        units = _apply_plan(shown, collapse, hold)
        buckets: Dict[Tuple, List[Unit]] = {}
        for unit in units:
            buckets.setdefault(_bucket(unit), []).append(unit)
        occ = dict(occ0)
        changed = False
        ordered: List[Unit] = []
        here = None
        chosen: Dict[str, str] = {}
        for key in sorted(buckets):
            bucket = buckets[key]
            needs = _deps(bucket, occ, swap_keys)
            for ring in _cycles(needs):
                origins = sorted({int(k.split(":")[0]) for k in ring if int(k.split(":")[0]) in collapse})
                if not origins:
                    continue
                if len(ring) > MAX_CYCLE:
                    collapse -= set(origins)
                    notes.append({"kind": "ring_too_long", "origins": origins, "size": len(ring)})
                else:
                    pivot = min(origins, key=lambda o: (
                        next(u for u in bucket if u["origin"] == o).get("facings", 1),
                        effort.leg_seconds(*_ends(next(u for u in bucket if u["origin"] == o))),
                        o,
                    ))
                    collapse.discard(pivot)
                    hold.add(pivot)
                    notes.append({"kind": "hold_pivot", "origin": pivot, "ring": sorted(ring)})
                changed = True
                break
            if changed:
                break
            frozen = key[0] == 1 and key[1] in frozen_bays
            order, name = _order_bucket(bucket, occ, swap_keys, here, frozen)
            chosen[str(key)] = name
            for unit in order:
                unit["strategy"] = name
                unit["waits_for"] = sorted(needs.get(unit["key"], ()))
            _simulate(order, occ, swap_keys)
            here = _travel(order, here)[1]
            ordered.extend(order)
        if not changed:
            hand_peak = _hand_peak(ordered)
            if hand_peak > 1:
                # Two held products at once: send the later one back to the cart.
                late = _second_hold(ordered)
                hold.discard(late)
                notes.append({"kind": "hand_full", "origin": late})
                continue
            ordered = _refine(ordered, occ0, swap_keys, frozen_bays, chosen)
            return ordered, hidden, notes, chosen
    raise RuntimeError("could not settle the plan")


def _legal(order: List[Unit], needs: Dict[str, Set[str]]) -> bool:
    """Every step after the steps it waits for, and never more than one product in the hand."""
    position = {unit["key"]: index for index, unit in enumerate(order)}
    for unit in order:
        for dep in needs.get(unit["key"], ()):
            if dep in position and position[dep] > position[unit["key"]]:
                return False
    return _hand_peak(order) <= 1


def _improve(order: List[Unit], needs: Dict[str, Set[str]], occ, swap_keys: Set[str], start, exit_point,
             deadline: float) -> Tuple[List[Unit], bool]:
    """Move single steps to a better place in the bucket while every rule still holds.

    The cost is blocked steps first, then walking and bending, counted from where the bucket starts and
    including the walk to where the next bucket begins. A move is kept only when that cost goes down.
    """
    def cost(candidate: List[Unit]):
        blocked = _simulate(candidate, dict(occ), swap_keys)
        seconds, here = _travel(candidate, start)
        if exit_point is not None:
            seconds += effort.leg_seconds(here, exit_point)
        return blocked, round(seconds, 3)

    best = list(order)
    best_cost = cost(best)
    improved = False
    for _ in range(REFINE_PASSES):
        moved = False
        for i in range(len(best)):
            if time.time() > deadline:
                return best, improved
            unit = best[i]
            rest = best[:i] + best[i + 1:]
            for j in range(max(0, i - REFINE_WINDOW), min(len(best), i + REFINE_WINDOW + 1)):
                if j == i:
                    continue
                candidate = rest[:j] + [unit] + rest[j:]
                if not _legal(candidate, needs):
                    continue
                candidate_cost = cost(candidate)
                if candidate_cost < best_cost:
                    best, best_cost, moved, improved = candidate, candidate_cost, True, True
                    break
        if not moved:
            break
    return best, improved


def _refine(ordered: List[Unit], occ0, swap_keys: Set[str], frozen_bays: Set[int], chosen: Dict[str, str]) -> List[Unit]:
    """A second pass over each bucket of the settled plan, with the next bucket's first step in view."""
    buckets: Dict[Tuple, List[Unit]] = {}
    for unit in ordered:
        buckets.setdefault(_bucket(unit), []).append(unit)
    keys = sorted(buckets)
    deadline = time.time() + REFINE_BUDGET_S
    occ = dict(occ0)
    here = None
    out: List[Unit] = []
    for position, key in enumerate(keys):
        order = buckets[key]
        needs = _deps(order, occ, swap_keys)
        frozen = key[0] == 1 and key[1] in frozen_bays
        if not frozen and len(order) >= 3:
            exit_point = None
            if position + 1 < len(keys):
                # The step that really comes next in the plan, so every kept move shortens the whole walk.
                exit_point = _ends(buckets[keys[position + 1]][0])[0]
            better, improved = _improve(order, needs, occ, swap_keys, here, exit_point, deadline)
            if improved:
                order = better
                chosen[str(key)] = f"{chosen.get(str(key), 'latest')}+refined"
                for unit in order:
                    unit["strategy"] = chosen[str(key)]
        _simulate(order, occ, swap_keys)
        here = _travel(order, here)[1]
        out.extend(order)
    return out


def _hand_peak(units: List[Unit]) -> int:
    hand = peak = 0
    for unit in units:
        if unit.get("hold_in_hand"):
            hand += 1 if unit["half"] == 0 else -1
            peak = max(peak, hand)
    return peak


def _second_hold(units: List[Unit]) -> int:
    hand: List[int] = []
    for unit in units:
        if unit.get("hold_in_hand"):
            if unit["half"] == 0:
                hand.append(unit["origin"])
                if len(hand) > 1:
                    return unit["origin"]
            elif unit["origin"] in hand:
                hand.remove(unit["origin"])
    return hand[-1] if hand else -1


def _bay_of(step: Dict[str, Any]) -> int:
    return int(step.get("phone_bay", -1))


def _blocked_by_bay(steps: List[Dict[str, Any]]) -> Dict[int, int]:
    out: Dict[int, int] = {}
    for step in steps:
        if (step.get("target_occupancy") or {}).get("blocking"):
            out[_bay_of(step)] = out.get(_bay_of(step), 0) + 1
    return out


def optimize_sequence(
    raw: List[Dict[str, Any]],
    shelf_products=None,
    include_handled: bool = True,
    collapse_same_bay: bool = True,
) -> Dict[str, Any]:
    """The AI minimum-effort order, checked against the latest order. Falls back to the latest order on any failed check."""
    baseline = baseline_sequence(raw, shelf_products, include_handled)
    base_shown, _ = _baseline_units(raw, shelf_products, include_handled)
    collapse: Set[int] = set(collapse_candidates(base_shown)) if collapse_same_bay else set()
    hold: Set[int] = set()
    frozen: Set[int] = set()
    repairs: List[Dict[str, Any]] = []
    result = None
    validation = None
    try:
        for _ in range(MAX_REPAIR_ROUNDS + 1):
            ordered, hidden, notes, chosen = _plan_order(raw, shelf_products, include_handled, collapse, hold, frozen)
            result = present(raw, ordered, hidden, shelf_products)
            base_bays = _blocked_by_bay(baseline["steps"])
            worse = sorted(
                bay for bay, count in _blocked_by_bay(result["steps"]).items() if count > base_bays.get(bay, 0)
            )
            if not worse:
                break
            # A bay that got a blocked step it did not have: put that bay back to the latest order.
            for bay in worse:
                frozen.add(bay)
                dropped = {u["origin"] for u in base_shown if u["phone_bay"] == bay}
                collapse -= dropped
                hold -= dropped
            repairs.append({"bays_reverted": worse})
        validation = validate_sequence(raw, baseline, result, shelf_products)
    except Exception as exc:  # the latest order is always a safe answer
        validation = {"ok": False, "failures": [f"optimizer error: {exc!r}"], "checks": {}}
        notes, chosen = [], {}
    fallback = not validation["ok"]
    final = baseline if fallback else result
    return {
        "order": "ai_min_effort",
        "phone_order": "ai",
        "summary": (
            "AI minimum-effort order: same phases and rules as the latest Android order. Same-bay cart trips become "
            "one direct Fix in bay move, rings of moves hold one product in the hand, and steps inside each phase "
            "are reordered to walk less."
        ),
        "steps": final["steps"],
        "hidden": final["hidden"],
        "fallback_triggered": fallback,
        "fallback_reasons": validation["failures"] if fallback else [],
        "validation": validation,
        "collapsed_rows": sorted(collapse) if not fallback else [],
        "held_rows": sorted(hold) if not fallback else [],
        "frozen_bays": sorted(frozen),
        "repairs": repairs,
        "notes": notes,
        "bucket_strategy": chosen,
        "baseline": baseline,
    }


# ---------------------------------------------------------------- rule parity

def _final_shelf(steps: List[Dict[str, Any]]) -> Dict[Tuple[str, str, str], List[str]]:
    """The planogram the steps intend to leave behind: which products are placed where, whatever the order."""
    shelf: Dict[Tuple[str, str, str], List[str]] = {}
    for step in steps:
        move = step.get("move") or {}
        if move.get("to") and step.get("type") in _FILL_ROLES:
            spot = move["to"]
            who = str(step.get("upc") or step.get("id") or step.get("item"))
            shelf.setdefault((spot["bay"], spot["shelf"], spot["position"]), []).extend([who] * int(step.get("facings") or 1))
    return {slot: sorted(products) for slot, products in shelf.items()}


def _phase_monotonic(steps: List[Dict[str, Any]]) -> bool:
    last = None
    for step in steps:
        bucket = tuple(step.get("phase_bucket") or ())
        if last is not None and bucket < last:
            return False
        last = bucket
    return True


def _keys(steps: List[Dict[str, Any]]) -> List[str]:
    out = []
    for step in steps:
        out.extend((step.get("collapsed_from") or {}).get("keys") or [step["seq_key"]])
    return out


def _ids(steps: List[Dict[str, Any]]) -> List[str]:
    out = []
    for step in steps:
        out.extend(str(i) for i in (step.get("collapsed_from") or {}).get("action_ids") or [step.get("id")])
    return out


def rule_counts(steps: List[Dict[str, Any]]) -> Dict[str, int]:
    counts = {
        "DESTINATION_CLEARED_LATER": 0, "OCCUPIED_DESTINATION": 0,
        "LEFT_IN_CART": 0, "SET_ASIDE_NOT_PUT_BACK": 0, "REDUNDANT_SAME_SLOT_MOVE": 0,
    }
    for step in steps:
        occupancy = step.get("target_occupancy") or {}
        if occupancy.get("blocking"):
            counts["DESTINATION_CLEARED_LATER" if occupancy.get("status") == "occupied_cleared_later" else "OCCUPIED_DESTINATION"] += 1
        for flag in step.get("rule_flags") or []:
            counts[flag["code"]] = counts.get(flag["code"], 0) + 1
        move = step.get("move") or {}
        if move.get("from") and move.get("from") == move.get("to") and step.get("type") not in ("identify", "remove", "restock"):
            counts["REDUNDANT_SAME_SLOT_MOVE"] += 1
    return counts


def validate_sequence(
    raw: List[Dict[str, Any]],
    baseline: Dict[str, Any],
    candidate: Dict[str, Any],
    shelf_products=None,
) -> Dict[str, Any]:
    """R1-R7 parity of `candidate` against the latest order. Every check must pass or the AI order is not used."""
    b_steps, c_steps = baseline["steps"], candidate["steps"]
    failures: List[str] = []
    checks: Dict[str, Any] = {}

    checks["same_action_ids"] = sorted(_ids(b_steps)) == sorted(_ids(c_steps))
    checks["every_step_present"] = sorted(_keys(b_steps)) == sorted(_keys(c_steps))
    checks["phases_in_order"] = _phase_monotonic(c_steps)
    checks["same_final_shelf"] = _final_shelf(b_steps) == _final_shelf(c_steps)
    b_counts, c_counts = rule_counts(b_steps), rule_counts(c_steps)
    new_codes = sorted(code for code, count in c_counts.items() if count > b_counts.get(code, 0))
    checks["no_new_rule_flags"] = not new_codes
    checks["rule_counts"] = {"latest": b_counts, "ai": c_counts}
    b_blocked, c_blocked = blocked_summary(b_steps), blocked_summary(c_steps)
    checks["blocked_not_worse"] = c_blocked["steps"] <= b_blocked["steps"]
    checks["blocked"] = {"latest": b_blocked, "ai": c_blocked}
    checks["swaps_not_more"] = candidate.get("swaps", 0) <= baseline.get("swaps", 0)
    hand = peak = 0
    for step in c_steps:
        if step.get("hold_in_hand"):
            hand += 1 if (step.get("hold") or {}).get("role") == "pick" else -1
            peak = max(peak, hand)
    checks["hand_peak"] = peak
    checks["one_product_in_hand"] = peak <= 1 and hand == 0

    labels = {
        "same_action_ids": "R6: the AI order lost or added an action id",
        "every_step_present": "R6: a backend step is missing from the AI order",
        "phases_in_order": "R1/R2: a step left its phase or bay",
        "same_final_shelf": "R3: the shelf would not end up the same",
        "no_new_rule_flags": f"R3/R4/R5: new rule flags {', '.join(new_codes)}",
        "blocked_not_worse": "R3: more blocked steps than the latest order",
        "swaps_not_more": "R5: the AI order creates a swap the latest order does not have",
        "one_product_in_hand": "R5: more than one product held, or one never put down",
    }
    for name, label in labels.items():
        if not checks[name]:
            failures.append(label)
    return {"ok": not failures, "failures": failures, "checks": checks}
