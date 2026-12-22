import os
import sys
import unittest
from pathlib import Path
from unittest import mock

TESTS_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS_ROOT))

from core import reset_ai_explain, reset_compare as rc, reset_effort_model as effort, reset_optimizer as ro
from core import reset_sequence_api as api
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_reset_optimizer import _same_bay_pair, fixture_ids

SUMMED = ("cards", "touches", "taps", "blocked_steps", "bay_switches", "shelf_changes", "lateral",
          "cart_trips", "redundant_same_bay_set_asides")
SECONDS = ("est_seconds", "work_seconds", "travel_seconds", "blocked_seconds")


class MetricConsistencyTests(unittest.TestCase):
    def test_totals_equal_sum_of_steps_and_sum_of_bays_on_every_fixture(self):
        for task_id in fixture_ids():
            raw = ro.load_snapshot(task_id) or []
            with self.subTest(task=task_id):
                _, cmp = rc.compare_raw(raw)
                for side in ("backend", "ai"):
                    rows = cmp["per_step"][side]
                    totals = cmp["totals"][side]
                    bays = [bay[side] for bay in cmp["bays"]]
                    for field in SUMMED:
                        self.assertEqual(totals[field], sum(r[field] for r in rows), field)
                        self.assertEqual(totals[field], sum(b[field] for b in bays), field)
                    for field in SECONDS:
                        self.assertAlmostEqual(totals[field], sum(r[field] for r in rows), places=1)
                        self.assertAlmostEqual(totals[field], sum(b[field] for b in bays), places=1)
                    self.assertEqual(totals["cards"], len(rows))
                    self.assertEqual(totals["cart_peak"], max([r["cart_after"] for r in rows] or [0]))
                    self.assertEqual(totals["cart_peak"], max([b["cart_peak"] for b in bays] or [0]))
                    for r in rows:
                        self.assertAlmostEqual(r["est_seconds"], r["work_seconds"] + r["travel_seconds"] + r["blocked_seconds"], places=1)
                self.assertEqual(cmp["totals"]["ai"]["hand_peak"] <= 1, True)

    def test_headline_verdicts_match_totals(self):
        _, cmp = rc.compare_raw(ro.load_snapshot("42484849"))
        for v in cmp["headline"]:
            self.assertEqual(v["backend"], cmp["totals"]["backend"][v["metric"]])
            self.assertEqual(v["ai"], cmp["totals"]["ai"][v["metric"]])
            self.assertAlmostEqual(v["delta"], v["ai"] - v["backend"], places=1)
            expected = "ai" if v["ai"] < v["backend"] else ("backend" if v["ai"] > v["backend"] else "tie")
            self.assertEqual(v["winner"], expected)
        self.assertEqual(
            set(cmp["bays_ai_better"]) | set(cmp["bays_backend_better"]) | set(cmp["bays_tie"]),
            {b["bay"] for b in cmp["bays"]},
        )

    def test_identical_orders_tie_everywhere(self):
        base = ro.baseline_sequence(ro.load_snapshot("8648127"))
        cmp = rc.compare_sequences(base, base)
        self.assertEqual(cmp["winner"], "tie")
        self.assertTrue(all(v["winner"] == "tie" for v in cmp["overall"].values()))
        self.assertEqual(cmp["changes"], [])

    def test_backend_wins_when_ai_is_worse(self):
        base = ro.baseline_sequence(ro.load_snapshot("8648127"))
        opt = ro.optimize_sequence(ro.load_snapshot("8648127"))
        cmp = rc.compare_sequences(opt, base)  # sides swapped on purpose
        self.assertEqual(cmp["winner"], "backend")
        self.assertIn("backend order is less effort", cmp["explanation"].lower())


class BasisTests(unittest.TestCase):
    def test_a_win_with_fewer_touches_is_labelled_as_counted(self):
        _, cmp = rc.compare_raw(ro.load_snapshot("8648127"))
        basis = cmp["basis"]
        self.assertEqual(basis["strength"], "counted")
        self.assertEqual(basis["touches_saved"], cmp["overall"]["touches"]["backend"] - cmp["overall"]["touches"]["ai"])
        self.assertIn("fewer physical touches", basis["verdict"])
        self.assertIn("counted from the actions", basis["verdict"])
        self.assertTrue(cmp["explanation"].startswith(basis["verdict"]))

    def test_a_win_with_the_same_touches_and_steps_is_called_a_small_walking_gain(self):
        _, cmp = rc.compare_raw(ro.load_snapshot("8900772"))
        self.assertEqual(cmp["overall"]["touches"]["backend"], cmp["overall"]["touches"]["ai"])
        self.assertEqual(cmp["basis"]["strength"], "walking_only")
        self.assertIn("same number of touches and steps", cmp["basis"]["verdict"])
        self.assertIn("small improvement", cmp["basis"]["verdict"])
        # With walking made free the two orders tie, so the win must not be presented as holding in every case.
        self.assertFalse(cmp["basis"]["holds_in_every_scenario"])
        self.assertIn("walking time removed", cmp["basis"]["verdict"])

    def test_the_win_is_tested_against_changed_timings(self):
        _, cmp = rc.compare_raw(ro.load_snapshot("8648127"))
        names = [item["name"] for item in cmp["basis"]["sensitivity"]]
        self.assertIn("walking time doubled", names)
        self.assertIn("blocked-step time removed", names)
        self.assertEqual(cmp["basis"]["holds_in_every_scenario"], all(i["ai_shorter"] for i in cmp["basis"]["sensitivity"]))

    def test_the_shared_constants_are_not_changed_by_the_check(self):
        from core import reset_effort_model as effort_model
        before = dict(effort_model.SECONDS)
        rc.compare_raw(ro.load_snapshot("8648127"))
        self.assertEqual(before, effort_model.SECONDS)

    def test_a_backend_win_is_reported_as_backend(self):
        base = ro.baseline_sequence(ro.load_snapshot("8648127"))
        opt = ro.optimize_sequence(ro.load_snapshot("8648127"))
        cmp = rc.compare_sequences(opt, base)
        self.assertEqual(cmp["winner"], "backend")
        self.assertEqual(cmp["basis"]["strength"], "backend")
        self.assertEqual(cmp["basis"]["verdict"], "")
        self.assertIn("backend order is less effort", cmp["explanation"].lower())


class WhyTests(unittest.TestCase):
    def test_every_bay_says_why_and_the_method_is_listed(self):
        for task_id in ("8648127", "43756532"):
            _, cmp = rc.compare_raw(ro.load_snapshot(task_id))
            self.assertTrue(cmp["method"] and cmp["limits"])
            for bay in cmp["bays"]:
                self.assertTrue(bay["why"], (task_id, bay["bay"]))

    def test_a_bay_where_the_backend_is_better_explains_the_walking(self):
        _, cmp = rc.compare_raw(ro.load_snapshot("43756532"))
        worse = [bay for bay in cmp["bays"] if bay["winner"] == "backend"]
        self.assertTrue(worse)
        for bay in worse:
            self.assertIn("slower here", bay["why"])
            self.assertIn("only the walking differs", bay["why"])
            self.assertIn("still", bay["why"])  # the whole task is still faster with the AI order

    def test_a_bay_where_the_ai_wins_names_what_it_saved(self):
        _, cmp = rc.compare_raw(ro.load_snapshot("8648127"))
        better = [bay for bay in cmp["bays"] if bay["winner"] == "ai"]
        self.assertTrue(better)
        self.assertIn("The AI order saves", better[0]["why"])


class ActionListNoteTests(unittest.TestCase):
    TASKS = ("8648127", "43756532", "27277459", "42126922")

    def test_every_ai_step_has_a_note_and_every_backend_step_a_mark(self):
        for task_id in self.TASKS:
            opt, cmp = rc.compare_raw(ro.load_snapshot(task_id))
            notes = cmp["step_notes"]
            self.assertEqual(len(notes["ai"]), len(opt["steps"]), task_id)
            self.assertEqual(len(notes["backend"]), len(opt["baseline"]["steps"]), task_id)
            for note in notes["ai"]:
                self.assertTrue(note["why"], (task_id, note["ai_index"]))
                self.assertTrue(note["walk"])
            counts = notes["counts"]
            self.assertEqual(counts["same"] + counts["moved"] + counts["merged"] + counts["held"], counts["total"])
            self.assertEqual(counts["differing"], counts["total"] - counts["same"])

    def test_a_merged_step_says_which_backend_steps_it_replaces(self):
        _, cmp = rc.compare_raw(ro.load_snapshot("8648127"))
        merged = [n for n in cmp["step_notes"]["ai"] if n["change"] == "merged"]
        self.assertTrue(merged)
        for note in merged:
            self.assertEqual(len(note["was"]), 2)
            self.assertIn("One move instead of two", note["why"])

    def test_steps_that_stay_in_the_backend_order_are_not_marked_as_different(self):
        raw = [_same_bay_pair(1, "000000000011", (1, 1), (2, 3))]
        _, cmp = rc.compare_raw(raw)
        notes = cmp["step_notes"]
        self.assertEqual(notes["counts"]["merged"], 1)
        self.assertEqual(notes["backend"][0]["change"], "merged")

    def test_moved_steps_are_the_ones_that_left_their_place_in_the_backend_order(self):
        opt, cmp = rc.compare_raw(ro.load_snapshot("43756532"))
        notes = cmp["step_notes"]
        moved = [n for n in notes["ai"] if n["change"] == "moved"]
        self.assertTrue(moved)
        order = {n["ai_index"]: n["was"][0] for n in notes["ai"] if n["was"]}
        stay = [order[k] for k in sorted(order) if next(n for n in notes["ai"] if n["ai_index"] == k)["change"] == "same"]
        self.assertEqual(stay, sorted(stay))  # the steps left alone keep the backend's relative order

    def test_accuracy_says_the_shelf_ends_the_same_and_what_that_does_not_prove(self):
        for task_id in self.TASKS:
            _, cmp = rc.compare_raw(ro.load_snapshot(task_id))
            acc = cmp["accuracy"]
            self.assertTrue(acc["ok"], task_id)
            self.assertTrue(acc["same_final_shelf"] and acc["action_ids_kept"] and acc["one_product_in_hand"])
            self.assertGreater(acc["placements"], 0)
            self.assertIn("does not prove the backend plan matches the real planogram", acc["text"])

    def test_the_refinement_keeps_every_rule_and_never_adds_blocked_steps(self):
        for task_id in fixture_ids():
            raw = ro.load_snapshot(task_id)
            if not raw:
                continue
            opt, cmp = rc.compare_raw(raw)
            self.assertFalse(opt["fallback_triggered"], task_id)
            self.assertLessEqual(opt["validation"]["checks"]["hand_peak"], 1, task_id)
            blocked = opt["validation"]["checks"]["blocked"]
            self.assertLessEqual(blocked["ai"]["steps"], blocked["latest"]["steps"], task_id)
            for step in opt["steps"]:
                self.assertIn("ai_strategy", step)
                self.assertIsInstance(step["ai_waits_for"], list)

    def test_a_step_that_waits_for_another_comes_after_it(self):
        opt, _ = rc.compare_raw(ro.load_snapshot("42126922"))
        place = {}
        for step in opt["steps"]:
            for key in (step.get("collapsed_from") or {}).get("keys") or [step["seq_key"]]:
                place[key] = step["index"]
        for step in opt["steps"]:
            for key in step["ai_waits_for"]:
                if key in place and place[key] != step["index"]:
                    self.assertLess(place[key], step["index"], (step["seq_key"], key))


class StepDiffTests(unittest.TestCase):
    def test_single_collapse_saves_two_touches_and_a_cart_search(self):
        raw = [_same_bay_pair(1, "000000000011", (1, 1), (2, 3))]
        _, cmp = rc.compare_raw(raw)
        self.assertEqual(len(cmp["changes"]), 1)
        change = cmp["changes"][0]
        self.assertEqual(change["reason_code"], "COLLAPSED_SAME_BAY_CART_TRIP")
        self.assertEqual(change["action_ids"], [1, 1])
        self.assertEqual(change["baseline_indexes"], [1, 2])
        self.assertEqual(change["ai_index"], 1)
        self.assertEqual(change["touches_saved"], 2)
        self.assertEqual(change["taps_saved"], 1)
        expected = effort.SECONDS["card"] + 2 * effort.SECONDS["touch"] + effort.SECONDS["cart_search"]
        self.assertAlmostEqual(change["seconds_saved"], expected)
        self.assertIn("R5", change["rules"])
        self.assertEqual(cmp["totals"]["backend"]["touches"] - cmp["totals"]["ai"]["touches"], 2)

    def test_collapse_savings_add_up_to_the_touch_delta(self):
        for task_id in ("8648127", "42484849", "8931351"):
            with self.subTest(task=task_id):
                opt, cmp = rc.compare_raw(ro.load_snapshot(task_id))
                collapses = [c for c in cmp["changes"] if c["reason_code"] in ("COLLAPSED_SAME_BAY_CART_TRIP", "HOLD_PIVOT_BREAKS_CYCLE")]
                saved = sum(c["touches_saved"] for c in collapses)
                self.assertEqual(saved, cmp["totals"]["backend"]["touches"] - cmp["totals"]["ai"]["touches"])

    def test_hold_pivot_is_reported(self):
        raw = [
            _same_bay_pair(1, "000000000011", (1, 1), (1, 2)),
            _same_bay_pair(2, "000000000022", (1, 2), (1, 1)),
        ]
        _, cmp = rc.compare_raw(raw)
        codes = sorted(c["reason_code"] for c in cmp["changes"])
        self.assertEqual(codes, ["COLLAPSED_SAME_BAY_CART_TRIP", "HOLD_PIVOT_BREAKS_CYCLE"])
        # The planner already holds the same pivot in the backend order, so only the other cart trip is saved.
        hold = next(c for c in cmp["changes"] if c["reason_code"] == "HOLD_PIVOT_BREAKS_CYCLE")
        self.assertEqual(hold["touches_saved"], 0)
        self.assertEqual(hold["effect"], "neutral")
        self.assertIn("backend order holds it too", hold["text"])
        self.assertEqual(cmp["totals"]["backend"]["touches"] - cmp["totals"]["ai"]["touches"], 2)
        self.assertEqual(cmp["totals"]["ai"]["hand_peak"], 1)
        self.assertEqual(cmp["totals"]["ai"]["cart_trips"], 0)

    def test_every_change_names_a_known_reason_and_rule(self):
        _, cmp = rc.compare_raw(ro.load_snapshot("27277459"))
        self.assertTrue(cmp["changes"])
        for change in cmp["changes"]:
            self.assertIn(change["reason_code"], rc.REASONS)
            self.assertTrue(change["rules"])
            self.assertTrue(change["text"])
            self.assertTrue(change["baseline_indexes"])


class ExplainTests(unittest.TestCase):
    def setUp(self):
        reset_ai_explain._CACHE.clear()
        _, self.cmp = rc.compare_raw(ro.load_snapshot("8648127"))

    def test_deterministic_without_model(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DASHBOARD_AGENT_LLM_URL", None)
            out = reset_ai_explain.explain(self.cmp, "8648127")
        self.assertEqual(out["source"], "deterministic")
        self.assertEqual(out["overall"], self.cmp["explanation"])
        self.assertEqual(set(out["bays"]), {str(b["bay"]) for b in self.cmp["bays"]})

    def test_model_wording_is_used_and_cached(self):
        calls = []

        def ask(facts):
            calls.append(facts)
            return {"overall": "Fewer cart trips.", "bays": {"Bay 1": "Less walking."}}

        first = reset_ai_explain.explain(self.cmp, "8648127", ask=ask)
        second = reset_ai_explain.explain(self.cmp, "8648127", ask=ask)
        self.assertEqual(first["source"], "model")
        self.assertEqual(first["overall"], "Fewer cart trips.")
        self.assertEqual(first["bays"]["1"], "Less walking.")
        self.assertTrue(second.get("cached"))
        self.assertEqual(len(calls), 1)
        self.assertNotIn("steps", calls[0])

    def test_model_failure_keeps_deterministic_text(self):
        def ask(_facts):
            raise TimeoutError("slow")

        out = reset_ai_explain.explain(self.cmp, "8648127", ask=ask)
        self.assertEqual(out["source"], "deterministic")
        self.assertIn("TimeoutError", out["model_note"])


class ModelGatewayTests(unittest.TestCase):
    def _call(self, endpoint, reply):
        import io
        import json as _json
        seen = {}

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(request, timeout=0):
            seen["url"] = request.full_url
            seen["headers"] = {k.lower(): v for k, v in request.header_items()}
            seen["body"] = _json.loads(request.data.decode("utf-8"))
            return Response(_json.dumps(reply).encode("utf-8"))

        with mock.patch.object(reset_ai_explain.urllib.request, "urlopen", fake_urlopen):
            out = reset_ai_explain.post_model(endpoint, "claude-sonnet-4-5", "secret", "system words", "prompt words")
        return out, seen

    def test_claude_is_called_in_its_own_message_format(self):
        reply = {"content": [{"type": "text", "text": "```json\n{\"overall\": \"Less walking.\", \"bays\": {}}\n```"}]}
        out, seen = self._call("https://api.anthropic.com/v1/messages", reply)
        self.assertEqual(out["overall"], "Less walking.")
        self.assertEqual(seen["headers"]["x-api-key"], "secret")
        self.assertIn("anthropic-version", seen["headers"])
        self.assertNotIn("authorization", seen["headers"])
        self.assertEqual(seen["body"]["system"], "system words")
        self.assertEqual(seen["body"]["messages"][0]["content"], "prompt words")
        self.assertNotIn("response_format", seen["body"])

    def test_an_openai_style_gateway_keeps_the_bearer_format(self):
        reply = {"choices": [{"message": {"content": "{\"overall\": \"ok\", \"bays\": {}}"}}]}
        out, seen = self._call("https://gateway.example/v1/chat/completions", reply)
        self.assertEqual(out["overall"], "ok")
        self.assertEqual(seen["headers"]["authorization"], "Bearer secret")
        self.assertEqual(seen["body"]["messages"][0]["role"], "system")

    def test_the_page_is_told_which_engine_made_the_order_and_the_words(self):
        from core import reset_sequence_api as sequence_api
        plain = sequence_api.engine_info({"source": "deterministic"})
        self.assertFalse(plain["language_model_used_for_order"])
        self.assertIn("no language model", plain["wording_by"])
        worded = sequence_api.engine_info({"source": "model", "model": "claude-sonnet-4-5"})
        self.assertEqual(worded["wording_model"], "claude-sonnet-4-5")
        self.assertFalse(worded["language_model_used_for_order"])


class ApiTests(unittest.TestCase):
    def setUp(self):
        os.environ.pop("DASHBOARD_AGENT_LLM_URL", None)
        api._LAST_LOAD.clear()  # rows remembered by other tests must not stand in for the saved snapshot

    def test_both_action_lists_come_with_the_comparison(self):
        out = api.handle({"task_id": "8648127", "include_per_step": True}, compare=True)
        lists = out["order_lists"]
        self.assertEqual(len(lists["backend"]), out["comparison"]["totals"]["backend"]["cards"])
        self.assertEqual(len(lists["ai"]), out["comparison"]["totals"]["ai"]["cards"])
        self.assertIn("rule-based", out["comparison"]["engine"]["order_by"].lower())
        row = lists["ai"][0]
        for key in ("index", "flow_label", "step_role", "item", "move", "target_occupancy"):
            self.assertIn(key, row)

    def test_compare_from_snapshot(self):
        out = api.handle({"task_id": "8648127"}, compare=True)
        self.assertEqual(out["status"], "success")
        self.assertEqual(out["data_source"], "snapshot")
        self.assertNotIn("baseline", out["optimized"])
        self.assertNotIn("per_step", out["comparison"])
        self.assertEqual(out["comparison"]["why"]["source"], "deterministic")
        self.assertFalse(out["parity"]["fallback_triggered"])
        self.assertIn("est. time 19.5 min → 16.2 min", out["comparison"]["why"]["overall"])
        self.assertNotIn("(s, estimate)", out["comparison"]["why"]["overall"])
        self.assertTrue(out["rule_parity_verified"])
        self.assertFalse(out["fallback_triggered"])

    def test_raw_actions_in_request_win(self):
        raw = [_same_bay_pair(1, "000000000011", (1, 1), (2, 3))]
        out = api.handle({"task_id": "8648127", "raw_actions": raw}, compare=False)
        self.assertEqual(out["data_source"], "request")
        self.assertEqual(len(out["optimized"]["steps"]), 1)
        self.assertNotIn("comparison", out)

    def test_last_load_is_reused(self):
        raw = [_same_bay_pair(1, "000000000011", (1, 1), (2, 3))]
        api.remember_load("990001", raw, None)
        out = api.handle({"task_id": "990001", "include_per_step": True}, compare=True)
        self.assertEqual(out["data_source"], "last_load")
        self.assertIn("per_step", out["comparison"])

    def test_missing_rows_and_plan_order_and_switch(self):
        self.assertEqual(api.handle({"task_id": "99999991"}, compare=True)["status"], "error")
        self.assertEqual(api.handle({"task_id": "8648127", "phone_order": "plan"}, compare=True)["status"], "error")
        with mock.patch.dict(os.environ, {"SHELF_RESET_AI_SEQUENCE": "off"}):
            self.assertEqual(api.handle({"task_id": "8648127"}, compare=True)["status"], "disabled")

    def test_runner_server_routes_the_endpoints(self):
        source = (TESTS_ROOT.parent / "runner_server.py").read_text()
        self.assertIn('"/api/runner/shelf_reset/compare_sequences"', source)
        self.assertIn('"/api/runner/shelf_reset/optimize_sequence"', source)
        self.assertIn("_reset_sequence_api.remember_load(task_id, raw_items, shelf_products)", source)


if __name__ == "__main__":
    unittest.main()
