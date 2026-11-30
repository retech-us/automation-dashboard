"""Products marked OK in a different slot: split by whether their action stays in the same slot."""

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


def _item(upc, pos):
    return {"upc": upc, "label": upc, "pos": pos, "type": "ok", "action_type": None}


def _action(upc, frm, to):
    return {"upc": upc, "action": "ACTION_MOVE", "reason": "Add Item", "from": frm, "to": to, "state": "STATE_ACCEPTED"}


class ActionSplitTests(unittest.TestCase):
    def setUp(self):
        self.scan = {
            "id": 1,
            "section": "1",
            "stage": "pre_photo",
            "items": [
                _item("B", "8:1"),  # B belongs at 8:2; action starts and ends at 8:1 (same slot)
                _item("C", "8:3"),  # C belongs at 8:4; action moves it to 8:5 (another slot)
                _item("D", "8:5"),  # D belongs at 8:6; no action at all
            ],
            "actions": [
                _action("B", "8:1", "8:1"),
                _action("C", "8:3", "8:5"),
            ],
        }

    def test_counts_same_slot_and_other_slot_actions_separately(self):
        report = compare_realogram_positions([self.scan], SLOTS)

        self.assertEqual(report["ok_wrong_position"], 3)
        self.assertEqual(report["ok_wrong_position_no_action"], 1)
        self.assertEqual(report["ok_wrong_position_with_action"], 2)
        self.assertEqual(report["ok_wrong_position_same_slot_action"], 1)
        self.assertEqual(report["ok_wrong_position_other_slot_action"], 1)

    def test_a_product_with_no_report_action_is_not_a_same_slot_action(self):
        scan = dict(self.scan, actions=[])
        report = compare_realogram_positions([scan], SLOTS)

        self.assertEqual(report["ok_wrong_position_same_slot_action"], 0)
        self.assertEqual(report["ok_wrong_position_other_slot_action"], 0)

    def test_an_action_without_a_destination_counts_as_another_slot(self):
        scan = dict(self.scan, actions=[_action("B", "8:1", "")])
        report = compare_realogram_positions([scan], SLOTS)

        self.assertEqual(report["ok_wrong_position_same_slot_action"], 0)
        self.assertEqual(report["ok_wrong_position_other_slot_action"], 1)


class ActionSplitUiContractTests(unittest.TestCase):
    def test_the_placement_card_reads_the_split(self):
        ir_flow = (Path(__file__).resolve().parents[2] / "assets" / "js" / "ir-flow.js").read_text(encoding="utf-8")

        self.assertIn("ok_wrong_position_same_slot_action", ir_flow)
        self.assertIn("ok_wrong_position_other_slot_action", ir_flow)


if __name__ == "__main__":
    unittest.main()
