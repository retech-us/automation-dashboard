"""Corrected order for the backend shelf reset list (KRCS emulator phase 1).

The phone keeps the backend's order. These tests pin the emulator-side answer: which steps can
run in what order, which steps wait for which, and which steps no order can run.
"""

import json
import unittest
from pathlib import Path

from core.backend_shelf_actions import validate_backend_shelf_actions
from core.corrected_order import corrected_order


def _pos(bay, shelf, position, action=None):
    raw = {"section_info": {"id": bay, "name": str(bay)}, "shelf": shelf, "position": str(position)}
    if action:
        raw["action"] = action
    return raw


def _move(row_id, product, upc, src, dst):
    return {
        "id": row_id, "action": "ACTION_MOVE", "product_title": product, "upc": upc,
        "current_position": _pos(*src),
        "expected_position": _pos(*dst, action="fix_position_fix_in_bay"),
    }


def _remove(row_id, product, upc, src):
    return {
        "id": row_id, "action": "ACTION_REMOVE", "product_title": product, "upc": upc,
        "current_position": _pos(*src, action="remove"),
        "expected_position": None,
    }


def _steps(result):
    return [item["step"] for item in result["blockers"]], result["order"]


class CorrectedOrderTests(unittest.TestCase):
    def test_places_that_are_already_empty_keep_the_phone_order(self):
        rows = [
            _move(1, "Cereal", "111", (1, 1, 1), (1, 1, 5)),
            _move(2, "Soup", "222", (1, 2, 1), (1, 2, 5)),
        ]
        result = corrected_order(rows, plan_order=True)
        self.assertEqual(result["order"], [1, 2])
        self.assertEqual(result["blockers"], [])
        self.assertEqual(result["do_first"], {})
        self.assertEqual(result["out_of_place"], 0)

    def test_the_app_shows_a_remove_before_a_move_so_nothing_waits(self):
        # The app plays removes first, so the move into the emptied place is already after its remove.
        rows = [
            _move(1, "Cereal", "111", (1, 1, 1), (1, 1, 2)),
            _remove(2, "Yogurt", "333", (1, 1, 2)),
        ]
        result = corrected_order(rows, plan_order=True)
        self.assertEqual(result["order"], [1, 2])
        self.assertEqual(result["do_first"], {})
        self.assertEqual(result["out_of_place"], 0)

    def test_a_move_waits_for_the_move_that_empties_its_destination(self):
        # Phone steps: 1 remove Z, 2 move X into Y's place, 3 move Y out of it.
        rows = [
            _move(1, "Cereal", "111", (1, 1, 1), (1, 1, 2)),
            _move(2, "Yogurt", "333", (1, 1, 2), (1, 1, 3)),
            _remove(3, "Soup", "222", (1, 1, 3)),
        ]
        result = corrected_order(rows, plan_order=True)
        self.assertEqual(result["order"], [1, 3, 2])
        self.assertEqual(result["out_of_place"], 2)
        self.assertEqual([s["step"] for s in result["do_first"]["2"]], [3])
        self.assertNotIn("3", result["do_first"])

    def test_a_chain_lists_every_step_it_waits_for_in_run_order(self):
        # Phone steps: 1 remove V, 2 X into Y's place, 3 Y into W's place, 4 W out of V's old place.
        rows = [
            _move(1, "Cereal", "111", (1, 1, 1), (1, 1, 2)),
            _move(2, "Yogurt", "333", (1, 1, 2), (1, 1, 3)),
            _move(3, "Soup", "222", (1, 1, 3), (1, 1, 4)),
            _remove(4, "Oats", "444", (1, 1, 4)),
        ]
        result = corrected_order(rows, plan_order=True)
        self.assertEqual(result["order"], [1, 4, 3, 2])
        self.assertEqual([s["step"] for s in result["do_first"]["2"]], [4, 3])
        self.assertEqual([s["step"] for s in result["do_first"]["3"]], [4])
        self.assertNotIn("4", result["do_first"])

    def test_a_destination_nothing_clears_is_a_blocker_that_no_order_fixes(self):
        rows = [_move(1, "Cereal", "111", (1, 1, 1), (1, 1, 2))]
        shelf_products = {("1", "1", "2"): {"product": "Yogurt", "upc": "333", "scan_type": "ok"}}
        result = corrected_order(rows, shelf_products=shelf_products, plan_order=True)
        self.assertEqual(result["order"], [])
        self.assertEqual(len(result["blockers"]), 1)
        blocker = result["blockers"][0]
        self.assertEqual(blocker["step"], 1)
        self.assertEqual(blocker["reason"], "never_cleared")
        self.assertEqual(blocker["holder_product"], "Yogurt")

    def test_two_products_that_trade_places_are_a_swap_not_a_block(self):
        rows = [
            _move(1, "Cereal", "111", (1, 1, 1), (1, 1, 2)),
            _move(2, "Yogurt", "333", (1, 1, 2), (1, 1, 1)),
        ]
        result = corrected_order(rows, plan_order=True)
        self.assertEqual(sorted(result["order"]), [1, 2])
        self.assertEqual(result["blockers"], [])

    def test_every_step_is_either_run_or_a_blocker(self):
        rows = [
            _move(1, "Cereal", "111", (1, 1, 1), (1, 1, 2)),
            _move(2, "Soup", "222", (1, 2, 1), (1, 2, 5)),
            _remove(3, "Yogurt", "333", (1, 1, 2)),
        ]
        result = corrected_order(rows, plan_order=True)
        self.assertEqual(len(result["order"]) + len(result["blockers"]), 3)


class CorrectedOrderFixtureTests(unittest.TestCase):
    """The offline task 8648127 (Harris Teeter) with the phone's own order."""

    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[1]
        cls.rows = json.loads((root / "test-reports" / "raw_backend_actions_task_8648127.json").read_text())

    def test_the_fixture_run_covers_every_phone_step(self):
        result = corrected_order(self.rows)
        from core.backend_shelf_actions import _phone_units
        units = _phone_units(self.rows, include_handled=True, plan_order=False)[0]
        self.assertEqual(len(result["order"]) + len(result["blockers"]), len(units))

    def test_every_place_the_backend_flags_is_also_a_blocker_here(self):
        result = corrected_order(self.rows)
        validation = validate_backend_shelf_actions(self.rows)
        flagged = {
            item["target"] for item in validation["findings"]
            if item["code"] in ("OCCUPIED_DESTINATION", "DESTINATION_CLEARED_LATER")
        }
        ours = {blocker["target"] for blocker in result["blockers"]}
        self.assertTrue(flagged <= ours, f"backend flags {flagged - ours} but the corrected run does not block them")

    def test_a_place_the_backend_calls_empty_can_still_wait_on_a_blocked_step(self):
        # Bay 1 Shelf 6 Position 10: the backend says it is emptied in time, but the step that
        # empties it waits on a place nothing clears (Bay 1 Shelf 7 Position 10). Only the corrected run sees this.
        result = corrected_order(self.rows)
        cascade = [b for b in result["blockers"] if b["target"] == "Bay 1, Shelf 6, Position 10"]
        self.assertEqual(len(cascade), 1)
        self.assertEqual(cascade[0]["reason"], "waits")
        self.assertTrue(cascade[0]["waits_on"])


if __name__ == "__main__":
    unittest.main()
