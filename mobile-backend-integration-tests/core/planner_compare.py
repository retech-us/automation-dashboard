"""Compare the server planner (v2, planned by the backend) with the AI planner built from the raw list (v1) by the rule.

Both plans go through the same phone pipeline (core/backend_shelf_actions.mobile_display_actions), in the phone order
chosen (action plan on, or latest app), the same rule checks and the same effort numbers (core/reset_compare,
core/reset_effort_model). The AI planner is core/rule_plan.py.
"""

from collections import Counter
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core import ai_planner, reset_compare
from core.backend_shelf_actions import mobile_display_actions

PHASE_OF_ACTION = {
    "set_aside": "set_aside",
    "fix_position_fix_in_bay": "fix_in_bay",
    "increase_facings": "increase_facings",
    "fix_position_move_to_bay": "pick_from",
    "place_on_shelf_add_to_bay": "add_to_shelf",
    "place_on_shelf_restock": "restock",
}
_TAG = {"set_aside": "0", "add_to_shelf": "1", "fix_in_bay": "m", "backend_shelf_move": "m", "move_to_bay": "m", "restock": "f"}

METHOD = [
    ("Two planners, the same phone.",
     "The server planner (v2) is the list the backend already planned. The AI planner starts from the raw list (v1) and plans "
     "it itself under the rule. Both are played through the same phone pipeline, in the phone order you pick, and scored by the "
     "same effort numbers."),
    ("The rule, for both planners.",
     "Identify and remove first. Then bay by bay in number order. Inside a bay: set aside (hold a product to make room in this bay "
     "only), fix in bay, pick from other bays, add items, restock. Nothing is set aside to be put back in a later bay, and the cart "
     "is empty when a bay is finished."),
    ("How the AI plans.",
     "It keeps the rule's order. Inside each phase of a bay it walks the shelves serpentine, collects the fetches from one bay in one "
     "trip, and moves a card ahead of a blocked place only inside the same phase, when that cuts the estimated time and leaves the "
     "final shelf the same."),
    ("How the win is judged.",
     "Back and forth (bays walked), up and down (shelf changes), shortest path (positions walked), fastest (estimated time), and reset "
     "accuracy (blocked placements; the final shelf must be the same as the server's). Time is an estimate from fixed constants, "
     "not a measurement."),
]
LIMITS = [
    "A placement that no move in the list clears stays blocked in both plans.",
    "The AI does not yet use a hold (set aside inside the same bay) to make room, so its blocked placements can be higher than the server's.",
    "In the latest app order the phone sorts each phase by shelf and position, so the AI's order inside a phase shows only in action plan on.",
    "Walking and time come from fixed numbers (the effort model), not from the store.",
    "The AI search is greedy: it keeps the first change that passes and repeats.",
]
RULES = {
    "R1": "Identify and remove first, then bay by bay in number order.",
    "R2": "Inside a bay: set aside, fix in bay, pick from other bays, add items, restock, in that order.",
    "R3": "A product only goes to a place that is empty when it gets there.",
    "R4": "Every action of the task is in the plan once; no action is added or dropped.",
    "R5": "Nothing is set aside to be put back in a later bay. Nothing stays in the cart; at most one product held in the hand.",
    "R6": "The shelf ends up the same as the server's planned shelf.",
}


def _row_phase(row: Dict[str, Any]) -> str:
    group = row.get("ir_action_group") or {}
    subhead = str(group.get("subhead") or "")
    if subhead:
        return subhead
    for half in ("expected_position", "current_position"):
        action = ((row.get(half) or {}).get("action"))
        if action in PHASE_OF_ACTION:
            return PHASE_OF_ACTION[action]
    return "fix_in_bay"


def phone_steps(rows: Sequence[Dict[str, Any]], plan_order: bool = True, shelf_products=None) -> Dict[str, Any]:
    """The plan as the phone shows it, keyed so both plans line up action by action.

    `plan_order` True: the action plan is on, so the app keeps the order the rows are in.
    `plan_order` False: the latest app order, which sorts the cards by its own rules.
    """
    shown = mobile_display_actions(list(rows), shelf_products=shelf_products, include_handled=True, plan_order=plan_order)
    steps = shown["steps"]
    queue: Dict[Any, List[Dict[str, Any]]] = {}
    for row in rows:
        queue.setdefault(row.get("id"), []).append(row)
    seen: Counter = Counter()
    for position, step in enumerate(steps):
        candidates = queue.get(step.get("id")) or []
        row = candidates.pop(0) if candidates else {}
        group = row.get("ir_action_group") or {}
        tag = _TAG.get(step.get("type") or "", "x")
        if step.get("type") == "add_to_shelf" and str(group.get("subhead")) == "fix_in_bay":
            step["hold_in_hand"] = True
            step["hold"] = {"role": "place"}
        if step.get("type") == "set_aside" and str(group.get("subhead")) == "fix_in_bay":
            step["hold_in_hand"] = True
            step["hold"] = {"role": "pick"}
        key = f"{step.get('id')}:{tag}"
        seen[key] += 1
        step["seq_key"] = key if seen[key] == 1 else f"{key}#{seen[key]}"
        location = step.get("fromLocation") if step.get("type") == "set_aside" else (step.get("toLocation") or step.get("fromLocation"))
        step["phone_bay"] = reset_compare.effort._num((location or {}).get("bay"))
        step["plan_phase"] = _row_phase(row)
        step["plan_group"] = {"id": group.get("execution_group_id"), "type": group.get("sub_type"), "subhead": group.get("subhead")}
        if group.get("sub_type") == "fetch_trip" and step.get("type") == "move_to_bay":
            step["trip_id"] = group.get("execution_group_id")
        ai_step = row.get("ai_step") or {}
        if ai_step:
            step["ai_why"] = ai_step.get("why") or ""
            step["ai_strategy"] = ai_step.get("choice") or ""
    return {"steps": steps, "hidden": shown.get("hidden") or [], "summary": shown.get("summary") or ""}


def _phase_order_ok(steps: List[Dict[str, Any]]) -> Tuple[bool, List[str]]:
    """Every phase break in the plan (all of them, not only the first few)."""
    order = {phase: n for n, phase in enumerate(ai_planner.PHASES)}
    problems: List[str] = []
    finished_bays: set = set()
    current_bay, last = None, -1
    for step in steps:
        bay, phase = step.get("phone_bay"), order.get(step.get("plan_phase"), 1)
        if bay != current_bay:
            if bay in finished_bays:
                problems.append(f"Bay {bay} is worked again at step {step['index']} after another bay.")
            if current_bay is not None:
                finished_bays.add(current_bay)
            current_bay, last = bay, -1
        if phase < last:
            problems.append(f"Step {step['index']} goes back to {step.get('plan_phase')} in Bay {bay}.")
        last = max(last, phase)
    return not problems, problems


def _phase_count(rows: Sequence[Dict[str, Any]], plan_order: bool = True, shelf_products=None) -> int:
    """Phase breaks in a plan as the phone runs it. The server's own order has some, so the AI is held to no more than the server's."""
    return len(_phase_order_ok(phone_steps(rows, plan_order, shelf_products)["steps"])[1])


def rule_checks(rows: Sequence[Dict[str, Any]], steps: List[Dict[str, Any]], report_ids: set) -> Dict[str, Any]:
    ids = {row.get("id") for row in rows}
    cart: Counter = Counter()
    left_in_cart = 0
    held: Counter = Counter()
    peak = 0
    for step in steps:
        if step.get("type") == "set_aside" and not step.get("hold_in_hand"):
            cart[step.get("id")] += 1
        elif step.get("type") == "add_to_shelf" and not step.get("hold_in_hand"):
            if cart[step.get("id")]:
                cart[step.get("id")] -= 1
        if step.get("hold_in_hand"):
            if (step.get("hold") or {}).get("role") == "pick":
                held[step.get("id")] += 1
            elif held[step.get("id")]:
                held[step.get("id")] -= 1
            # A place with nothing held is a one-card move: picked up and put down on the same card.
            peak = max(peak, sum(held.values()))
    hand = sum(held.values())
    left_in_cart = sum(cart.values())
    phases_ok, phase_problems = _phase_order_ok(steps)
    blocked = sum(1 for step in steps if (step.get("target_occupancy") or {}).get("blocking"))
    return {
        "every_action_planned": ids == report_ids,
        "missing_actions": sorted(report_ids - ids)[:10],
        "phases_in_order": phases_ok,
        "phase_count": len(phase_problems),
        "phase_problems": phase_problems[:5],
        "nothing_left_in_cart": left_in_cart == 0,
        "left_in_cart": left_in_cart,
        "one_product_in_hand": peak <= 1 and hand == 0,
        "hand_peak": peak,
        "blocked_steps": blocked,
    }


def _version_label(meta: Dict[str, Any]) -> Dict[str, Any]:
    version = meta.get("version")
    served = int(version) if str(version or "").isdigit() else 1
    return {
        "served_version": served,
        "plan_version": meta.get("plan_version"),
        "is_v2": served == 2,
        "label": "Backend planner (v2)" if served == 2 else "Backend order (v1: the server did not serve the v2 plan)",
    }


SMALL_WIN_PCT = 3.0


def _plural(n: int, word: str, many: Optional[str] = None) -> str:
    return f"{n} {word if n == 1 else (many or word + 's')}"


def _failing(basis: Dict[str, Any]) -> List[str]:
    """Timing changes under which the AI loses its win. A walking-only win always ends when walking is free, so that case says nothing."""
    names = [s["name"] for s in basis.get("sensitivity") or [] if not s.get("ai_shorter")]
    if basis.get("strength") == "walking_only":
        names = [n for n in names if n != "walking time removed"]
    return names


def recommendation(comparison: Dict[str, Any]) -> Dict[str, Any]:
    """One plain answer for the task: which planner to use, why, and how sure the numbers are."""
    clock = reset_compare._clock
    parity, basis = comparison.get("parity") or {}, comparison.get("basis") or {}
    backend_s = comparison["totals"]["backend"]["est_seconds"]
    ai_s = comparison["totals"]["ai"]["est_seconds"]
    saved = round(backend_s - ai_s, 1)
    pct = round(saved / backend_s * 100, 1) if backend_s else 0.0
    touches, steps = basis.get("touches_saved", 0), basis.get("steps_saved", 0)
    failing = _failing(basis)
    holds = not failing
    if parity.get("fallback_triggered"):
        return {"pick": "backend", "confidence": "high", "title": "Backend planner is better for this task",
                "reason": f"The AI plan broke a rule ({'; '.join(parity.get('fallback_reasons') or [])}), so it cannot be used."}
    if comparison.get("winner") == "backend":
        return {"pick": "backend", "confidence": "high" if touches < 0 or steps < 0 else "medium",
                "title": "Backend planner is better for this task",
                "reason": f"The AI plan takes about {clock(-saved)} longer ({-pct:g}%)"
                          + (f" and does {-touches:g} more touches." if touches < 0 else ".")}
    if saved <= 0 or (touches == 0 and steps == 0 and pct < 1):
        return {"pick": "same", "confidence": "high", "title": "Both planners are about the same for this task",
                "reason": "Same touches and steps, and the time differs by less than 1%."}
    if touches < 0 or steps < 0:
        extra = f"{-touches:g} more touches and {-steps} more steps"
        if holds:
            return {"pick": "ai", "confidence": "medium", "title": "AI planner is better for this task",
                    "reason": f"About {clock(saved)} faster ({pct:g}%) even though it does {extra}: the walking it saves "
                              "outweighs the extra work under every timing tested."}
        return {"pick": "backend", "confidence": "medium", "title": "Backend planner is better for this task",
                "reason": f"The AI plan is only about {clock(saved)} faster on the estimate ({pct:g}%) while doing {extra}. "
                          f"That win disappears if {', '.join(failing)}, so the plan with less work is the safer choice."}
    if touches > 0 or steps > 0:
        return {"pick": "ai", "confidence": "high" if holds else "medium", "title": "AI planner is better for this task",
                "reason": f"{_plural(int(touches), 'fewer touch', 'fewer touches')} and {_plural(int(steps), 'fewer step')}, "
                          f"about {clock(saved)} faster ({pct:g}%)."
                          + ("" if holds else f" The time win is smaller if {', '.join(failing)}.")}
    if pct >= SMALL_WIN_PCT:
        title = "AI planner is better for this task" if pct >= 10 else "AI planner is slightly better for this task"
        return {"pick": "ai", "confidence": "low", "title": title,
                "reason": f"Same touches and steps; about {clock(saved)} less walking and bending ({pct:g}%). "
                          + ("The win holds whatever the walking speed." if holds else f"The win disappears if {', '.join(failing)}.")}
    return {"pick": "same", "confidence": "low", "title": "Both planners are about the same for this task",
            "reason": f"Same touches and steps; the AI only saves about {clock(saved)} of walking ({pct:g}%), "
                      "which is within the error of the time estimate."}


def task_story(comparison: Dict[str, Any], ai_rows: Sequence[Dict[str, Any]]) -> Dict[str, List[str]]:
    """How the AI planned this task and where it is not better, from this task's numbers."""
    clock = reset_compare._clock
    totals = comparison["totals"]
    planner, notes = comparison["planner"], comparison.get("step_notes") or {}
    acts, ai_info = planner["actions"], planner["ai"]
    b, a = totals["backend"], totals["ai"]
    built: List[str] = []
    built.append(f"Started from the raw list (v1): {acts['raw_rows']} rows, {acts['planned']} actions to plan"
                 + (f"; {acts['repeated_rows']} repeated row(s) are units carried on their action's card." if acts.get("repeated_rows") else "."))
    built.append("Planned by the rule: identify and remove first, then bay by bay in number order, with the phases in order inside each bay.")
    built.append(f"Moved {_plural(ai_info['changes'], 'card')} ahead of a blocked place inside a phase, out of "
                 f"{ai_info['evaluations']} orders tried. Fetch trips: {ai_info['trips']} (server planner: {planner['backend']['trips']}).")
    built.append(f"Bays walked {b['bay_switches']:g} → {a['bay_switches']:g}; shelf changes {b['shelf_changes']:g} → {a['shelf_changes']:g}; "
                 f"positions walked {b['lateral']:g} → {a['lateral']:g}; estimated time {clock(b['est_seconds'])} → {clock(a['est_seconds'])}.")
    not_better: List[str] = []
    if a["blocked_steps"] > b["blocked_steps"]:
        not_better.append(f"Blocked placements {a['blocked_steps']:g} (AI) against {b['blocked_steps']:g} (server planner): the AI does not "
                          "yet use a hold to make room in the same bay.")
    if a["bay_switches"] > b["bay_switches"]:
        not_better.append(f"The AI walks between bays more often ({a['bay_switches']:g} against {b['bay_switches']:g}).")
    if a["est_seconds"] > b["est_seconds"]:
        not_better.append(f"The server planner is faster on the estimate ({clock(b['est_seconds'])} against {clock(a['est_seconds'])}).")
    if not planner["ai"]["same_final_shelf"]:
        not_better.append("The AI's final shelf is not the same as the server's: the reset is not right.")
    not_better.append("Times are estimates from fixed constants, not measured in the store.")
    return {"built": built, "not_better": not_better}


_PLAN_WORDS = (("AI order", "AI plan"), ("backend order", "backend plan"), ("Backend order", "Backend plan"),
               ("both orders", "both plans"), ("Both orders", "Both plans"))


def plan_words(value):
    """The shared comparison text speaks of orders; here two whole plans are compared."""
    if isinstance(value, str):
        for old, new in _PLAN_WORDS:
            value = value.replace(old, new)
        return value
    if isinstance(value, list):
        return [plan_words(v) for v in value]
    if isinstance(value, dict):
        return {k: plan_words(v) for k, v in value.items()}
    return value


COUNTED = ("blocked_steps", "touches", "cards", "cart_trips", "bay_switches", "shelf_changes", "lateral")
COUNTED_TEXT = {
    "blocked_steps": "blocked steps", "touches": "touches", "cards": "steps", "cart_trips": "cart trips",
    "bay_switches": "bays walked", "shelf_changes": "shelf changes", "lateral": "positions walked",
}


def counted(rows: Sequence[Dict[str, Any]], plan_order: bool = True, shelf_products=None) -> Tuple[Tuple, Dict[int, Tuple]]:
    """The counted measures of a plan on the phone, for the whole task and per bay. No time constants."""
    per_step = reset_compare.sequence_metrics(phone_steps(rows, plan_order, shelf_products)["steps"])
    total = reset_compare.aggregate(per_step)
    bays = reset_compare.by_bay(per_step)
    return tuple(total[k] for k in COUNTED), {bay: tuple(v[k] for k in COUNTED) for bay, v in bays.items()}


def _plain_reference(raw_rows, plan_order, shelf_products) -> Dict[str, Any]:
    """The server's plain list, as the page plays it today. For information only."""
    total = reset_compare.aggregate(reset_compare.sequence_metrics(phone_steps(raw_rows, plan_order, shelf_products)["steps"]))
    return {"label": "the server's plain list, as the page plays it today", "cards": total["cards"], "touches": total["touches"],
            "bay_switches": total["bay_switches"], "blocked_steps": total["blocked_steps"], "est_seconds": round(total["est_seconds"], 1)}


JUDGE = [
    ("back_and_forth", "bay_switches", "Back and forth: bays walked"),
    ("up_and_down", "shelf_changes", "Up and down: shelf changes"),
    ("shortest_path", "lateral", "Shortest path: positions walked"),
    ("fastest", "est_seconds", "Fastest: estimated time"),
    ("accuracy", "blocked_steps", "Reset accuracy: blocked placements"),
    ("work", "touches", "Work: touches"),
]


def judge(totals: Dict[str, Any]) -> Dict[str, Any]:
    """Each win criterion, who is lower on it, and the count. A tie is a tie."""
    rows = []
    for key, metric, label in JUDGE:
        b, a = totals["backend"][metric], totals["ai"][metric]
        winner = "tie" if abs(a - b) < 1e-9 else ("ai" if a < b else "backend")
        rows.append({"criterion": key, "label": label, "backend": round(b, 1), "ai": round(a, 1), "winner": winner})
    count = Counter(r["winner"] for r in rows)
    return {"rows": rows, "ai_wins": count.get("ai", 0), "backend_wins": count.get("backend", 0), "ties": count.get("tie", 0)}


def compare_plans(raw_rows: Sequence[Dict[str, Any]], v2_rows: Sequence[Dict[str, Any]],
                  v2_meta: Optional[Dict[str, Any]] = None, plan_order: bool = True, shelf_products=None) -> Dict[str, Any]:
    """The server planner (v2) against the AI planner built from the raw list (v1) by the rule. Same phone run for both.

    `plan_order` True: action plan on (the phone keeps the order); False: latest app order (the phone sorts by the rule).
    """
    from core import rule_plan

    reports, skipped = ai_planner.reports_from_rows(raw_rows)
    report_ids = {r.id for r in reports}
    ai = rule_plan.improve(rule_plan.rule_sequence(rule_plan.one_card_per_action(raw_rows)), shelf_products)
    ai_rows = rule_plan._with_fetch_trips(ai["sequence"])
    backend_plan = phone_steps(v2_rows, plan_order, shelf_products)
    ai_plan = phone_steps(ai_rows, plan_order, shelf_products)
    backend_checks = rule_checks(_planned_rows(v2_rows), backend_plan["steps"], report_ids)
    ai_checks = rule_checks(_planned_rows(ai_rows), ai_plan["steps"], report_ids)
    # The rule is about each plan's own order. In latest app order the app sorts the cards itself, so the check reads
    # the plan as the planner wrote it, not the app's sort.
    backend_rule = rule_plan.rule_problems(v2_rows, shelf_products, True)
    ai_rule = rule_plan.rule_problems(ai_rows, shelf_products, True)
    from core.reset_optimizer import _final_shelf
    same_shelf = _final_shelf(backend_plan["steps"]) == _final_shelf(ai_plan["steps"])
    rule_ok = ai_rule["bay_goes_back"] == 0 and ai_rule["phase_goes_back"] == 0
    ai_ok = (all(ai_checks[k] for k in ("every_action_planned", "nothing_left_in_cart", "one_product_in_hand")) and rule_ok and same_shelf)
    failures = [text for key, text in (
        ("every_action_planned", "R4: an action is missing or repeated in the AI plan"),
        ("nothing_left_in_cart", "R5: a product is left in the cart"),
        ("one_product_in_hand", "R5: more than one product held"),
    ) if not ai_checks[key]] + (
        [f"R1/R2: the AI plan goes back to a bay or a phase {ai_rule['bay_goes_back'] + ai_rule['phase_goes_back']} time(s)"] if not rule_ok else []
    ) + ([] if same_shelf else ["R6: the shelf does not end up the same as the server's"])
    parity = {
        "ok": ai_ok,
        "fallback_triggered": not ai_ok,
        "fallback_reasons": failures,
        "checks": {
            "same_action_ids": ai_checks["every_action_planned"] and backend_checks["every_action_planned"],
            "same_final_shelf": same_shelf,
            "one_product_in_hand": ai_checks["one_product_in_hand"],
            "blocked": {"latest": {"steps": backend_checks["blocked_steps"]}, "ai": {"steps": ai_checks["blocked_steps"]}},
            "hand_peak": ai_checks["hand_peak"],
            "backend": {**backend_checks, "bay_goes_back": backend_rule["bay_goes_back"], "phase_goes_back": backend_rule["phase_goes_back"]},
            "ai": {**ai_checks, "bay_goes_back": ai_rule["bay_goes_back"], "phase_goes_back": ai_rule["phase_goes_back"]},
        },
        "frozen_bays": [],
    }
    comparison = reset_compare.compare_sequences(backend_plan, ai_plan, parity)
    comparison["method"] = [{"title": title, "text": text} for title, text in METHOD]
    comparison["limits"] = list(LIMITS)
    comparison["rules"] = dict(RULES)
    comparison["phone_order"] = "plan" if plan_order else "latest"
    comparison["judge"] = judge(comparison["totals"])
    skipped_rows = [{"id": row.get("id"), "action": row.get("action"), "state": row.get("state")}
                    for row in raw_rows if row.get("action") in ai_planner._SKIPPED_ACTIONS]
    repeated = len(raw_rows) - len({row.get("id") for row in raw_rows}) if raw_rows else 0
    comparison["planner"] = {
        "backend": {
            "label": "the server planner (v2), already planned by the backend",
            "trips": _trip_count(v2_rows),
            "version": _version_label(v2_meta or {"version": 2})["label"],
        },
        "ai": {
            "label": "AI planner, built from the raw list (v1) by the rule",
            "changes": ai["accepted"],
            "evaluations": ai["evaluations"],
            "trips": _trip_count(ai_rows),
            "same_final_shelf": same_shelf,
            "blocked": {"backend": backend_checks["blocked_steps"], "ai": ai_checks["blocked_steps"]},
        },
        "actions": {
            "planned": len(report_ids),
            "raw_rows": len(raw_rows),
            "repeated_rows": repeated,
            "v2_rows": len(v2_rows),
            "skipped": skipped_rows,
            "skipped_note": (
                f"{len({s['id'] for s in skipped_rows})} action(s) in the raw list are not set-bay actions "
                f"({', '.join(sorted({str(s['action']) for s in skipped_rows}))}); neither plan moves them."
                if skipped_rows else ""
            ),
        },
    }
    comparison["reference"] = _plain_reference(raw_rows, plan_order, shelf_products)
    comparison["engine"] = {
        "order_by": "AI planner (core/rule_plan.py): the raw list planned by the rule; no language model",
        "language_model_used_for_order": False,
        "wording_by": "Computed text",
    }
    comparison["recommendation"] = recommendation(comparison)
    comparison["how"] = task_story(comparison, ai_rows)
    return {
        "comparison": plan_words(comparison),
        "plans": {"backend": backend_plan, "ai": ai_plan},
        "ai_rows": ai_rows,
    }


def _planned_rows(rows: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [row for row in rows if row.get("action") not in ai_planner._SKIPPED_ACTIONS]


def _trip_count(rows: Sequence[Dict[str, Any]]) -> int:
    return len({(r.get("ir_action_group") or {}).get("execution_group_id") for r in rows
                if (r.get("ir_action_group") or {}).get("sub_type") == "fetch_trip"})
