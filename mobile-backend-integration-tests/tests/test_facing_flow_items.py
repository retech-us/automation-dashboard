"""Expected and found facings on increase and decrease facing action items in the Intelligent Reset flow."""
import unittest

from core.facing_check import annotate_facing_items


def _line(section, shelf, upc, planned, detected):
    return {"section": section, "shelf": shelf, "upc": upc, "planned_facings": planned, "detected_facings": detected}


def _flow(*items):
    return {"action_batches": {"b1": {"items": list(items)}}}


class AnnotateFacingItemsTests(unittest.TestCase):
    def test_a_decrease_in_its_planned_slot_gets_expected_and_found(self):
        flow = _flow({"action_type": "ACTION_DECREASE_FACING", "upc": "111", "from_bay": "Bay 2", "to_bay": "Bay 2",
                      "from_shelf": 4, "to_shelf": 4})
        count = annotate_facing_items(flow, [_line("2", 4, "111", 1, 2)])
        item = flow["action_batches"]["b1"]["items"][0]
        self.assertEqual(count, 1)
        self.assertEqual((item["expected_facings"], item["found_facings"]), (1, 2))
        self.assertTrue(item["in_planned_slot"])
        self.assertEqual(item["slot_note"], "In its planned slot")

    def test_an_increase_uses_the_target_shelf(self):
        flow = _flow({"action_type": "ACTION_INCREASE_FACING", "upc": "222", "from_bay": "Bay 1", "to_bay": "Bay 1",
                      "from_shelf": 6, "to_shelf": 7})
        annotate_facing_items(flow, [_line("1", 7, "222", 3, 2), _line("1", 6, "222", 0, 1)])
        item = flow["action_batches"]["b1"]["items"][0]
        self.assertEqual((item["expected_facings"], item["found_facings"]), (3, 2))
        self.assertTrue(item["in_planned_slot"])

    def test_a_product_planned_on_a_shelf_but_not_found_there_is_not_in_its_slot(self):
        flow = _flow({"action_type": "ACTION_INCREASE_FACING", "upc": "333", "to_bay": "Bay 3", "to_shelf": 5})
        annotate_facing_items(flow, [_line("3", 5, "333", 2, 0)])
        item = flow["action_batches"]["b1"]["items"][0]
        self.assertEqual((item["expected_facings"], item["found_facings"]), (2, 0))
        self.assertFalse(item["in_planned_slot"])
        self.assertEqual(item["slot_note"], "Planned on this shelf, not found on the photo")

    def test_a_product_found_where_the_planogram_does_not_plan_it_is_not_in_its_slot(self):
        flow = _flow({"action_type": "ACTION_DECREASE_FACING", "upc": "444", "to_bay": "Bay 4", "to_shelf": 2})
        annotate_facing_items(flow, [_line("4", 2, "444", 0, 2)])
        item = flow["action_batches"]["b1"]["items"][0]
        self.assertEqual((item["expected_facings"], item["found_facings"]), (0, 2))
        self.assertFalse(item["in_planned_slot"])
        self.assertEqual(item["slot_note"], "Found here, but the planogram does not plan it on this shelf")

    def test_neither_planned_nor_found_is_reported_as_such(self):
        flow = _flow({"action_type": "ACTION_INCREASE_FACING", "upc": "555", "to_bay": "Bay 5", "to_shelf": 1})
        annotate_facing_items(flow, [])
        item = flow["action_batches"]["b1"]["items"][0]
        self.assertEqual((item["expected_facings"], item["found_facings"]), (0, 0))
        self.assertEqual(item["slot_note"], "Not planned here and not on the photo")

    def test_other_action_types_are_left_alone(self):
        flow = _flow({"action_type": "ACTION_MOVE", "upc": "666", "to_bay": "Bay 1", "to_shelf": 2})
        self.assertEqual(annotate_facing_items(flow, [_line("1", 2, "666", 1, 1)]), 0)
        self.assertNotIn("expected_facings", flow["action_batches"]["b1"]["items"][0])

    def test_a_missing_shelf_or_bay_does_not_crash(self):
        flow = _flow({"action_type": "ACTION_DECREASE_FACING", "upc": "777"})
        annotate_facing_items(flow, [_line("1", 1, "777", 1, 2)])
        item = flow["action_batches"]["b1"]["items"][0]
        self.assertEqual((item["expected_facings"], item["found_facings"]), (0, 0))
        self.assertFalse(item["in_planned_slot"])

    def test_bay_names_match_planogram_sections_by_number(self):
        flow = _flow({"action_type": "ACTION_DECREASE_FACING", "upc": "888", "to_bay": "Bay 3", "to_shelf": 3})
        annotate_facing_items(flow, [_line(3, 3, "888", 1, 3)])
        self.assertTrue(flow["action_batches"]["b1"]["items"][0]["in_planned_slot"])


class AnnotateRealCaseTests(unittest.TestCase):
    """Task 45900794, section 1 (Bay 1): the same products the facing card reports."""

    def test_the_real_case_gets_expected_and_found_facings(self):
        import json
        from pathlib import Path
        from core.facing_check import facing_check

        fixture = Path(__file__).resolve().parent / "fixtures" / "facing_check_task_45900794_section1.json"
        data = json.loads(fixture.read_text())
        lines = facing_check(data["planogram"], data["detections"], data["backend_upcs"])["lines"]
        flow = _flow(
            {"action_type": "ACTION_DECREASE_FACING", "upc": "041570030851", "to_bay": "Bay 1", "to_shelf": 6},
            {"action_type": "ACTION_INCREASE_FACING", "upc": "041570110706", "to_bay": "Bay 1", "to_shelf": 7},
            {"action_type": "ACTION_INCREASE_FACING", "upc": "041570110706", "to_bay": "Bay 1", "to_shelf": 6},
        )
        annotate_facing_items(flow, lines)
        decrease, increase_on_7, increase_on_6 = flow["action_batches"]["b1"]["items"]
        self.assertEqual((decrease["expected_facings"], decrease["found_facings"]), (1, 2))
        self.assertTrue(decrease["in_planned_slot"])
        self.assertEqual((increase_on_7["expected_facings"], increase_on_7["found_facings"]), (3, 2))
        self.assertTrue(increase_on_7["in_planned_slot"])
        self.assertEqual((increase_on_6["expected_facings"], increase_on_6["found_facings"]), (0, 1))
        self.assertFalse(increase_on_6["in_planned_slot"])


if __name__ == "__main__":
    unittest.main()
