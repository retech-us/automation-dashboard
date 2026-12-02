"""Shelf counts come from scan detections and planogram rows, not from where action rows point."""

import sys
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parents[0]
sys.path.insert(0, str(ROOT.parent))
sys.path.insert(0, str(ROOT))

from core.ir_task_flow_builder import synthesize_task_flow_from_raw_actions  # noqa: E402
from core.scan_issue_investigator import shelf_counts_by_section  # noqa: E402


def _move(item_id, cur_shelf, exp_shelf, section="1"):
    return {
        "id": item_id,
        "action": "ACTION_MOVE",
        "displayed_upc": f"0111100000{item_id}",
        "product_title": f"Product {item_id}",
        "current_position": {"shelf": cur_shelf, "position": "1", "section_info": {"name": section}},
        "expected_position": {"shelf": exp_shelf, "position": "2", "section_info": {"name": section}},
    }


class ShelfCountsBySectionTests(unittest.TestCase):
    def test_realogram_is_the_highest_shelf_the_scan_detected(self):
        scans = [{
            "section": "1",
            "items": [
                {"on_shelf_position": "1:1"},
                {"on_shelf_position": "6:3"},
                {"on_shelf_position": "7:1"},
                {"on_shelf_position": ""},
                {"on_shelf_position": "x:y"},
            ],
        }]
        counts = shelf_counts_by_section(scans, [])
        self.assertEqual(counts["realogram"], {"1": 7})

    def test_planogram_is_the_highest_shelf_of_its_rows_per_section(self):
        rows = [
            {"section": "1", "shelf": 1, "position": 1},
            {"section": "1", "shelf": 7, "position": 1},
            {"section": "2", "shelf": 4, "position": 1},
            {"section": "2", "shelf": None, "position": 2},
        ]
        counts = shelf_counts_by_section([], rows)
        self.assertEqual(counts["planogram"], {"1": 7, "2": 4})

    def test_scans_without_a_section_are_ignored(self):
        counts = shelf_counts_by_section([{"section": "", "items": [{"on_shelf_position": "9:1"}]}], [])
        self.assertEqual(counts["realogram"], {})


class FlowUsesLiveShelfCountsTests(unittest.TestCase):
    # Bay 1 action rows only reach shelf 6, but one move targets shelf 7.
    ACTIONS = [_move(1, 6, 6), _move(2, 6, 7)]

    def test_action_rows_alone_report_a_false_discrepancy(self):
        bay = synthesize_task_flow_from_raw_actions(45848904, self.ACTIONS)["bay_summaries"]["Bay 1"]
        self.assertEqual((bay["rog_shelf_count"], bay["pog_shelf_count"]), (6, 7))
        self.assertTrue(bay["has_shelf_discrepancy"])

    def test_live_scan_shelves_remove_the_false_discrepancy(self):
        flow = synthesize_task_flow_from_raw_actions(
            45848904,
            self.ACTIONS,
            metadata_override={
                "realogram_shelves_by_section": {"1": 7},
                "planogram_shelves_by_section": {"1": 7},
            },
        )
        bay = flow["bay_summaries"]["Bay 1"]
        self.assertEqual((bay["rog_shelf_count"], bay["pog_shelf_count"]), (7, 7))
        self.assertFalse(bay["has_shelf_discrepancy"])

    def test_a_real_missing_shelf_is_still_reported(self):
        flow = synthesize_task_flow_from_raw_actions(
            45848904,
            self.ACTIONS,
            metadata_override={
                "realogram_shelves_by_section": {"1": 5},
                "planogram_shelves_by_section": {"1": 7},
            },
        )
        bay = flow["bay_summaries"]["Bay 1"]
        self.assertEqual((bay["rog_shelf_count"], bay["pog_shelf_count"]), (5, 7))
        self.assertTrue(bay["has_shelf_discrepancy"])

    def test_zero_or_missing_live_counts_keep_the_action_based_count(self):
        flow = synthesize_task_flow_from_raw_actions(
            45848904,
            self.ACTIONS,
            metadata_override={"realogram_shelves_by_section": {"1": 0}, "planogram_shelves_by_section": {}},
        )
        bay = flow["bay_summaries"]["Bay 1"]
        self.assertEqual((bay["rog_shelf_count"], bay["pog_shelf_count"]), (6, 7))


if __name__ == "__main__":
    unittest.main()
