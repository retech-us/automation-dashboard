"""Facing check: planogram facings against the before photo, on task 45900794 (stgsams, section 1, shelves 6-7)."""
import json
import unittest
from pathlib import Path

from core.facing_check import facing_check, horizontal_facings, planogram_facing_rows, scan_detections

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "facing_check_task_45900794_section1.json"

BLDM_RST = "041570030851"        # shelf 6, planned 1 facing, 2 detected at position 1
LT_SLT_LW = "041570057254"       # shelf 6, planned 1 facing, not detected, no action row
SALT_ALMOND = "041570110706"     # planned shelf 7 with 3 facings; 2 on shelf 7 and 1 on shelf 6
OVN_RST = "041570056998"         # shelf 6, planned 1 facing, 2 detected at position 6
ADDS = ("861297000308", "851562008412")  # shelf 6, planned, nothing detected, ADD rows exist


class FacingCheckRealDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        data = json.loads(FIXTURE.read_text())
        cls.result = facing_check(data["planogram"], data["detections"], data["backend_upcs"])
        cls.lines = {(l["section"], l["shelf"], l["upc"]): l for l in cls.result["lines"]}

    def line(self, shelf, upc, section="1"):
        return self.lines[(section, shelf, upc)]

    def test_the_extra_facing_at_shelf_6_is_found(self):
        line = self.line(6, BLDM_RST)
        self.assertEqual(line["status"], "extra_facing")
        self.assertEqual((line["planned_facings"], line["detected_facings"]), (1, 2))
        self.assertIn({"place": "Section 1 · shelf 6", "upc": BLDM_RST, "name": "BLDM RST SLT ALMD VAL BAG", "extra": 1},
                      self.result["extra_facings"])

    def test_salt_almond_is_on_shelf_6_but_planned_on_shelf_7(self):
        self.assertEqual(self.line(6, SALT_ALMOND)["status"], "unplanned")
        self.assertEqual(self.line(6, SALT_ALMOND)["detected_positions"], [2])
        self.assertEqual(self.line(7, SALT_ALMOND)["status"], "short_facing")
        self.assertEqual(self.line(7, SALT_ALMOND)["planned_facings"], 3)
        self.assertEqual(self.line(7, SALT_ALMOND)["detected_facings"], 2)

    def test_the_shelf_6_facing_moves_to_shelf_7_to_fill_it(self):
        self.assertIn({"upc": SALT_ALMOND, "name": "BLDM SALT ALMOND NUTS", "from": "Section 1 · shelf 6",
                       "to": "Section 1 · shelf 7", "facings": 1}, self.result["moves"])
        self.assertNotIn(SALT_ALMOND, [u["upc"] for u in self.result["unplaced"]])

    def test_the_planned_product_for_shelf_6_position_2_is_not_generated_by_the_backend(self):
        self.assertEqual(self.line(6, LT_SLT_LW)["status"], "missing")
        self.assertIn(LT_SLT_LW, [n["upc"] for n in self.result["not_generated"]])
        entry = next(n for n in self.result["not_generated"] if n["upc"] == LT_SLT_LW)
        self.assertEqual(entry["place"], "Section 1 · shelf 6")

    def test_planned_products_with_action_rows_are_not_flagged_as_not_generated(self):
        flagged = {n["upc"] for n in self.result["not_generated"]}
        for upc in ADDS:
            self.assertEqual(self.line(6, upc)["status"], "missing")
            self.assertNotIn(upc, flagged)

    def test_the_second_extra_facing_at_shelf_6_position_6_is_found_too(self):
        self.assertEqual(self.line(6, OVN_RST)["status"], "extra_facing")
        self.assertIn({"place": "Section 1 · shelf 6", "upc": OVN_RST, "name": "BLDM OVN RST DK CHOC ALMD", "extra": 1},
                      self.result["extra_facings"])

    def test_products_that_match_the_planogram_are_ok(self):
        for shelf, upc in ((6, "041570144107"), (6, "041570030837"), (6, "041570055373"),
                           (7, "041570110690"), (7, "041570130193")):
            self.assertEqual(self.line(shelf, upc)["status"], "ok", upc)

    def test_every_line_has_exactly_one_status_and_the_summary_adds_up(self):
        self.assertEqual(sum(self.result["summary"].values()), len(self.result["lines"]))


class FacingCheckRulesTests(unittest.TestCase):
    def test_planogram_rows_are_ordinal_per_shelf_and_carry_facings(self):
        rows = [
            {"section": "2", "shelf": 3, "position": 4, "horizontal_facing": 2, "product": {"id": 11}},
            {"section": "2", "shelf": 3, "position": 1, "horizontal_facing": 1, "product": {"id": 10}},
        ]
        places = planogram_facing_rows(rows, {"10": {"upc": "111", "title": "A"}, "11": {"upc": "222", "title": "B"}})
        self.assertEqual([(p["position"], p["upc"], p["facings"]) for p in places], [(1, "111", 1), (2, "222", 2)])

    def test_a_planned_product_not_detected_and_without_action_is_not_generated(self):
        planogram = [{"section": "1", "shelf": 2, "position": 1, "upc": "999", "name": "X", "facings": 1}]
        result = facing_check(planogram, [], backend_upcs=[])
        self.assertEqual(result["lines"][0]["status"], "missing")
        self.assertEqual([n["upc"] for n in result["not_generated"]], ["999"])

    def test_a_planned_product_not_detected_but_with_an_action_is_not_flagged(self):
        planogram = [{"section": "1", "shelf": 2, "position": 1, "upc": "999", "name": "X", "facings": 1}]
        result = facing_check(planogram, [], backend_upcs=["999"])
        self.assertEqual(result["not_generated"], [])

    def test_a_surplus_with_no_shortfall_is_reported_as_unplaced(self):
        detections = [{"section": "1", "shelf": 4, "position": 1, "upc": "555", "name": "C"}]
        result = facing_check([], detections, backend_upcs=[])
        self.assertEqual(result["lines"][0]["status"], "unplanned")
        self.assertEqual([u["upc"] for u in result["unplaced"]], ["555"])

    def test_detections_are_read_from_scan_items(self):
        payloads = [{"section": 4, "items": [
            {"upc": "555", "display_shelf": 2, "position": 3, "label": "C", "type": "ok", "action_type": "ACTION_CORRECT"},
            {"upc": "", "display_shelf": 2, "position": 3},
        ]}]
        found = scan_detections(payloads)
        self.assertEqual(found, [{"section": "4", "shelf": 2, "position": 3, "upc": "555", "name": "C",
                                  "type": "ok", "action_type": "ACTION_CORRECT", "x_min": None, "x_max": None}])

    def test_boxes_stacked_in_one_column_are_one_horizontal_facing(self):
        boxes = [
            {"section": "1", "shelf": 5, "position": 5, "upc": "9", "x_min": 1580, "x_max": 1761},
            {"section": "1", "shelf": 5, "position": 5, "upc": "9", "x_min": 1583, "x_max": 1760},
            {"section": "1", "shelf": 5, "position": 5, "upc": "9", "x_min": 1961, "x_max": 2148},
        ]
        self.assertEqual(len(horizontal_facings(boxes)), 2)


if __name__ == "__main__":
    unittest.main()
