import json
import sys
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path
from unittest import mock

TESTS_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS_ROOT))

from core import ai_planner, planner_compare, planner_compare_api as api, rule_plan  # noqa: E402
from core.reset_optimizer import _final_shelf  # noqa: E402

TASK = "45794304"
HAVE_SNAPSHOTS = (api.raw_snapshot(TASK).exists() or api.shared_raw_snapshot(TASK).exists()) and api.v2_snapshot(TASK).exists()
HAVE_SHELF = api.shelf_snapshot(TASK).exists()
PAGE = (TESTS_ROOT.parent / "shelf_reset_mobile.html").read_text(encoding="utf-8")


def _shelf(task):
    """The occupancy the page reads from the before-photo scan, when it was saved for this task."""
    if not api.shelf_snapshot(task).exists():
        return None
    return api.shelf_from_json(json.loads(api.shelf_snapshot(task).read_text(encoding="utf-8")))


def _groups(rows):
    ids, kind = defaultdict(set), {}
    for row in rows:
        group = row.get("ir_action_group") or {}
        ids[group.get("execution_group_id")].add(row["id"])
        kind[group.get("execution_group_id")] = (group.get("sub_type"), group.get("subhead"))
    return {(kind[key], frozenset(members)) for key, members in ids.items()}


def _subheads(rows):
    out = defaultdict(set)
    for row in rows:
        out[row["id"]].add((row.get("ir_action_group") or {}).get("subhead"))
    return dict(out)


class VersionLabelTests(unittest.TestCase):
    def test_v2_and_the_v1_fallback_are_labelled(self):
        self.assertEqual(planner_compare._version_label({"version": 2, "plan_version": 1})["label"], "Backend planner (v2)")
        served_v1 = planner_compare._version_label({})
        self.assertFalse(served_v1["is_v2"])
        self.assertIn("v1", served_v1["label"])

    def test_shared_text_speaks_of_plans(self):
        self.assertEqual(
            planner_compare.plan_words({"a": ["The AI order beats the backend order.", 3]}),
            {"a": ["The AI plan beats the backend plan.", 3]},
        )


def _comparison(backend_s, ai_s, touches_saved=0, steps_saved=0, strength="walking_only", failing=(), winner="ai", parity_failed=False):
    return {
        "winner": winner,
        "totals": {"backend": {"est_seconds": backend_s}, "ai": {"est_seconds": ai_s}},
        "parity": {"fallback_triggered": parity_failed, "fallback_reasons": ["R5: more than one product held"] if parity_failed else []},
        "basis": {"strength": strength, "touches_saved": touches_saved, "steps_saved": steps_saved,
                  "sensitivity": [{"name": n, "ai_shorter": False} for n in failing] + [{"name": "touch time doubled", "ai_shorter": True}]},
    }


class RecommendationTests(unittest.TestCase):
    def pick(self, *args, **kwargs):
        return planner_compare.recommendation(_comparison(*args, **kwargs))

    def test_fewer_touches_is_a_sure_ai_win(self):
        rec = self.pick(1000, 900, touches_saved=20, steps_saved=10, strength="counted")
        self.assertEqual((rec["pick"], rec["confidence"]), ("ai", "high"))
        self.assertIn("20 fewer touches", rec["reason"])

    def test_walking_only_is_slightly_better_or_the_same(self):
        rec = self.pick(1000, 950, failing=("walking time removed",))
        self.assertEqual((rec["pick"], rec["confidence"]), ("ai", "low"))
        self.assertIn("slightly better", rec["title"])
        self.assertNotIn("walking time removed", rec["reason"])
        self.assertEqual(self.pick(1000, 980)["pick"], "same")

    def test_a_large_walking_only_win_is_called_better(self):
        rec = self.pick(1000, 850, failing=("walking time removed",))
        self.assertEqual(rec["title"], "AI planner is better for this task")
        self.assertEqual(rec["pick"], "ai")

    def test_more_work_for_a_fragile_time_win_picks_the_backend(self):
        rec = self.pick(1000, 960, touches_saved=-32, steps_saved=-16, strength="trade", failing=("walking time halved",))
        self.assertEqual(rec["pick"], "backend")
        self.assertIn("32 more touches", rec["reason"])
        self.assertEqual(self.pick(1000, 960, touches_saved=-4, steps_saved=-2, strength="trade")["pick"], "ai")

    def test_a_broken_rule_or_a_slower_plan_picks_the_backend(self):
        self.assertEqual(self.pick(1000, 900, parity_failed=True)["pick"], "backend")
        self.assertEqual(self.pick(1000, 1100, winner="backend", strength="backend")["pick"], "backend")


class HandCheckTests(unittest.TestCase):
    def test_a_one_card_move_does_not_count_as_a_place_without_a_pick(self):
        steps = [
            {"id": 1, "type": "add_to_shelf", "hold_in_hand": True, "hold": {"role": "place"}},
            {"id": 2, "type": "set_aside", "hold_in_hand": True, "hold": {"role": "pick"}},
            {"id": 2, "type": "add_to_shelf", "hold_in_hand": True, "hold": {"role": "place"}},
        ]
        checks = planner_compare.rule_checks([{"id": 1}, {"id": 2}], steps, {1, 2})
        self.assertTrue(checks["one_product_in_hand"])
        self.assertEqual(checks["hand_peak"], 1)

    def test_two_products_held_at_once_fails(self):
        steps = [
            {"id": 1, "type": "set_aside", "hold_in_hand": True, "hold": {"role": "pick"}},
            {"id": 2, "type": "set_aside", "hold_in_hand": True, "hold": {"role": "pick"}},
            {"id": 1, "type": "add_to_shelf", "hold_in_hand": True, "hold": {"role": "place"}},
            {"id": 2, "type": "add_to_shelf", "hold_in_hand": True, "hold": {"role": "place"}},
        ]
        self.assertFalse(planner_compare.rule_checks([{"id": 1}, {"id": 2}], steps, {1, 2})["one_product_in_hand"])

    def test_the_phase_breaks_are_counted_in_full(self):
        steps = [
            {"index": 1, "id": 1, "phone_bay": 1, "plan_phase": "fix_in_bay"},
            {"index": 2, "id": 2, "phone_bay": 1, "plan_phase": "set_aside"},
            {"index": 3, "id": 3, "phone_bay": 1, "plan_phase": "set_aside"},
            {"index": 4, "id": 4, "phone_bay": 1, "plan_phase": "set_aside"},
        ]
        checks = planner_compare.rule_checks([{"id": n} for n in range(1, 5)], steps, {1, 2, 3, 4})
        self.assertEqual(checks["phase_count"], 3)
        self.assertFalse(checks["phases_in_order"])


@unittest.skipUnless(HAVE_SNAPSHOTS, "needs the saved raw and v2 action lists of Task 45794304")
class PlannerOnTaskTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw, cls.v2, cls.meta = api._load(TASK)
        cls.shelf = _shelf(TASK)

    def test_the_route_builder_is_kept_but_not_compared(self):
        # The old route builder (v1 AI) is kept as a module; the comparison no longer plays its plan.
        ai = ai_planner.plan(self.raw, directions=("forward",))
        self.assertEqual({s["action"] for s in ai["skipped"]}, {"ACTION_REMOVE"})

    def test_both_plans_pass_the_rule_checks_and_end_the_same(self):
        out = planner_compare.compare_plans(self.raw, self.v2, self.meta, shelf_products=self.shelf)
        comparison = out["comparison"]
        parity = comparison["parity"]
        self.assertTrue(parity["ok"], parity["fallback_reasons"])
        self.assertFalse(parity["fallback_triggered"])
        for side in ("backend", "ai"):
            checks = parity["checks"][side]
            for key in ("every_action_planned", "nothing_left_in_cart", "one_product_in_hand"):
                self.assertTrue(checks[key], (side, key))
        self.assertEqual(parity["checks"]["ai"]["bay_goes_back"], 0)
        self.assertEqual(parity["checks"]["ai"]["phase_goes_back"], 0)
        self.assertTrue(parity["checks"]["same_final_shelf"])
        self.assertEqual(comparison["planner"]["backend"]["label"], "the server planner (v2), already planned by the backend")
        self.assertIn("ACTION_REMOVE", comparison["planner"]["actions"]["skipped_note"])

    def test_the_judge_counts_each_criterion_once(self):
        comparison = planner_compare.compare_plans(self.raw, self.v2, self.meta, shelf_products=self.shelf)["comparison"]
        judge = comparison["judge"]
        self.assertEqual(len(judge["rows"]), 6)
        self.assertEqual(judge["ai_wins"] + judge["backend_wins"] + judge["ties"], 6)
        self.assertEqual({r["criterion"] for r in judge["rows"]},
                         {"back_and_forth", "up_and_down", "shortest_path", "fastest", "accuracy", "work"})

    def test_the_story_is_built_from_this_task(self):
        comparison = planner_compare.compare_plans(self.raw, self.v2, self.meta, shelf_products=self.shelf)["comparison"]
        built = comparison["how"]["built"]
        self.assertIn(f"{comparison['planner']['actions']['raw_rows']} rows", built[0])
        self.assertTrue(any(t.startswith("Moved ") for t in built))
        self.assertIn(comparison["recommendation"]["pick"], ("ai", "backend", "same"))

    def test_a_missing_action_fails_the_rule_check(self):
        dropped = self.raw[0]["id"]
        plan = ai_planner.plan(self.raw, directions=("forward",))
        rows = [r for r in plan["rows"] if r["id"] != dropped]
        checks = planner_compare.rule_checks(rows, planner_compare.phone_steps(rows)["steps"], {r["id"] for r in self.v2})
        self.assertFalse(checks["every_action_planned"])


@unittest.skipUnless(HAVE_SNAPSHOTS, "needs the saved raw and v2 action lists of Task 45794304")
class RulePlanTests(unittest.TestCase):
    """The AI planner is built from the raw list (v1) by the rule: identify and remove first, bay by bay, phases in order."""

    @classmethod
    def setUpClass(cls):
        cls.raw, cls.v2, cls.meta = api._load(TASK)
        cls.shelf = _shelf(TASK)

    def test_one_card_per_action_keeps_every_action_once(self):
        cards = rule_plan.one_card_per_action(self.raw)
        set_bay = [r for r in cards if r.get("action") not in ("ACTION_REMOVE", "ACTION_IDENTIFY", "ACTION_IDENTIFIED", "ACTION_UNIDENTIFIED")]
        self.assertEqual(len({r["id"] for r in set_bay}), len(set_bay))
        self.assertEqual({r["id"] for r in cards}, {r["id"] for r in self.raw})

    def test_identify_and_remove_come_first(self):
        sequence = rule_plan.rule_sequence(rule_plan.one_card_per_action(self.raw))
        front = [r for r in sequence if r.get("action") == "ACTION_REMOVE"]
        self.assertTrue(front)
        self.assertEqual(sequence[:len(front)], front)

    def test_the_rule_order_has_no_bay_or_phase_break(self):
        rows = rule_plan.rule_order(rule_plan.one_card_per_action(self.raw))
        problems = rule_plan.rule_problems(rows, self.shelf)
        self.assertEqual(problems["bay_goes_back"], 0)
        self.assertEqual(problems["phase_goes_back"], 0)

    def test_fetches_are_labelled_as_trips(self):
        rows = rule_plan.rule_order(rule_plan.one_card_per_action(self.raw))
        trips = {(r.get("ir_action_group") or {}).get("execution_group_id") for r in rows
                 if (r.get("ir_action_group") or {}).get("sub_type") == "fetch_trip"}
        self.assertTrue(trips)
        self.assertTrue(all(str(t).startswith("rule-trip-") for t in trips))

    def test_the_search_never_changes_the_final_shelf_or_adds_time(self):
        base = rule_plan.rule_sequence(rule_plan.one_card_per_action(self.raw))
        out = rule_plan.improve(base, self.shelf)
        before_steps, before = rule_plan._run(base, self.shelf)
        after_steps, after = rule_plan._run(out["sequence"], self.shelf)
        self.assertLessEqual(after["est_seconds"], before["est_seconds"])
        self.assertEqual(_final_shelf(after_steps), _final_shelf(before_steps))
        self.assertEqual(sorted(id(r) for r in out["sequence"]), sorted(id(r) for r in base))


@unittest.skipUnless(HAVE_SNAPSHOTS, "needs the saved raw and v2 action lists of Task 45794304")
class ReferenceTests(unittest.TestCase):
    def test_the_plain_list_is_a_reference_only(self):
        raw, v2, meta = api._load(TASK)
        comparison = planner_compare.compare_plans(raw, v2, meta)["comparison"]
        self.assertEqual(comparison["reference"]["cards"], len(planner_compare.phone_steps(raw)["steps"]))

    def test_api_reads_live_saves_snapshots_and_falls_back(self):
        calls = []

        raw, v2, meta = api._load(TASK)

        def fetch(query):
            calls.append(query)
            return (raw, {}, "raw-url") if query == api.RAW_QUERY else (v2, dict(meta), "v2-url")

        with tempfile.TemporaryDirectory() as folder, mock.patch.object(api, "REPORTS_DIR", Path(folder)):
            live = api.handle({"task_id": TASK, "use_model": False}, fetch)
            self.assertEqual(live["status"], "success")
            self.assertEqual(live["data_source"], "live")
            self.assertEqual(calls, [api.RAW_QUERY, api.V2_QUERY])
            self.assertTrue(api.raw_snapshot(TASK).exists() and api.v2_snapshot(TASK).exists())
            self.assertEqual(json.loads(api.v2_snapshot(TASK).read_text())["meta"], dict(meta))

            def broken(query):
                raise OSError("instance down")

            saved = api.handle({"task_id": TASK, "use_model": False}, broken)
            self.assertEqual(saved["data_source"], "snapshot")
            self.assertIn("instance down", saved["live_error"])
            self.assertEqual(len(saved["order_lists"]["ai"]), len(saved["optimized"]["steps"]))
            self.assertEqual(len(saved["order_lists"]["backend"]), len(saved["backend_plan"]["steps"]))

    def test_api_without_rows_is_an_error(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(api, "REPORTS_DIR", Path(folder)):
            self.assertEqual(api.handle({"task_id": TASK}, None)["status"], "error")
        self.assertEqual(api.handle({"task_id": "x"})["status"], "error")


@unittest.skipUnless(HAVE_SNAPSHOTS, "needs the saved raw and v2 action lists of Task 45794304")
class PhoneOrderChoiceTests(unittest.TestCase):
    """Both planners are shown and scored in the phone order the user picks: latest app or action plan on."""

    @classmethod
    def setUpClass(cls):
        cls.raw, cls.v2, cls.meta = api._load(TASK)
        cls.shelf = _shelf(TASK)

    def test_both_planners_are_scored_in_the_chosen_phone_order(self):
        latest = planner_compare.compare_plans(self.raw, self.v2, self.meta, plan_order=False, shelf_products=self.shelf)
        plan = planner_compare.compare_plans(self.raw, self.v2, self.meta, plan_order=True, shelf_products=self.shelf)
        self.assertEqual(latest["comparison"]["phone_order"], "latest")
        self.assertEqual(plan["comparison"]["phone_order"], "plan")
        self.assertEqual(len(latest["plans"]["backend"]["steps"]), len(planner_compare.phone_steps(self.v2, False)["steps"]))
        self.assertEqual(len(latest["plans"]["ai"]["steps"]), len(planner_compare.phone_steps(latest["ai_rows"], False)["steps"]))
        self.assertEqual(len(plan["plans"]["backend"]["steps"]), len(planner_compare.phone_steps(self.v2, True)["steps"]))
        self.assertNotEqual(
            [s["id"] for s in latest["plans"]["backend"]["steps"]],
            [s["id"] for s in plan["plans"]["backend"]["steps"]],
        )

    def test_every_set_aside_has_its_put_back_card_in_the_latest_app_order(self):
        # A set aside is always followed by a put back to the shelf. The latest app order must show both cards.
        from core.backend_shelf_actions import mobile_display_actions
        shown = mobile_display_actions(list(self.v2), include_handled=True, plan_order=False)["steps"]
        set_asides = [s["id"] for s in shown if s["type"] == "set_aside"]
        put_backs = [s["id"] for s in shown if s["type"] == "add_to_shelf"]
        self.assertTrue(set_asides)
        self.assertEqual(sorted(set_asides), sorted(put_backs))
        self.assertEqual(len(shown), len(mobile_display_actions(list(self.v2), include_handled=True, plan_order=True)["steps"]))

    def test_the_api_reports_the_phone_order_it_used(self):
        latest = api.handle({"task_id": TASK, "live": False, "use_model": False, "phone_order": "latest"})
        self.assertEqual(latest["status"], "success")
        self.assertEqual(latest["phone_order"], "latest")
        default = api.handle({"task_id": TASK, "live": False, "use_model": False})
        self.assertEqual(default["phone_order"], "plan")

    def test_the_page_offers_phone_order_and_planner_as_separate_choices(self):
        self.assertIn('id="phone-order-select"', PAGE)
        self.assertIn('<option value="latest">Phone order: latest app</option>', PAGE)
        self.assertIn('<option value="plan" selected>Phone order: action plan on</option>', PAGE)
        self.assertIn('id="planner-select"', PAGE)
        self.assertIn('<option value="backend" selected>Planner: server (v2, planned)</option>', PAGE)
        self.assertIn('<option value="ai">Planner: AI (rule, from v1)</option>', PAGE)
        self.assertIn('id="combo-label"', PAGE)
        self.assertIn("phone_order: phoneOrder()", PAGE)
        self.assertNotIn("choice()", PAGE)


class WiringTests(unittest.TestCase):
    def test_runner_server_routes_the_planner_comparison(self):
        source = (TESTS_ROOT.parent / "runner_server.py").read_text()
        self.assertIn('"/api/runner/shelf_reset/planner_compare"', source)
        self.assertIn("_planner_compare_api.handle(payload, planner_compare_fetcher(payload), planner_compare_shelf(payload))", source)

    def test_the_page_compares_the_two_planners_and_plays_either(self):
        for word in (
            "/api/runner/shelf_reset/planner_compare", 'showPlanOnPhone("ai")', 'showPlanOnPhone("backend")',
            "ai.backendPlan = out.backend_plan", "AI planner (from v1, by the rule) compared with the server planner (v2)", "function plannerFacts(c)",
            '<option value="ai">Planner: AI (rule, from v1)</option>', "c.recommendation", 'class="ai-rec ${rec.pick}"',
            "How the AI built the plan for Task #", "story.not_better",
        ):
            self.assertIn(word, PAGE)


if __name__ == "__main__":
    unittest.main()
