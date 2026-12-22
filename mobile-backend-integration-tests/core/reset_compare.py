"""Compare two shelf-reset step orders: the latest phone order (backend) and the AI minimum-effort order.

Every total is the sum of the per-step numbers (cart peak is a maximum), so totals, bays and steps always agree.
Seconds are an ESTIMATE from core/reset_effort_model.py, never a measurement.
"""

from typing import Any, Dict, List, Optional, Tuple

from core import reset_effort_model as effort

SUM_FIELDS = (
    "cards", "touches", "taps", "est_seconds", "work_seconds", "travel_seconds", "blocked_seconds",
    "blocked_steps", "bay_switches", "shelf_changes", "lateral", "cart_trips", "redundant_same_bay_set_asides",
)
HEADLINE = ("cards", "touches", "taps", "est_seconds", "blocked_steps", "cart_trips")
VERDICT_METRICS = HEADLINE + ("bay_switches", "shelf_changes", "lateral", "cart_peak", "redundant_same_bay_set_asides")
METRIC_LABELS = {
    "cards": "Steps (cards)",
    "touches": "Physical touches",
    "taps": "Screen taps",
    "est_seconds": "Est. time (s, estimate)",
    "blocked_steps": "Blocked steps",
    "cart_trips": "Cart trips",
    "bay_switches": "Bay switches",
    "shelf_changes": "Shelf changes (bends)",
    "lateral": "Positions walked",
    "cart_peak": "Most items in cart",
    "redundant_same_bay_set_asides": "Same-bay set asides",
}
RULES = {
    "R1": "Identify every bay, then Remove every bay, then the bays one by one.",
    "R2": "Inside a bay: Set aside, Fix in bay, Pick from, Add items, Restock.",
    "R3": "A product only goes to a place that is empty when it gets there.",
    "R4": "Products already in place, marked OK or unidentified are never moved.",
    "R5": "Set aside only to cross bays, or hold one product in the hand to break a ring; nothing stays in the cart.",
    "R6": "Every backend action keeps its id and facings, one card per action.",
    "R7": "Every place is a real bay, shelf and position.",
}
REASONS = {
    "COLLAPSED_SAME_BAY_CART_TRIP": ("Cart trip became one move", ["R5", "R2", "R3"]),
    "HOLD_PIVOT_BREAKS_CYCLE": ("Held in hand to break a ring", ["R5", "R3"]),
    "DESTINATION_CLEARED_EARLIER": ("Place is emptied first now", ["R3"]),
    "REORDERED_TO_AVOID_BLOCK": ("Reordered so the place is free", ["R3"]),
    "GROUPED_ADJACENT_SLIDES": ("Slide steps kept together", ["R2", "R3"]),
    "SHORTER_TRAVEL": ("Less walking to this step", ["R1", "R2"]),
    "LONGER_TRAVEL": ("More walking to this step", ["R1", "R2"]),
    "NEWLY_BLOCKED": ("Place is taken in the AI order", ["R3"]),
}
TRAVEL_THRESHOLD_S = 2.0

# How the AI order is made. Plain words for the page and for the document leadership reads.
METHOD = [
    ("It is rules and arithmetic, not a trained model.",
     "The AI order comes from a rule-based optimizer. No machine learning decides it. A language model, when the server has one, "
     "only rewords the explanation. It never changes the order or a number."),
    ("It starts from the backend order and keeps every action.",
     "The backend (latest app order) decides which products move and where they end up. The AI cannot add, drop or redirect an action. "
     "It may only merge steps and reorder them, and every action id, product and facing count stays on a card."),
    ("Step 1: same-bay cart trips become one move.",
     "A set aside followed by an add to bay inside the same bay is one direct Fix in bay card (2 touches instead of 4, no search in the cart). "
     "It is kept as two steps only when the move has to break a ring."),
    ("Step 2: a ring of moves holds one product in the hand.",
     "When moves wait on each other in a ring of at most 4, one product is held in the hand, never put in the cart. Only one product is held at a time."),
    ("Step 3: reorder inside each phase and bay.",
     "Inside each phase and bay it builds five orders: the backend order, the backend order repaired, nearest next step, and two snake walks (top down, bottom up). "
     "Each one puts a step after the step that empties its place. It keeps the one with the fewest blocked steps, then the least estimated walking. "
     "Then a second pass tries moving single steps to a better place in that phase, keeping a move only when every step still comes after the step "
     "that empties its place, only one product is in the hand, and the walking and bending to get there and on to the next phase get shorter."),
    ("Step 4: a safety check, then a fallback.",
     "The AI order is checked against rules R1 to R7. A bay that would get a blocked step it did not have goes back to the backend order. "
     "If any check still fails, the phone keeps the backend order and the page says so."),
    ("How a winner is picked.",
     "Estimated time first, then physical touches, then number of steps. Time is an estimate from fixed constants, not a measurement."),
]
LIMITS = [
    "The AI only reorders and merges what the backend already decided. If the backend order is already good, there is little to gain.",
    "It tries five orders for each phase and bay, then improves them one step at a time. It does not try every possible order, so a better one can exist.",
    "It works phase by phase and only looks one step ahead into the next phase. A shorter walk inside one phase can still make the walk into the next bay longer.",
    "Walking and time are estimates from fixed numbers (the effort model), not measured, so a small gap in seconds can go either way.",
    "Cross-bay moves still need the cart in both orders, and a step that is blocked in both orders cannot be fixed by ordering.",
]


# ---------------------------------------------------------------- per-step effort

def step_kind(step: Dict[str, Any]) -> str:
    role = step.get("type")
    move = step.get("move") or {}
    held = bool(step.get("hold")) or bool(step.get("hold_in_hand"))
    if role == "set_aside":
        return "hold_pick" if held else "set_aside"
    if role == "add_to_shelf":
        if move.get("kind") == "put_back":
            return "hold_place" if held else "put_back"
        return "fix_in_bay"
    if role == "backend_shelf_move":
        return "fix_in_bay"
    if role in ("identify", "remove", "fix_in_bay", "move_to_bay", "restock"):
        return role
    return "other"


def step_keys(step: Dict[str, Any]) -> List[str]:
    return list((step.get("collapsed_from") or {}).get("keys") or [step.get("seq_key")])


def step_ids(step: Dict[str, Any]) -> List[Any]:
    return list((step.get("collapsed_from") or {}).get("action_ids") or [step.get("id")])


def _trip_runs(steps: List[Dict[str, Any]]) -> Dict[int, Tuple[List[Any], List[Any], int, Any]]:
    """Consecutive Pick from steps of one fetch trip (same `trip_id`): position -> (sources, targets, k, entry point)."""
    out: Dict[int, Tuple[List[Any], List[Any], int, Any]] = {}
    position = 0
    while position < len(steps):
        trip_id = steps[position].get("trip_id")
        if not trip_id or steps[position].get("type") != "move_to_bay":
            position += 1
            continue
        end = position
        while end < len(steps) and steps[end].get("trip_id") == trip_id and steps[end].get("type") == "move_to_bay":
            end += 1
        run = steps[position:end]
        sources = [effort.point(step.get("fromLocation")) for step in run]
        targets = [effort.point(step.get("toLocation")) for step in run]
        entry = None
        for before in reversed(steps[:position]):
            start, finish = effort.endpoints(before.get("type") or "", before.get("fromLocation"), before.get("toLocation"))
            entry = finish or start
            if entry:
                break
        if all(sources) and all(targets):
            for k in range(len(run)):
                out[position + k] = (sources, targets, k, entry)
        position = end
    return out


def sequence_metrics(steps: List[Dict[str, Any]], seconds: Optional[Dict[str, float]] = None) -> List[Dict[str, Any]]:
    """Effort of every step in this order, travel counted from the step before.

    `seconds` lets a caller price the same steps under other time constants without changing the module.
    """
    seconds = effort.SECONDS if seconds is None else seconds
    out: List[Dict[str, Any]] = []
    here = None
    cart = hand = 0
    trips = _trip_runs(steps)
    for position, step in enumerate(steps):
        kind = step_kind(step)
        facings = int(step.get("facings") or 1)
        start, end = effort.endpoints(step.get("type") or "", step.get("fromLocation"), step.get("toLocation"))
        legs = [effort.leg(here, start), effort.leg(start, end)]
        trip = trips.get(position)
        if trip:
            # A fetch trip walks out once collecting every product, then back placing them in the same order.
            sources, targets, k, entry = trip
            legs = [
                effort.leg(sources[k - 1] if k else entry, sources[k]),
                effort.leg(targets[k - 1] if k else sources[-1], targets[k]),
            ]
            end = targets[k]
        bays = sum(leg[0] for leg in legs)
        shelves = sum(leg[1] for leg in legs)
        lateral = sum(leg[2] for leg in legs)
        touches = effort.TOUCHES.get(kind, 0) * facings
        taps = effort.TAPS_PER_CARD + effort.TAPS_EXTRA.get(kind, 0)
        blocked = 1 if (step.get("target_occupancy") or {}).get("blocking") else 0
        work = seconds["card"] + touches * seconds["touch"]
        if kind == "put_back" or (trip and len(trip[0]) > 1):
            work += seconds["cart_search"]
        if kind == "identify":
            work += seconds["scan"]
        travel = bays * seconds["bay_switch"] + shelves * seconds["shelf_change"] + lateral * seconds["lateral_position"]
        blocked_s = blocked * seconds["blocked_step"]
        if kind == "set_aside":
            cart += facings
        elif kind == "put_back":
            cart = max(0, cart - facings)
        elif kind == "hold_pick":
            hand += 1
        elif kind == "hold_place":
            hand = max(0, hand - 1)
        move = step.get("move") or {}
        same_bay_trip = kind == "set_aside" and bool(move.get("from")) and bool(move.get("goes_to")) and (
            str(move["from"].get("bay")) == str(move["goes_to"].get("bay"))
        )
        out.append({
            "position": position,
            "index": step.get("index"),
            "key": step.get("seq_key"),
            "keys": step_keys(step),
            "ids": step_ids(step),
            "product": step.get("item") or "",
            "bay": int(step.get("phone_bay", -1) if step.get("phone_bay") is not None else -1),
            "kind": kind,
            "facings": facings,
            "cards": 1,
            "touches": touches,
            "taps": taps,
            "bay_switches": bays,
            "shelf_changes": shelves,
            "lateral": lateral,
            "blocked_steps": blocked,
            "blocked_status": (step.get("target_occupancy") or {}).get("status") if blocked else None,
            "cart_trips": 1 if kind == "set_aside" else 0,
            "redundant_same_bay_set_asides": 1 if same_bay_trip else 0,
            "cart_after": cart,
            "hand_after": hand,
            "work_seconds": round(work, 2),
            "travel_seconds": round(travel, 2),
            "blocked_seconds": round(blocked_s, 2),
            "est_seconds": round(work + travel + blocked_s, 2),
            "planner_group": (step.get("planner") or {}).get("group"),
            "collapsed": bool(step.get("collapsed_from")),
            "hold": kind in ("hold_pick", "hold_place"),
        })
        here = end or here
    return out


def aggregate(per_step: List[Dict[str, Any]]) -> Dict[str, Any]:
    totals: Dict[str, Any] = {field: 0 for field in SUM_FIELDS}
    for row in per_step:
        for field in SUM_FIELDS:
            totals[field] += row[field]
    for field in ("est_seconds", "work_seconds", "travel_seconds", "blocked_seconds"):
        totals[field] = round(totals[field], 2)
    totals["cart_peak"] = max((row["cart_after"] for row in per_step), default=0)
    totals["hand_peak"] = max((row["hand_after"] for row in per_step), default=0)
    return totals


def by_bay(per_step: List[Dict[str, Any]]) -> Dict[int, Dict[str, Any]]:
    groups: Dict[int, List[Dict[str, Any]]] = {}
    for row in per_step:
        groups.setdefault(row["bay"], []).append(row)
    return {bay: aggregate(rows) for bay, rows in sorted(groups.items())}


# ---------------------------------------------------------------- verdicts

def verdict(metric: str, latest: float, ai: float) -> Dict[str, Any]:
    delta = round(ai - latest, 2)
    return {
        "metric": metric,
        "label": METRIC_LABELS.get(metric, metric),
        "backend": latest,
        "ai": ai,
        "delta": delta,
        "pct": round(delta * 100.0 / latest, 1) if latest else None,
        "winner": "ai" if ai < latest else ("backend" if ai > latest else "tie"),
        "lower_is_better": True,
        "is_estimate": metric == "est_seconds",
    }


def _winner(verdicts: Dict[str, Dict[str, Any]]) -> str:
    """Decided by estimated time, then touches, then steps; a tie only when all three are equal."""
    for metric in ("est_seconds", "touches", "cards"):
        if verdicts[metric]["winner"] != "tie":
            return verdicts[metric]["winner"]
    return "tie"


# ---------------------------------------------------------------- per-step diff

def _spot(location: Optional[Dict[str, Any]]) -> str:
    if not location:
        return "?"
    return f"Bay {location.get('bay')}, Shelf {location.get('shelf')}, Position {location.get('position')}"


def _saved(latest_rows: List[Dict[str, Any]], ai_rows: List[Dict[str, Any]], field: str) -> float:
    return round(sum(row[field] for row in latest_rows) - sum(row[field] for row in ai_rows), 2)


def _change(code: str, ai_row: Optional[Dict[str, Any]], latest_rows: List[Dict[str, Any]], text: str,
            touches: float, taps: float, seconds_saved: float) -> Dict[str, Any]:
    title, rules = REASONS[code]
    anchor = ai_row or latest_rows[0]
    return {
        "reason_code": code,
        "reason_title": title,
        "ai_index": ai_row["index"] if ai_row else None,
        "baseline_indexes": [row["index"] for row in latest_rows],
        "keys": anchor["keys"],
        "action_ids": anchor["ids"],
        "product": anchor["product"],
        "bay": anchor["bay"],
        "text": text,
        "touches_saved": touches,
        "taps_saved": taps,
        "seconds_saved": seconds_saved,
        "rules": rules,
        "rule_text": " ".join(f"{rule}: {RULES[rule]}" for rule in rules),
        "improvement": seconds_saved > 0 or touches > 0 or taps > 0,
        "effect": (
            "better" if seconds_saved > 0 or touches > 0 or taps > 0
            else "worse" if seconds_saved < 0 or touches < 0 or taps < 0 else "neutral"
        ),
    }


def step_changes(latest_steps, ai_steps, latest_rows, ai_rows) -> List[Dict[str, Any]]:
    """What changed for each card, aligned by backend row and half, with the reason and the rule that keeps it legal."""
    latest_by_key = {row["key"]: (row, step) for row, step in zip(latest_rows, latest_steps)}
    latest_prev = {}
    for position, row in enumerate(latest_rows):
        latest_prev[row["key"]] = latest_rows[position - 1]["key"] if position else None
    changes: List[Dict[str, Any]] = []
    for position, (row, step) in enumerate(zip(ai_rows, ai_steps)):
        pairs = [latest_by_key[key] for key in row["keys"] if key in latest_by_key]
        if not pairs:
            continue
        olds = [pair[0] for pair in pairs]
        old_steps = [pair[1] for pair in pairs]
        found = False
        if row["collapsed"]:
            moves = " and ".join(f"step {old['index']}" for old in olds)
            text = (
                f"{row['product']}: set aside and put back in the same bay ({moves} in the backend order) is now one direct "
                f"move at step {row['index']}, from {_spot(step.get('fromLocation'))} to {_spot(step.get('toLocation'))}. "
                "No cart trip and no search in the cart."
            )
            changes.append(_change(
                "COLLAPSED_SAME_BAY_CART_TRIP", row, olds, text,
                _saved(olds, [row], "touches"), _saved(olds, [row], "taps"), _saved(olds, [row], "work_seconds"),
            ))
            found = True
        if row["kind"] == "hold_pick":
            place = next((r for r in ai_rows if r["key"] == row["key"].replace(":0", ":1")), None)
            old_pair = [latest_by_key[k][0] for k in (row["key"], row["key"].replace(":0", ":1")) if k in latest_by_key]
            new_pair = [r for r in (row, place) if r]
            text = (
                f"{row['product']} is held in the hand at step {row['index']} and put down at step "
                f"{place['index'] if place else '?'}, so the moves that trade places with it can go in between. "
                "It never goes in the cart."
            )
            if old_pair and old_pair[0]["kind"] == "hold_pick":
                text += (
                    f" The backend order holds it too, but from step {old_pair[0]['index']} to step "
                    f"{old_pair[-1]['index']}, so the AI order keeps the hand busy for fewer steps."
                )
            changes.append(_change(
                "HOLD_PIVOT_BREAKS_CYCLE", row, old_pair, text,
                _saved(old_pair, new_pair, "touches"), _saved(old_pair, new_pair, "taps"),
                _saved(old_pair, new_pair, "work_seconds"),
            ))
            found = True
        was_blocked = any(old["blocked_steps"] for old in olds if old["kind"] not in ("set_aside", "hold_pick"))
        if was_blocked and not row["blocked_steps"]:
            code = "DESTINATION_CLEARED_EARLIER" if any(
                old["blocked_status"] == "occupied_cleared_later" for old in olds
            ) else "REORDERED_TO_AVOID_BLOCK"
            text = (
                f"{row['product']}: in the backend order its place was still taken at step "
                f"{', '.join(str(old['index']) for old in olds if old['blocked_steps'])}. "
                f"In the AI order the product there leaves first, so step {row['index']} can be done."
            )
            changes.append(_change(code, row, olds, text, 0, 0, _saved(olds, [row], "blocked_seconds")))
            found = True
        elif row["blocked_steps"] and not was_blocked:
            text = f"{row['product']}: its place is still taken at step {row['index']} in the AI order, but not in the backend order."
            changes.append(_change("NEWLY_BLOCKED", row, olds, text, 0, 0, _saved(olds, [row], "blocked_seconds")))
            found = True
        if found or len(olds) != 1:
            continue
        old = olds[0]
        ai_prev = ai_rows[position - 1]["keys"] if position else []
        if latest_prev.get(old["key"]) in ai_prev or (not ai_prev and latest_prev.get(old["key"]) is None):
            continue  # same step before it: only its number moved
        if row["planner_group"] == "slide" and position and ai_rows[position - 1]["planner_group"] == "slide" \
                and ai_rows[position - 1]["bay"] == row["bay"]:
            prev_old = latest_by_key.get(ai_rows[position - 1]["keys"][0], (None,))[0]
            if prev_old is not None and abs(prev_old["position"] - old["position"]) > 1:
                text = f"{row['product']}: done right after the slide step before it (step {row['index']}), not apart from it."
                changes.append(_change("GROUPED_ADJACENT_SLIDES", row, olds, text, 0, 0,
                                       round(old["travel_seconds"] - row["travel_seconds"], 2)))
                continue
        delta = round(old["travel_seconds"] - row["travel_seconds"], 2)
        if delta >= TRAVEL_THRESHOLD_S:
            text = (f"{row['product']}: step {row['index']} is reached with less walking and bending than "
                    f"step {old['index']} in the backend order (about {delta:g} s less, estimate).")
            changes.append(_change("SHORTER_TRAVEL", row, olds, text, 0, 0, delta))
        elif delta <= -TRAVEL_THRESHOLD_S:
            text = (f"{row['product']}: step {row['index']} takes more walking than step {old['index']} in the backend "
                    f"order (about {-delta:g} s more, estimate). Other steps around it save more.")
            changes.append(_change("LONGER_TRAVEL", row, olds, text, 0, 0, delta))
    return changes


# ---------------------------------------------------------------- the action list: where it differs and why

STRATEGY_TEXT = {
    "latest": "the backend order, kept",
    "latest_repaired": "the backend order with steps moved so each place is empty when you get there",
    "nearest": "always the nearest next step",
    "snake_top_down": "a walk down the shelves from the top",
    "snake_bottom_up": "a walk up the shelves from the bottom",
}
ROLE_TEXT = {
    "identify": "Scan the bay first so every product is known before anything is touched.",
    "remove": "Products that leave the shelf come out before products go in, so the places are free.",
    "set_aside": "Cleared first so another product can take this place.",
    "put_back": "Placed once its place is empty.",
    "fix_in_bay": "A move inside the bay, done while you are already standing at it.",
    "restock": "New stock goes on last, after every move in the bay, so nothing has to be shifted twice.",
    "hold_pick": "Held in the hand so the product can be put down in its own place later.",
    "hold_place": "Put down in the place that was emptied while it was in your hand.",
}


def _longest_increasing(values: List[int]) -> set:
    """Positions of one longest strictly increasing run: the steps that kept their relative order."""
    from bisect import bisect_left
    tails: List[int] = []
    tail_at: List[int] = []
    prev = [-1] * len(values)
    for position, value in enumerate(values):
        slot = bisect_left(tails, value)
        if slot == len(tails):
            tails.append(value)
            tail_at.append(position)
        else:
            tails[slot] = value
            tail_at[slot] = position
        prev[position] = tail_at[slot - 1] if slot else -1
    keep, cursor = set(), tail_at[-1] if tail_at else -1
    while cursor >= 0:
        keep.add(cursor)
        cursor = prev[cursor]
    return keep


def _walk_text(row: Dict[str, Any]) -> str:
    parts = []
    if row["bay_switches"]:
        parts.append(f"{row['bay_switches']} bay change{'s' if row['bay_switches'] > 1 else ''}")
    if row["shelf_changes"]:
        parts.append(f"{row['shelf_changes']} shelf change{'s' if row['shelf_changes'] > 1 else ''} (bend or reach)")
    if row["lateral"]:
        parts.append(f"{row['lateral']} position{'s' if row['lateral'] > 1 else ''} along the shelf")
    return "no walking or bending to get here" if not parts else "to get here: " + ", ".join(parts)


def step_notes(latest_steps, ai_steps, latest_rows, ai_rows) -> Dict[str, Any]:
    """Per step: whether the AI order differs from the backend order here, and why this step sits where it does."""
    old_by_key = {row["key"]: row for row in latest_rows}
    old_position = {row["key"]: position for position, row in enumerate(latest_rows)}
    ai_by_key: Dict[str, Dict[str, Any]] = {}
    for row in ai_rows:
        for key in row["keys"]:
            ai_by_key[key] = row
    matched = []
    for position, row in enumerate(ai_rows):
        positions = [old_position[key] for key in row["keys"] if key in old_position]
        if positions:
            matched.append((position, min(positions)))
    stays = {matched[k][0] for k in _longest_increasing([anchor for _, anchor in matched])}
    old_by_action: Dict[str, List[Dict[str, Any]]] = {}
    for row in latest_rows:
        old_by_action.setdefault(str(row["key"]).split(":")[0], []).append(row)

    notes: List[Dict[str, Any]] = []
    backend_marks: Dict[int, Dict[str, Any]] = {}
    counts = {"same": 0, "moved": 0, "merged": 0, "held": 0, "method": 0}
    for position, (row, step) in enumerate(zip(ai_rows, ai_steps)):
        olds = [old_by_key[key] for key in row["keys"] if key in old_by_key]
        was = [old["index"] for old in olds]
        other_way = [] if olds else old_by_action.get(str(row["key"]).split(":")[0], [])
        if row["collapsed"]:
            change = "merged"
        elif row["hold"]:
            change = "held"
        elif not olds:
            change = "method"
            was = [old["index"] for old in other_way]
        elif position not in stays:
            change = "moved"
        else:
            change = "same"
        counts[change] += 1
        waits = []
        for key in step.get("ai_waits_for") or []:
            other = ai_by_key.get(key)
            if other is not None and other is not row and other["index"] not in waits:
                waits.append(other["index"])
        waits.sort()
        text: List[str] = []
        kind = row["kind"]
        if change == "merged":
            old_text = " and ".join(str(i) for i in was)
            text.append(
                f"One move instead of two (backend steps {old_text}: set aside, then put back in the same bay). "
                f"Slide it straight from {_spot(step.get('fromLocation'))} to {_spot(step.get('toLocation'))}: "
                "no cart and no search in the cart."
            )
        elif change == "held":
            text.append(ROLE_TEXT["hold_pick" if kind == "hold_pick" else "hold_place"])
            if kind == "hold_pick":
                text.append("Its move is part of a ring of products waiting on each other's places, and only one can be held at a time.")
        else:
            text.append(str(step.get("ai_why") or "") or ROLE_TEXT.get(kind, "Done in the order the backend asks for."))
        if change == "method":
            words = {"set_aside": "set aside", "put_back": "put back from the cart", "move_to_bay": "picked from another bay",
                     "fix_in_bay": "moved in the bay", "restock": "restocked", "hold_pick": "held", "hold_place": "put down"}
            old_text = " and ".join(f"step {old['index']} ({words.get(old['kind'], old['kind'])})" for old in other_way)
            text.append(f"Done another way than the backend plan, which has it at {old_text or 'no step'}: "
                        "the route direction changes how this product reaches its bay.")
        if waits:
            shown = ", ".join(str(i) for i in waits[:3])
            text.append(f"It comes after step {shown} because that step empties the place it needs.")
        if row["blocked_steps"]:
            text.append("Its place is still taken here in both orders, so the order cannot fix it.")
        elif any(old["blocked_steps"] for old in olds) and kind not in ("set_aside", "hold_pick"):
            text.append("In the backend order its place was still taken when you got there. Here it is empty.")
        if change in ("moved", "merged", "held") and olds:
            saved = round(sum(old["travel_seconds"] for old in olds) - row["travel_seconds"], 1)
            if change == "moved" and abs(saved) >= TRAVEL_THRESHOLD_S:
                text.append(
                    f"Walking to it is about {abs(saved):g} s {'shorter' if saved > 0 else 'longer'} than at backend step "
                    f"{olds[0]['index']} (estimate)."
                )
        if change == "moved":
            strategy = str(step.get("ai_strategy") or "")
            base = strategy.replace("+refined", "")
            if base and base != "latest":
                text.append(f"This bay is ordered as {STRATEGY_TEXT.get(base, base)}"
                            + (", then fine-tuned to cut walking." if "refined" in strategy else "."))
            elif "refined" in strategy:
                text.append("Fine-tuned from the backend order to cut walking.")
        walk = _walk_text(row)
        notes.append({
            "ai_index": row["index"],
            "keys": row["keys"],
            "change": change,
            "differs": change != "same",
            "was": was,
            "waits_for": waits,
            "walk": walk,
            "why": " ".join(text),
        })
        for old in olds or other_way:
            backend_marks.setdefault(old["index"], {"ai_index": row["index"], "change": change})
    for row in latest_rows:
        backend_marks.setdefault(row["index"], {"ai_index": None, "change": "same"})
    total = len(ai_rows)
    differing = total - counts["same"]
    other = f", {counts['method']} done another way" if counts["method"] else ""
    summary = (
        f"{differing} of {total} AI steps differ from the backend order: "
        f"{counts['merged']} merged, {counts['held']} held in the hand, {counts['moved']} moved{other}. "
        f"{counts['same']} stay in the backend order."
    )
    return {
        "ai": notes,
        "backend": [dict(index=index, **mark) for index, mark in sorted(backend_marks.items())],
        "counts": dict(counts, total=total, differing=differing),
        "summary": summary,
    }


def accuracy(latest_steps, ai_steps, parity: Dict[str, Any]) -> Dict[str, Any]:
    """Whether the AI order leaves the shelf exactly as the backend order does, with what that does and does not prove."""
    from core.reset_optimizer import _final_shelf
    checks = parity.get("checks") or {}
    shelf_ai, shelf_backend = _final_shelf(ai_steps), _final_shelf(latest_steps)
    placements = sum(len(products) for products in shelf_backend.values())
    same = shelf_ai == shelf_backend
    ids_kept = bool(checks.get("same_action_ids", same))
    blocked = checks.get("blocked") or {}
    hand_ok = bool(checks.get("one_product_in_hand", True))
    ok = same and ids_kept and not parity.get("fallback_triggered", False)
    return {
        "ok": ok,
        "placements": placements,
        "positions": len(shelf_backend),
        "same_final_shelf": same,
        "action_ids_kept": ids_kept,
        "one_product_in_hand": hand_ok,
        "blocked_steps": {"backend": (blocked.get("latest") or {}).get("steps"), "ai": (blocked.get("ai") or {}).get("steps")},
        "text": (
            f"Every one of the {placements} product facings ends in the same place as in the backend plan, in {len(shelf_backend)} positions, "
            "and every backend action id is on a card. "
            if same and ids_kept else
            "The AI order did not pass the end-of-shelf check, so the phone keeps the backend order. "
        ) + (
            "This proves the AI order ends the same as the backend plan. It does not prove the backend plan matches the real planogram, "
            "and it cannot check what the person does at the shelf."
        ),
    }


# ---------------------------------------------------------------- the comparison

# Timing assumptions the win is tested against. Each scenario scales some of the constants in effort_model.
SENSITIVITY = {
    "walking time halved": {"bay_switch": 0.5, "shelf_change": 0.5, "lateral_position": 0.5},
    "walking time doubled": {"bay_switch": 2.0, "shelf_change": 2.0, "lateral_position": 2.0},
    "walking time removed": {"bay_switch": 0.0, "shelf_change": 0.0, "lateral_position": 0.0},
    "touch time halved": {"touch": 0.5},
    "touch time doubled": {"touch": 2.0},
    "card time doubled": {"card": 2.0},
    "blocked-step time removed": {"blocked_step": 0.0},
}


def _scaled(factors: Dict[str, float]) -> Dict[str, float]:
    out = dict(effort.SECONDS)
    for key, factor in factors.items():
        out[key] = out[key] * factor
    return out


def _clock(seconds: float) -> str:
    return f"{seconds / 60:.1f} min" if abs(seconds) >= 90 else f"{round(seconds):g} s"


def basis(latest_steps: List[Dict[str, Any]], ai_steps: List[Dict[str, Any]], winner: str) -> Dict[str, Any]:
    """What the win rests on: counted touches and steps first, estimated walking last, and whether it survives other timings.

    Touches, steps and blocked steps are counted from the actions. Seconds are estimates. A win that only comes from
    walking is labelled that way, because it depends on the walking constants.
    """
    latest_rows, ai_rows = sequence_metrics(latest_steps), sequence_metrics(ai_steps)
    lt, at = aggregate(latest_rows), aggregate(ai_rows)
    touches_saved = round(lt["touches"] - at["touches"], 2)
    steps_saved = lt["cards"] - at["cards"]
    est_saved = round(lt["est_seconds"] - at["est_seconds"], 1)
    work_saved = round(lt["work_seconds"] - at["work_seconds"], 1)
    travel_saved = round(lt["travel_seconds"] - at["travel_seconds"], 1)
    blocked_saved = round(lt["blocked_seconds"] - at["blocked_seconds"], 1)
    scenarios = []
    for name, factors in SENSITIVITY.items():
        seconds = _scaled(factors)
        lt_s = aggregate(sequence_metrics(latest_steps, seconds))
        at_s = aggregate(sequence_metrics(ai_steps, seconds))
        saved = round(lt_s["est_seconds"] - at_s["est_seconds"], 1)
        scenarios.append({"name": name, "saved_seconds": saved, "ai_shorter": saved > 0})
    holds = all(item["ai_shorter"] for item in scenarios)
    failing = [item["name"] for item in scenarios if not item["ai_shorter"]]
    if winner == "tie":
        strength = "none"
    elif winner == "backend":
        strength = "backend"
    elif touches_saved < 0 or steps_saved < 0:
        strength = "trade"
    elif touches_saved > 0 or steps_saved > 0:
        strength = "counted"
    else:
        strength = "walking_only"
    if strength == "trade":
        text = (f"The AI order does {-touches_saved:g} more physical touches and {-steps_saved} more steps, but walks less: "
                f"estimated time is about {_clock(est_saved)} shorter overall ({_clock(travel_saved)} less walking, "
                f"{_clock(-work_saved)} more work). This trade depends on the time estimates.")
    elif strength == "counted":
        text = (f"The AI order does {touches_saved:g} fewer physical touches and {steps_saved} fewer steps across the task "
                f"(counted from the actions). Estimated time is about {_clock(est_saved)} shorter, of which about "
                f"{_clock(work_saved)} is work and {_clock(travel_saved)} is walking.")
    elif strength == "walking_only":
        text = (f"The AI order does the same number of touches and steps. Its only advantage is about {_clock(est_saved)} less "
                "walking (an estimate), so treat it as a small improvement.")
    else:
        text = ""
    if strength in ("counted", "walking_only", "trade"):
        text += (" The win holds when walking, touch and card times are changed by the amounts tested." if holds
                 else f" The win does not hold when these timings change: {', '.join(failing)}.")
    return {
        "strength": strength,
        "touches_saved": touches_saved,
        "steps_saved": steps_saved,
        "est_seconds_saved": est_saved,
        "work_seconds_saved": work_saved,
        "travel_seconds_saved": travel_saved,
        "blocked_seconds_saved": blocked_saved,
        "counted_source": "touches, steps and blocked steps are counted from the actions",
        "estimate_source": "seconds come from fixed per-action constants in core/reset_effort_model.py",
        "sensitivity": scenarios,
        "holds_in_every_scenario": holds,
        "verdict": text,
    }


def _explain(overall: Dict[str, Dict[str, Any]], winner: str, bays: List[Dict[str, Any]], changes, parity,
             basis_text: str = "") -> str:
    def fmt(metric: str) -> str:
        v = overall[metric]
        if metric == "est_seconds":
            return f"est. time {v['backend'] / 60:.1f} min → {v['ai'] / 60:.1f} min"
        return f"{v['label'].lower()} {v['backend']:g} → {v['ai']:g}"
    if parity.get("fallback_triggered"):
        return ("The AI order failed a rule check, so the phone keeps the backend order. "
                f"Reason: {'; '.join(parity.get('fallback_reasons') or ['unknown'])}.")
    collapsed = sum(1 for c in changes if c["reason_code"] == "COLLAPSED_SAME_BAY_CART_TRIP")
    held = sum(1 for c in changes if c["reason_code"] == "HOLD_PIVOT_BREAKS_CYCLE")
    unblocked = sum(1 for c in changes if c["reason_code"] in ("DESTINATION_CLEARED_EARLIER", "REORDERED_TO_AVOID_BLOCK"))
    lead = basis_text or {"ai": "The AI order is less effort.", "backend": "The backend order is less effort.", "tie": "Both orders take the same effort."}[winner]
    parts = [
        lead,
        f"{fmt('cards')}, {fmt('touches')}, {fmt('est_seconds')} (estimate).",
    ]
    if collapsed:
        parts.append(f"{collapsed} same-bay cart trips became one direct move each.")
    if held:
        parts.append(f"{held} product(s) are held in the hand to break a ring of moves.")
    if unblocked:
        parts.append(f"{unblocked} step(s) are no longer blocked.")
    if overall["blocked_steps"]["ai"] and overall["blocked_steps"]["ai"] == overall["blocked_steps"]["backend"]:
        parts.append(f"{overall['blocked_steps']['ai']:g} step(s) stay blocked in both orders: no order can empty those places.")
    worse = [b["bay"] for b in bays if b["winner"] == "backend"]
    if worse:
        parts.append(f"The backend order is better in bay(s) {', '.join(str(b) for b in worse)}.")
    return " ".join(parts)


def bay_why(entry: Dict[str, Any], overall_saved: float, changes: List[Dict[str, Any]],
            latest_rows: List[Dict[str, Any]], ai_rows: List[Dict[str, Any]], frozen: List[int]) -> str:
    """Why this bay went to the AI order, the backend order, or stayed the same, in plain words."""
    bay = entry["bay"]
    b, a = entry["backend"], entry["ai"]
    seconds = round(a["est_seconds"] - b["est_seconds"], 1)
    winner = entry["winner"]
    notes: List[str] = []
    if bay in frozen:
        notes.append("A check found the AI order would block a place here that the backend order does not, so this bay was put back to the backend order.")
    if winner == "tie":
        notes.append("Both orders take the same steps, touches and time here.")
        return " ".join(notes)
    if winner == "ai":
        bits = []
        if a["cart_trips"] < b["cart_trips"]:
            bits.append(f"{b['cart_trips'] - a['cart_trips']} fewer cart trip(s)")
        if a["touches"] < b["touches"]:
            bits.append(f"{b['touches'] - a['touches']:g} fewer touches")
        if a["cards"] < b["cards"]:
            bits.append(f"{b['cards'] - a['cards']} fewer steps")
        if a["blocked_steps"] < b["blocked_steps"]:
            bits.append(f"{b['blocked_steps'] - a['blocked_steps']} fewer blocked step(s)")
        if a["travel_seconds"] < b["travel_seconds"]:
            bits.append(f"{b['travel_seconds'] - a['travel_seconds']:g} s less walking")
        notes.append(f"The AI order saves {-seconds:g} s (estimate): " + (", ".join(bits) or "less effort overall") + ".")
        return " ".join(notes)
    causes = []
    if a["blocked_steps"] > b["blocked_steps"]:
        causes.append(f"{a['blocked_steps'] - b['blocked_steps']} more blocked step(s)")
    if a["touches"] > b["touches"]:
        causes.append(f"{a['touches'] - b['touches']:g} more touches")
    if a["cards"] > b["cards"]:
        causes.append(f"{a['cards'] - b['cards']} more steps")
    if a["travel_seconds"] > b["travel_seconds"]:
        causes.append(f"{round(a['travel_seconds'] - b['travel_seconds'], 1):g} s more walking")
    notes.append(f"The AI order is {seconds:g} s slower here (estimate): {', '.join(causes) or 'a small difference in time'}.")
    same_work = a["cards"] == b["cards"] and a["touches"] == b["touches"] and a["blocked_steps"] == b["blocked_steps"]
    if same_work:
        notes.append("It does the same steps and touches, so only the walking differs.")
    longer = sorted(
        (c for c in changes if c["bay"] == bay and c["reason_code"] == "LONGER_TRAVEL"),
        key=lambda c: c["seconds_saved"],
    )[:2]
    for change in longer:
        notes.append(
            f"{change['product']} (AI step {change['ai_index']}, backend step {', '.join(str(i) for i in change['baseline_indexes'])}) "
            f"costs {-change['seconds_saved']:g} s more walking: the step before it ends farther away than in the backend order."
        )
    if longer:
        notes.append("The AI orders each phase and bay on its own and does not look ahead to where the next one starts.")
    if overall_saved > 0:
        notes.append(f"Over the whole task the AI order is still {overall_saved:g} s faster.")
    return " ".join(notes)


def compare_sequences(latest: Dict[str, Any], ai: Dict[str, Any], parity: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Headline, per-bay and per-step comparison of two presented orders (each a dict with `steps`)."""
    parity = parity or {}
    latest_steps, ai_steps = latest["steps"], ai["steps"]
    latest_rows, ai_rows = sequence_metrics(latest_steps), sequence_metrics(ai_steps)
    latest_total, ai_total = aggregate(latest_rows), aggregate(ai_rows)
    overall = {metric: verdict(metric, latest_total[metric], ai_total[metric]) for metric in VERDICT_METRICS}
    winner = _winner(overall)
    latest_bays, ai_bays = by_bay(latest_rows), by_bay(ai_rows)
    bays = []
    for bay in sorted(set(latest_bays) | set(ai_bays)):
        lb = latest_bays.get(bay) or aggregate([])
        ab = ai_bays.get(bay) or aggregate([])
        verdicts = {metric: verdict(metric, lb[metric], ab[metric]) for metric in VERDICT_METRICS}
        bays.append({
            "bay": bay,
            "label": f"Bay {bay}" if bay >= 0 else "No bay",
            "verdicts": verdicts,
            "winner": _winner(verdicts),
            "backend": lb,
            "ai": ab,
        })
    changes = step_changes(latest_steps, ai_steps, latest_rows, ai_rows)
    overall_saved = round(latest_total["est_seconds"] - ai_total["est_seconds"], 1)
    win_basis = basis(latest_steps, ai_steps, winner)
    if parity.get("fallback_triggered"):
        win_basis["verdict"] = ""
    for entry in bays:
        entry["why"] = bay_why(entry, overall_saved, changes, latest_rows, ai_rows, list(parity.get("frozen_bays") or []))
    reason_counts: Dict[str, int] = {}
    for change in changes:
        reason_counts[change["reason_code"]] = reason_counts.get(change["reason_code"], 0) + 1
    return {
        "winner": winner,
        "headline": [overall[metric] for metric in HEADLINE],
        "overall": overall,
        "totals": {"backend": latest_total, "ai": ai_total},
        "bays": bays,
        "bays_ai_better": [b["bay"] for b in bays if b["winner"] == "ai"],
        "bays_backend_better": [b["bay"] for b in bays if b["winner"] == "backend"],
        "bays_tie": [b["bay"] for b in bays if b["winner"] == "tie"],
        "changes": changes,
        "step_notes": step_notes(latest_steps, ai_steps, latest_rows, ai_rows),
        "accuracy": accuracy(latest_steps, ai_steps, parity),
        "reason_counts": reason_counts,
        "per_step": {"backend": latest_rows, "ai": ai_rows},
        "parity": parity,
        "basis": win_basis,
        "explanation": _explain(overall, winner, bays, changes, parity, win_basis["verdict"]),
        "effort_model": effort.constants(),
        "rules": RULES,
        "method": [{"title": title, "text": text} for title, text in METHOD],
        "limits": list(LIMITS),
        "reasons": {code: {"title": title, "rules": rules} for code, (title, rules) in REASONS.items()},
    }


def compare_raw(raw: List[Dict[str, Any]], shelf_products=None, include_handled: bool = True) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Optimize `raw` and compare it with the latest phone order. Returns (optimized, comparison)."""
    from core.reset_optimizer import optimize_sequence

    optimized = optimize_sequence(raw, shelf_products, include_handled)
    parity = {
        "ok": optimized["validation"]["ok"],
        "fallback_triggered": optimized["fallback_triggered"],
        "fallback_reasons": optimized["fallback_reasons"],
        "checks": optimized["validation"]["checks"],
        "frozen_bays": optimized.get("frozen_bays") or [],
    }
    comparison = compare_sequences(optimized["baseline"], optimized, parity)
    return optimized, comparison
