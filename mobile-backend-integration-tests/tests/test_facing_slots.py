"""Facing check, slot rules: increase and decrease only for products found in their planned slot.

Every other planned or found product goes to not_in_slot, with what was expected and what was found.
"""
import json
import unittest
from pathlib import Path

from core.facing_check import facing_check

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "facing_check_task_45900794_section1.json"

BLDM_RST = "041570030851"        # shelf 6: planned 1, found 2 -> decrease
OVN_RST = "041570056998"         # shelf 6: planned 1, found 2 -> decrease
LT_SLT_LW = "041570057254"       # shelf 6: planned 1, found 0 -> not in slot
SALT_ALMOND = "041570110706"     # shelf 7: planned 3, found 2 -> increase; 1 found on shelf 6 -> not in slot
ADDS = ("861297000308", "851562008412")  # shelf 6: planned, found 0 -> not in slot


def _pos(place, upc, **fields):
    return {"place": place, "upc": upc, **fields}


class FacingSlotRealDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        data = json.loads(FIXTURE.read_text())
        cls.result = facing_check(data["planogram"], data["detections"], data["backend_upcs"])

    def find(self, items, place, upc):
        return [i for i in items if i["place"] == place and i["upc"] == upc]

    def test_decrease_shows_expected_and_found_for_the_products_in_their_slot(self):
        (item,) = self.find(self.result["decrease"], "Section 1 · shelf 6", BLDM_RST)
        self.assertEqual((item["expected"], item["found"], item["to_remove"]), (1, 2, 1))
        self.assertTrue(item["in_slot"])
        (ovn,) = self.find(self.result["decrease"], "Section 1 · shelf 6", OVN_RST)
        self.assertEqual((ovn["expected"], ovn["found"], ovn["to_remove"]), (1, 2, 1))

    def test_increase_shows_salt_almond_short_on_its_planned_shelf(self):
        (item,) = self.find(self.result["increase"], "Section 1 · shelf 7", SALT_ALMOND)
        self.assertEqual((item["expected"], item["found"], item["to_add"]), (3, 2, 1))
        self.assertTrue(item["in_slot"])

    def test_increase_and_decrease_only_hold_products_found_in_their_planned_slot(self):
        for item in self.result["increase"]:
            self.assertGreater(item["found"], 0, item)
            self.assertLess(item["found"], item["expected"], item)
        for item in self.result["decrease"]:
            self.assertGreater(item["found"], item["expected"], item)
            self.assertGreater(item["expected"], 0, item)

    def test_a_product_out_of_its_slot_is_never_an_increase_or_decrease(self):
        # SALT ALMOND is short on shelf 7 (increase) but also found on shelf 6, where it is not planned.
        self.assertEqual(self.find(self.result["decrease"], "Section 1 · shelf 6", SALT_ALMOND), [])
        self.assertEqual(self.find(self.result["increase"], "Section 1 · shelf 6", SALT_ALMOND), [])
        (off,) = self.find(self.result["not_in_slot"], "Section 1 · shelf 6", SALT_ALMOND)
        self.assertEqual(off["kind"], "found_off_plan")
        self.assertEqual((off["expected"], off["found"]), (0, 1))
        self.assertIn("Section 1 · shelf 7", " ".join(off["planned_on"]))

    def test_planned_but_not_found_is_listed_as_not_in_slot_with_expected_and_found(self):
        (item,) = self.find(self.result["not_in_slot"], "Section 1 · shelf 6", LT_SLT_LW)
        self.assertEqual(item["kind"], "planned_not_found")
        self.assertEqual((item["expected"], item["found"]), (1, 0))
        self.assertFalse(item["has_action"])

    def test_planned_not_found_with_an_action_row_says_so(self):
        for upc in ADDS:
            (item,) = self.find(self.result["not_in_slot"], "Section 1 · shelf 6", upc)
            self.assertTrue(item["has_action"], upc)

    def test_no_place_is_both_in_slot_and_not_in_slot(self):
        in_slot = {(i["place"], i["upc"]) for i in self.result["increase"] + self.result["decrease"]}
        off = {(i["place"], i["upc"]) for i in self.result["not_in_slot"]}
        self.assertEqual(in_slot & off, set())


class FacingSlotRulesTests(unittest.TestCase):
    def test_found_fewer_than_planned_in_the_planned_slot_is_an_increase(self):
        planogram = [{"section": "1", "shelf": 2, "position": 1, "upc": "111", "name": "A", "facings": 3}]
        detections = [{"section": "1", "shelf": 2, "position": 1, "upc": "111", "name": "A"}]
        result = facing_check(planogram, detections, backend_upcs=["111"])
        self.assertEqual(result["increase"], [{
            "place": "Section 1 · shelf 2", "upc": "111", "name": "A",
            "expected": 3, "found": 1, "to_add": 2, "in_slot": True,
        }])
        self.assertEqual(result["decrease"], [])
        self.assertEqual(result["not_in_slot"], [])

    def test_found_more_than_planned_in_the_planned_slot_is_a_decrease(self):
        planogram = [{"section": "1", "shelf": 2, "position": 1, "upc": "111", "name": "A", "facings": 1}]
        detections = [{"section": "1", "shelf": 2, "position": 1, "upc": "111", "name": "A"},
                      {"section": "1", "shelf": 2, "position": 1, "upc": "111", "name": "A"}]
        result = facing_check(planogram, detections, backend_upcs=[])
        self.assertEqual(result["decrease"], [{
            "place": "Section 1 · shelf 2", "upc": "111", "name": "A",
            "expected": 1, "found": 2, "to_remove": 1, "in_slot": True,
        }])
        self.assertEqual(result["increase"], [])

    def test_found_on_a_shelf_the_planogram_does_not_plan_is_not_in_slot(self):
        planogram = [{"section": "1", "shelf": 2, "position": 1, "upc": "222", "name": "B", "facings": 1}]
        detections = [{"section": "1", "shelf": 4, "position": 1, "upc": "111", "name": "A"}]
        result = facing_check(planogram, detections, backend_upcs=[])
        self.assertEqual(result["increase"], [])
        self.assertEqual(result["decrease"], [])
        off = [i for i in result["not_in_slot"] if i["upc"] == "111"]
        self.assertEqual(off, [{
            "kind": "found_off_plan", "place": "Section 1 · shelf 4", "upc": "111", "name": "A",
            "expected": 0, "found": 1, "planned_on": [], "has_action": False,
        }])

    def test_planned_and_not_found_is_not_in_slot_and_not_an_increase(self):
        planogram = [{"section": "1", "shelf": 2, "position": 1, "upc": "999", "name": "X", "facings": 2}]
        result = facing_check(planogram, [], backend_upcs=[])
        self.assertEqual(result["increase"], [])
        self.assertEqual(result["not_in_slot"], [{
            "kind": "planned_not_found", "place": "Section 1 · shelf 2", "upc": "999", "name": "X",
            "expected": 2, "found": 0, "has_action": False,
        }])


if __name__ == "__main__":
    unittest.main()
