"""Marked OK means the action to perform is OK, and the product sits in its planogram slot."""

import sys
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR.parents[1]))
from core.scan_issue_investigator import compare_realogram_positions  # noqa: E402

# Planogram: slot 8:1 holds A, 8:2 holds B, and so on.
SLOTS = {
    ("1", "8:1"): {"upc": "A", "name": "Alpha"},
    ("1", "8:2"): {"upc": "B", "name": "Bravo"},
    ("1", "8:3"): {"upc": "X", "name": "Xray"},
    ("1", "8:4"): {"upc": "C", "name": "Charlie"},
    ("1", "8:5"): {"upc": "Y", "name": "Yankee"},
    ("1", "8:6"): {"upc": "D", "name": "Delta"},
}


def _item(upc, pos, action_type="ACTION_CORRECT", kind="ok"):
    return {"upc": upc, "label": upc, "pos": pos, "type": kind, "action_type": action_type}


def _action(upc, frm, to, name="ACTION_MOVE"):
    return {"upc": upc, "action": name, "reason": "Fixed Item", "from": frm, "to": to, "state": "STATE_ACCEPTED"}


def _scan(items, actions=None, stage="pre_photo", scan_id=1):
    return {"id": scan_id, "section": "1", "stage": stage, "items": items, "actions": actions or []}


class MarkedOkRuleTests(unittest.TestCase):
    def test_only_an_ok_action_counts_as_marked_ok(self):
        scan = _scan(
            [
                _item("B", "8:1"),  # OK action, planogram expects A here: marked OK in the wrong slot
                _item("C", "8:3", "ACTION_MOVE"),  # green, but the action to perform is a move
                _item("D", "8:5", None),  # no action recorded at all: still OK
            ],
            [_action("C", "8:3", "8:5")],
        )
        report = compare_realogram_positions([scan], SLOTS)

        self.assertEqual(report["ok_wrong_position"], 2)
        self.assertEqual({row["upc"] for row in report["ok_wrong_position_items"]}, {"B", "D"})
        self.assertEqual(report["scan_ok_with_action"], 1)
        moved = report["scan_ok_with_action_items"][0]
        self.assertEqual((moved["upc"], moved["slot"], moved["action"], moved["action_to"]), ("C", "8:3", "ACTION_MOVE", "8:5"))

    def test_any_other_action_type_means_not_marked_ok(self):
        for action_type in ("ACTION_ADD", "ACTION_REMOVE", "ACTION_IDENTIFY", "ACTION_MOVE"):
            with self.subTest(action_type=action_type):
                report = compare_realogram_positions([_scan([_item("B", "8:1", action_type)])], SLOTS)

                self.assertEqual(report["ok_wrong_position"], 0)
                self.assertEqual(report["scan_ok_with_action"], 1)

    def test_a_report_action_from_the_slot_means_not_marked_ok(self):
        scan = _scan([_item("B", "8:1")], [_action("B", "8:1", "8:2")])
        report = compare_realogram_positions([scan], SLOTS)

        self.assertEqual(report["ok_wrong_position"], 0)
        self.assertEqual(report["scan_ok_with_action_items"][0]["action_to"], "8:2")

    def test_a_product_in_its_planogram_slot_is_never_listed(self):
        report = compare_realogram_positions([_scan([_item("A", "8:1", "ACTION_MOVE")])], SLOTS)

        self.assertEqual(report["same_position"], 1)
        self.assertEqual(report["ok_wrong_position"], 0)
        self.assertEqual(report["scan_ok_with_action"], 0)

    def test_a_marked_ok_product_not_on_the_planogram_is_listed(self):
        report = compare_realogram_positions([_scan([_item("Z", "8:1")])], SLOTS)

        self.assertEqual(report["ok_wrong_position"], 1)
        self.assertEqual(report["not_on_planogram"], 0)
        self.assertEqual(report["ok_wrong_position_items"][0]["expected_upc"], "A")

    def test_a_product_that_is_not_green_is_not_marked_ok(self):
        hole = _item("B", "8:1", "ACTION_REMOVE", kind="invader")
        report = compare_realogram_positions([_scan([hole])], SLOTS)

        self.assertEqual(report["ok_wrong_position"], 0)
        self.assertEqual(report["scan_ok_with_action"], 0)
        self.assertEqual(report["different_position"], 1)

    def test_pre_photo_and_post_photo_are_counted_separately_with_the_same_rule(self):
        pre = _scan([_item("B", "8:1"), _item("C", "8:3", "ACTION_MOVE")], stage="pre_photo", scan_id=1)
        post = _scan([_item("D", "8:5"), _item("B", "8:1", "ACTION_MOVE")], stage="post_photo", scan_id=2)
        report = compare_realogram_positions([pre, post], SLOTS)

        by_stage = report["by_stage"]
        self.assertEqual(by_stage["pre_photo"]["ok_wrong_position"], 1)
        self.assertEqual(by_stage["pre_photo"]["scan_ok_with_action"], 1)
        self.assertEqual(by_stage["post_photo"]["ok_wrong_position"], 1)
        self.assertEqual(by_stage["post_photo"]["ok_wrong_position_items"][0]["upc"], "D")
        self.assertEqual(by_stage["post_photo"]["scan_ok_with_action"], 1)


class MarkedOkUiContractTests(unittest.TestCase):
    def test_the_placement_card_reads_both_lists(self):
        ir_flow = (Path(__file__).resolve().parents[2] / "assets" / "js" / "ir-flow.js").read_text(encoding="utf-8")

        self.assertIn("ok_wrong_position_items", ir_flow)
        self.assertIn("scan_ok_with_action_items", ir_flow)
        self.assertNotIn("ok_wrong_position_same_slot_action", ir_flow)


if __name__ == "__main__":
    unittest.main()
