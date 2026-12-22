import copy
import glob
import os
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

TESTS_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS_ROOT))

from core import reset_optimizer as ro
from core.backend_shelf_actions import mobile_display_actions

REPO_ROOT = TESTS_ROOT.parent
GUARDED = ("DESTINATION_CLEARED_LATER", "LEFT_IN_CART", "SET_ASIDE_NOT_PUT_BACK", "REDUNDANT_SAME_SLOT_MOVE")


def fixture_ids():
    ids = set()
    for folder in (REPO_ROOT, TESTS_ROOT / "test-reports"):
        for path in glob.glob(os.path.join(str(folder), "raw_backend_actions_task_*.json")):
            ids.add(re.search(r"task_(\d+)\.json$", path).group(1))
    return sorted(ids, key=int)


def _row(action_id, current=None, expected=None, upc="000000000001", title=None):
    return {
        "id": action_id,
        "state": "STATE_IDLE",
        "reason": "planogram",
        "product_title": title or f"Product {action_id}",
        "upc": upc,
        "current_position": current,
        "expected_position": expected,
    }


def _pos(action, bay="1", shelf=1, position=1):
    return {"action": action, "shelf": shelf, "position": position, "section_info": {"name": bay, "original_name": bay}}


def _same_bay_pair(action_id, upc, here, there, bay="1"):
    """A set aside + add to bay row inside one bay, the shape the backend sends."""
    return _row(
        action_id,
        current=_pos("set_aside", bay, *here),
        expected=_pos("place_on_shelf_add_to_bay", bay, *there),
        upc=upc,
    )


def _signature(steps):
    return [
        (s["index"], s["id"], s["type"], (s["target_occupancy"] or {}).get("status"), s["facings"],
         [f["code"] for f in s["rule_flags"]])
        for s in steps
    ]


class BaselineMatchesPhoneOrderTests(unittest.TestCase):
    def test_baseline_is_exactly_mobile_display_actions_on_every_fixture(self):
        for task_id in fixture_ids():
            raw = ro.load_snapshot(task_id) or []
            with self.subTest(task=task_id):
                reference = mobile_display_actions(raw, None, include_handled=True)
                ours = ro.baseline_sequence(raw)
                self.assertEqual(_signature(reference["steps"]), _signature(ours["steps"]))


class RuleParityTests(unittest.TestCase):
    def test_every_fixture_keeps_ids_shelf_and_rules(self):
        checked = 0
        for task_id in fixture_ids():
            raw = ro.load_snapshot(task_id) or []
            with self.subTest(task=task_id):
                out = ro.optimize_sequence(raw)
                base = out["baseline"]["steps"]
                ai = out["steps"]
                self.assertFalse(out["fallback_triggered"], out["fallback_reasons"])
                self.assertEqual(sorted(ro._ids(base)), sorted(ro._ids(ai)))
                self.assertEqual(sorted(ro._keys(base)), sorted(ro._keys(ai)))
                self.assertEqual(ro._final_shelf(base), ro._final_shelf(ai))
                self.assertTrue(ro._phase_monotonic(ai))
                before, after = ro.rule_counts(base), ro.rule_counts(ai)
                for code in GUARDED:
                    self.assertLessEqual(after.get(code, 0), before.get(code, 0), code)
                new_codes = {code for code, count in after.items() if count and not before.get(code)}
                self.assertEqual(new_codes, set())
                checked += 1
        self.assertGreaterEqual(checked, 30)

    def test_validation_report_lists_every_check(self):
        out = ro.optimize_sequence(ro.load_snapshot("8648127"))
        checks = out["validation"]["checks"]
        for name in ("same_action_ids", "every_step_present", "phases_in_order", "same_final_shelf",
                     "no_new_rule_flags", "blocked_not_worse", "swaps_not_more", "one_product_in_hand"):
            self.assertIn(name, checks)
            self.assertTrue(checks[name], name)


class FallbackTests(unittest.TestCase):
    def setUp(self):
        self.raw = ro.load_snapshot("8648127")
        self.baseline = ro.baseline_sequence(self.raw)

    def test_missing_step_fails_validation(self):
        broken = copy.deepcopy(self.baseline)
        broken["steps"] = broken["steps"][1:]
        result = ro.validate_sequence(self.raw, self.baseline, broken)
        self.assertFalse(result["ok"])
        self.assertTrue(any("R6" in failure for failure in result["failures"]))

    def test_phases_out_of_order_fail_validation(self):
        broken = copy.deepcopy(self.baseline)
        broken["steps"] = list(reversed(broken["steps"]))
        result = ro.validate_sequence(self.raw, self.baseline, broken)
        self.assertFalse(result["ok"])
        self.assertIn("R1/R2: a step left its phase or bay", result["failures"])

    def test_new_blocked_step_fails_validation(self):
        broken = copy.deepcopy(self.baseline)
        step = next(s for s in broken["steps"] if not (s["target_occupancy"] or {}).get("blocking") and s["type"] == "restock")
        step["target_occupancy"] = {"status": "occupied_cleared_later", "blocking": True}
        result = ro.validate_sequence(self.raw, self.baseline, broken)
        self.assertFalse(result["ok"])
        self.assertFalse(result["checks"]["blocked_not_worse"])
        self.assertFalse(result["checks"]["no_new_rule_flags"])

    def test_optimizer_falls_back_to_the_latest_order_when_its_order_is_broken(self):
        real = ro._plan_order

        def broken(*args, **kwargs):
            ordered, hidden, notes, chosen = real(*args, **kwargs)
            return list(reversed(ordered)), hidden, notes, chosen

        with mock.patch.object(ro, "_plan_order", side_effect=broken):
            out = ro.optimize_sequence(self.raw)
        self.assertTrue(out["fallback_triggered"])
        self.assertTrue(out["fallback_reasons"])
        self.assertEqual(_signature(out["steps"]), _signature(self.baseline["steps"]))
        self.assertEqual(out["collapsed_rows"], [])

    def test_optimizer_error_falls_back(self):
        with mock.patch.object(ro, "_plan_order", side_effect=RuntimeError("boom")):
            out = ro.optimize_sequence(self.raw)
        self.assertTrue(out["fallback_triggered"])
        self.assertIn("optimizer error", out["fallback_reasons"][0])
        self.assertEqual(len(out["steps"]), len(self.baseline["steps"]))


class CollapseTests(unittest.TestCase):
    def test_collapsed_cards_keep_both_backend_halves(self):
        for task_id in ("8648127", "42484849", "27277459"):
            with self.subTest(task=task_id):
                out = ro.optimize_sequence(ro.load_snapshot(task_id))
                collapsed = [s for s in out["steps"] if s.get("collapsed_from")]
                self.assertEqual(len(collapsed), len(out["collapsed_rows"]))
                self.assertTrue(collapsed)
                base_ids = {(s["seq_key"]): s["id"] for s in out["baseline"]["steps"]}
                for step in collapsed:
                    info = step["collapsed_from"]
                    self.assertEqual(len(info["keys"]), 2)
                    self.assertEqual(info["roles"], ["set_aside", "add_to_shelf"])
                    self.assertEqual(info["action_ids"], [base_ids[k] for k in info["keys"]])
                    self.assertIn(step["id"], info["action_ids"])
                    self.assertEqual(step["type"], "fix_in_bay")
                    self.assertEqual(step["fromLocation"]["bay"], step["toLocation"]["bay"])
                    self.assertNotEqual(step["fromLocation"], step["toLocation"])

    def test_simple_same_bay_move_becomes_one_fix_in_bay(self):
        raw = [_same_bay_pair(1, "000000000011", (1, 1), (2, 3))]
        out = ro.optimize_sequence(raw)
        self.assertFalse(out["fallback_triggered"])
        self.assertEqual([s["type"] for s in out["steps"]], ["fix_in_bay"])
        self.assertEqual(out["steps"][0]["collapsed_from"]["keys"], ["0:0", "0:1"])
        self.assertEqual([s["type"] for s in out["baseline"]["steps"]], ["set_aside", "add_to_shelf"])

    def test_cross_bay_pair_is_not_collapsed(self):
        raw = [_row(1, current=_pos("set_aside", "1", 1, 1), expected=_pos("place_on_shelf_add_to_bay", "2", 1, 1))]
        out = ro.optimize_sequence(raw)
        self.assertEqual([s["type"] for s in out["steps"]], ["set_aside", "add_to_shelf"])
        self.assertEqual(out["collapsed_rows"], [])

    def test_ring_of_moves_holds_exactly_one_product_in_hand(self):
        # A → B's place, B → A's place: collapsing both would deadlock, so one is held in the hand.
        raw = [
            _same_bay_pair(1, "000000000011", (1, 1), (1, 2)),
            _same_bay_pair(2, "000000000022", (1, 2), (1, 1)),
        ]
        out = ro.optimize_sequence(raw)
        self.assertFalse(out["fallback_triggered"], out["fallback_reasons"])
        self.assertEqual(len(out["held_rows"]), 1)
        self.assertEqual(len(out["collapsed_rows"]), 1)
        kinds = [(s["type"], bool(s.get("hold_in_hand"))) for s in out["steps"]]
        self.assertEqual(kinds, [("set_aside", True), ("fix_in_bay", False), ("add_to_shelf", True)])
        self.assertEqual(out["steps"][0]["hold"]["role"], "pick")
        self.assertEqual(out["steps"][2]["hold"]["role"], "place")
        self.assertTrue(all(not (s["target_occupancy"] or {}).get("blocking") for s in out["steps"]))
        self.assertEqual(out["validation"]["checks"]["hand_peak"], 1)

    def test_collapse_can_be_turned_off(self):
        raw = ro.load_snapshot("8648127")
        out = ro.optimize_sequence(raw, collapse_same_bay=False)
        self.assertFalse(out["fallback_triggered"])
        self.assertEqual(out["collapsed_rows"], [])
        self.assertEqual(len(out["steps"]), len(out["baseline"]["steps"]))


class SnapshotTests(unittest.TestCase):
    def test_missing_snapshot_is_none(self):
        self.assertIsNone(ro.load_snapshot("99999991"))
        self.assertIsNone(ro.snapshot_path("not-a-task"))


if __name__ == "__main__":
    unittest.main()
