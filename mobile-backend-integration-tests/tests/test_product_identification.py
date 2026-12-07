"""Barcode on a stored scan photo compared with the UPC the backend saved."""

import sys
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parents[0]
sys.path.insert(0, str(ROOT.parent))
sys.path.insert(0, str(ROOT))

from core.product_identification import box_of, codes_match, compare_identifications, scan_image_url  # noqa: E402


def _item(upc, slot, box, label="Yogurt"):
    x0, y0, x1, y1 = box
    return {
        "upc": upc,
        "label": label,
        "on_shelf_position": slot,
        "type": "ok",
        "x_min": x0,
        "y_min": y0,
        "x_max": x1,
        "y_max": y1,
    }


class CodeMatchTests(unittest.TestCase):
    def test_leading_zero_and_check_digit_wrapper_still_match(self):
        self.assertTrue(codes_match("012345678905", "12345678905"))
        self.assertTrue(codes_match("12345678905", "012345678905"))

    def test_different_products_do_not_match(self):
        self.assertFalse(codes_match("111111111111", "222222222222"))
        self.assertFalse(codes_match("", "123456789012"))


class BoxTests(unittest.TestCase):
    def test_box_comes_from_the_stored_polygon_when_the_fields_are_absent(self):
        self.assertEqual(box_of({"coordinates": [[10, 20], [40, 80]]}), (10, 20, 40, 80))

    def test_a_product_without_a_box_cannot_be_cropped(self):
        self.assertIsNone(box_of({"upc": "1"}))


class CompareTests(unittest.TestCase):
    def test_a_matching_barcode_is_ok_and_a_different_one_is_the_backend(self):
        payload = {
            "id": 5,
            "section": "1",
            "stage": "pre_photo",
            "merged_image_jpeg": "https://example/old-scan.jpg",
            "items": [
                _item("111111111111", "1:1", (0, 0, 10, 10), "Product A"),
                _item("222222222222", "1:2", (20, 0, 30, 10), "Product B"),
            ],
        }
        reads = {"111111111111": "0111111111111", "222222222222": "333333333333"}

        def reader(image, box):
            return reads["111111111111"] if box[0] < 15 else reads["222222222222"]

        report = compare_identifications([payload], {5: b"photo"}, reader)
        stage = report["by_stage"]["pre_photo"]
        self.assertEqual(stage["matched"], 1)
        self.assertEqual(stage["backend_misidentified"], 1)
        self.assertEqual(stage["mismatch_items"][0]["backend_upc"], "222222222222")
        self.assertEqual(stage["mismatch_items"][0]["barcode"], "333333333333")
        self.assertEqual(scan_image_url(payload), "https://example/old-scan.jpg")

    def test_an_unreadable_crop_is_not_called_a_mismatch(self):
        payload = {
            "id": 5,
            "section": "1",
            "stage": "post_photo",
            "items": [_item("111111111111", "2:1", (0, 0, 10, 10))],
        }
        report = compare_identifications([payload], {5: b"photo"}, lambda image, box: None)
        stage = report["by_stage"]["post_photo"]
        self.assertEqual(stage["not_read"], 1)
        self.assertEqual(stage["backend_misidentified"], 0)

    def test_a_missing_stored_photo_leaves_the_products_unchecked(self):
        payload = {
            "id": 9,
            "section": "1",
            "stage": "pre_photo",
            "items": [_item("111111111111", "1:1", (0, 0, 10, 10))],
        }
        report = compare_identifications([payload], {9: None}, lambda image, box: "111111111111")
        self.assertEqual(report["by_stage"]["pre_photo"]["not_read"], 1)
        self.assertEqual(report["reads"], 0)


if __name__ == "__main__":
    unittest.main()
