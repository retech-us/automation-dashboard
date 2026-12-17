"""Barcode on a stored scan photo compared with the UPC the backend saved."""

import importlib.util
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parents[0]
sys.path.insert(0, str(ROOT.parent))
sys.path.insert(0, str(ROOT))

from core import product_identification as pid  # noqa: E402
from core.product_identification import (  # noqa: E402
    box_of,
    candidate_printed_names,
    clean_package_text,
    codes_match,
    compare_identifications,
    match_printed_name,
    read_barcode,
    read_package_name,
    scan_image_url,
)

HAS_ZXING = importlib.util.find_spec("zxingcpp") is not None
HAS_RAPIDOCR = importlib.util.find_spec("rapidocr_onnxruntime") is not None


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

    def test_a_printed_name_that_matches_one_planogram_product_names_that_product(self):
        catalog = [
            {"upc": "111111111111", "name": "Yoplait Strawberry Lowfat Yogurt"},
            {"upc": "222222222222", "name": "Yoplait Vanilla Yogurt"},
        ]
        found = match_printed_name("Yoplait Strawberry Yogurt", catalog)
        self.assertEqual(found["upc"], "111111111111")
        self.assertIsNone(match_printed_name("Yoplait Yogurt", catalog))
        names = [item["name"] for item in candidate_printed_names("Yoplait Yogurt", catalog)]
        self.assertEqual(names, [
            "Yoplait Strawberry Lowfat Yogurt",
            "Yoplait Vanilla Yogurt",
        ])

    def test_an_abbreviated_planogram_flavor_matches_the_printed_flavor(self):
        catalog = [
            {"upc": "111111111111", "name": "CHOBANI CREATIONS CHRY CHSCKE 5.3 OZ"},
            {"upc": "222222222222", "name": "CHOBANI CREATIONS CRML SUNDAE 5.3 OZ"},
            {"upc": "333333333333", "name": "CHOBANI CREATIONS TIRAMISU 5.3 OZ"},
        ]
        found = match_printed_name("Chobani Creations Cherry Cheesecake", catalog)
        self.assertEqual(found["upc"], "111111111111")
        self.assertEqual(match_printed_name("Chobani Creations Matcha Tiramisu", catalog)["upc"], "333333333333")
        self.assertIsNone(match_printed_name("Chobani Creations", catalog))

    def test_each_bay_is_read_before_a_cap_stops_on_the_first_bay(self):
        import core.product_identification as identification
        previous = identification.MAX_READS
        identification.MAX_READS = 2
        try:
            payloads = [
                {"id": 1, "section": "1", "stage": "pre_photo", "items": [
                    _item("111111111111", "1:1", (0, 0, 10, 10)),
                    _item("111111111111", "1:2", (0, 0, 10, 10)),
                    _item("111111111111", "1:3", (0, 0, 10, 10)),
                ]},
                {"id": 2, "section": "2", "stage": "pre_photo", "items": [
                    _item("111111111111", "2:1", (0, 0, 10, 10)),
                ]},
            ]
            report = compare_identifications(payloads, {1: b"a", 2: b"b"}, lambda image, box: "111111111111")
        finally:
            identification.MAX_READS = previous
        stage = report["by_stage"]["pre_photo"]
        sections = {item["section"] for item in stage["match_items"]}
        self.assertEqual(sections, {"1", "2"})
        self.assertEqual(stage["not_scanned"], 2)

    def test_photos_are_fetched_per_scan_only_when_their_products_are_read(self):
        import core.product_identification as identification
        previous = identification.MAX_READS
        identification.MAX_READS = 2
        fetched = []

        def fetch(scan_id):
            fetched.append(scan_id)
            return b"photo-%d" % scan_id

        def payloads():
            return [
                {"id": 1, "section": "1", "stage": "pre_photo", "items": [
                    _item("111111111111", "1:1", (0, 0, 10, 10)),
                    _item("111111111111", "1:2", (0, 0, 10, 10)),
                    _item("111111111111", "1:3", (0, 0, 10, 10)),
                ]},
                {"id": 2, "section": "2", "stage": "pre_photo", "items": [
                    _item("111111111111", "2:1", (0, 0, 10, 10)),
                ]},
                {"id": 3, "section": "3", "stage": "pre_photo", "items": [
                    _item("111111111111", "3:1", (0, 0, 10, 10)),
                ]},
            ]

        try:
            report = compare_identifications(payloads(), fetch, lambda image, box: "111111111111")
            dict_report = compare_identifications(
                payloads(), {1: b"photo-1", 2: b"photo-2", 3: b"photo-3"}, lambda image, box: "111111111111"
            )
        finally:
            identification.MAX_READS = previous
        # Scan 3 has no product among the first two reads, so its photo is never downloaded.
        self.assertEqual(sorted(fetched), [1, 2])
        self.assertEqual(report["by_stage"], dict_report["by_stage"])
        self.assertEqual(report["by_stage"]["pre_photo"]["not_scanned"], 3)

    def test_a_photo_that_cannot_be_fetched_leaves_its_products_unread(self):
        payloads = [
            {"id": 1, "section": "1", "stage": "pre_photo", "items": [_item("111111111111", "1:1", (0, 0, 10, 10))]},
            {"id": 2, "section": "2", "stage": "pre_photo", "items": [_item("111111111111", "2:1", (0, 0, 10, 10))]},
        ]
        report = compare_identifications(
            payloads, lambda scan_id: None if scan_id == 2 else b"photo", lambda image, box: "111111111111"
        )
        stage = report["by_stage"]["pre_photo"]
        self.assertEqual(len(stage["match_items"]), 1)
        self.assertEqual(stage["not_read"], 1)

    def test_a_printed_name_for_a_different_product_is_the_backend(self):
        catalog = [
            {"upc": "111111111111", "name": "Yoplait Strawberry Lowfat Yogurt"},
            {"upc": "222222222222", "name": "Yoplait Vanilla Yogurt"},
        ]
        payload = {
            "id": 5,
            "section": "1",
            "stage": "pre_photo",
            "items": [_item("222222222222", "1:1", (0, 0, 10, 10), "Yoplait Vanilla Yogurt")],
        }

        def names(image, box):
            return "Yoplait Strawberry Yogurt"

        report = compare_identifications(
            [payload], {5: b"photo"}, lambda image, box: None, name_reader=names, catalog=catalog
        )
        stage = report["by_stage"]["pre_photo"]
        self.assertEqual(stage["backend_misidentified"], 1)
        self.assertEqual(stage["mismatch_items"][0]["printed_name"], "Yoplait Strawberry Lowfat Yogurt")
        self.assertEqual(stage["mismatch_items"][0]["printed_upc"], "111111111111")

    def test_a_printed_name_that_matches_the_backend_product_is_ok(self):
        catalog = [
            {"upc": "111111111111", "name": "Yoplait Strawberry Lowfat Yogurt"},
            {"upc": "222222222222", "name": "Yoplait Vanilla Yogurt"},
        ]
        payload = {
            "id": 5,
            "section": "1",
            "stage": "pre_photo",
            "items": [_item("111111111111", "1:1", (0, 0, 10, 10), "Yoplait Strawberry Lowfat Yogurt")],
        }
        report = compare_identifications(
            [payload],
            {5: b"photo"},
            lambda image, box: None,
            name_reader=lambda image, box: "Yoplait Strawberry Yogurt",
            catalog=catalog,
        )
        stage = report["by_stage"]["pre_photo"]
        self.assertEqual(stage["matched"], 1)
        self.assertEqual(stage["backend_misidentified"], 0)
        self.assertEqual(stage["match_items"][0]["printed_name"], "Yoplait Strawberry Lowfat Yogurt")

    def test_a_shared_line_is_listed_with_the_products_it_still_fits(self):
        catalog = [
            {"upc": "111111111111", "name": "Yoplait Strawberry Lowfat Yogurt"},
            {"upc": "222222222222", "name": "Yoplait Vanilla Yogurt"},
        ]
        payload = {
            "id": 5,
            "section": "1",
            "stage": "pre_photo",
            "items": [_item("222222222222", "1:1", (0, 0, 10, 10), "Yoplait Vanilla Yogurt")],
        }
        report = compare_identifications(
            [payload],
            {5: b"photo"},
            lambda image, box: None,
            name_reader=lambda image, box: "Yoplait Yogurt",
            catalog=catalog,
        )
        stage = report["by_stage"]["pre_photo"]
        self.assertEqual(stage["backend_misidentified"], 0)
        self.assertEqual(stage["partial"], 1)
        self.assertEqual(stage["partial_items"][0]["candidates"], [
            "Yoplait Strawberry Lowfat Yogurt",
            "Yoplait Vanilla Yogurt",
        ])

    def test_symbol_noise_is_not_listed_as_the_package_name(self):
        self.assertIsNone(clean_package_text("vd ~ < m SE aa ~~ crass : -* Se = SS S"))
        self.assertEqual(clean_package_text("Chobani Creations Cherry Cheesecake"), "Chobani Creations Cherry Cheesecake")
        payload = {
            "id": 5,
            "section": "1",
            "stage": "pre_photo",
            "items": [_item("111111111111", "6:1", (0, 0, 10, 10), "RATIO PROTEIN VANILLA 5.3 OZ")],
        }
        report = compare_identifications(
            [payload],
            {5: b"photo"},
            lambda image, box: None,
            name_reader=lambda image, box: "vd ~ < m SE aa ~~ crass : -* Se = SS S",
        )
        stage = report["by_stage"]["pre_photo"]
        self.assertEqual(stage["not_read"], 1)
        self.assertEqual(stage["labeled_items"], [])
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


def _png_bytes(image):
    import io
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


class PackageReaderTests(unittest.TestCase):
    """Readers that work on a server without zbar or tesseract (zxing-cpp and RapidOCR)."""

    @unittest.skipUnless(HAS_ZXING, "zxing-cpp is not installed")
    def test_zxing_reads_a_barcode_from_the_product_area(self):
        import zxingcpp
        from PIL import Image

        import numpy as np

        barcode = zxingcpp.write_barcode(zxingcpp.BarcodeFormat.EAN13, "0123456789012", 300, 120)
        code = Image.fromarray(np.asarray(barcode).astype("uint8")).convert("RGB")
        canvas = Image.new("RGB", (480, 260), "white")
        canvas.paste(code, (90, 70))
        with patch.object(pid, "_crop", return_value=canvas):
            # zxing may return the UPC-A form (leading zero dropped); codes_match treats both as the same product.
            self.assertTrue(codes_match(pid._read_zxing(canvas), "0123456789012"))

    def test_zxing_is_used_when_zbar_is_not_installed(self):
        with patch.dict(sys.modules, {"pyzbar": None, "pyzbar.pyzbar": None}), \
                patch.object(pid.shutil, "which", return_value=None), \
                patch.object(pid, "_zxing_available", return_value=True):
            self.assertEqual(pid.reader_name(), "zxing")

    def test_no_barcode_reader_is_reported_when_nothing_is_installed(self):
        with patch.dict(sys.modules, {"pyzbar": None, "pyzbar.pyzbar": None}), \
                patch.object(pid.shutil, "which", return_value=None), \
                patch.object(pid, "_zxing_available", return_value=False):
            self.assertEqual(pid.reader_name(), "")

    def test_read_barcode_dispatches_to_zxing(self):
        with patch.object(pid, "reader_name", return_value="zxing"), \
                patch.object(pid, "_crop", return_value=object()), \
                patch.object(pid, "_read_zxing", return_value="0123456789012") as reader:
            self.assertEqual(read_barcode(b"x", (0.0, 0.0, 1.0, 1.0)), "0123456789012")
            reader.assert_called_once()

    def test_rapidocr_is_preferred_over_tesseract_for_printed_names(self):
        with patch.object(pid, "_vision_binary", return_value=None), \
                patch.object(pid, "_rapidocr_available", return_value=True), \
                patch.object(pid.shutil, "which", return_value="/usr/bin/tesseract"):
            self.assertEqual(pid.name_reader_name(), "rapidocr")

    def test_package_name_uses_rapidocr_before_tesseract(self):
        with patch.object(pid, "_crop", return_value=object()), \
                patch.object(pid, "_for_reading_text", side_effect=lambda crop: crop), \
                patch.object(pid, "_read_vision", return_value=None), \
                patch.object(pid, "_read_rapidocr", return_value="ICE CREAM PINT") as rapid, \
                patch.object(pid, "_read_tesseract", return_value="SHOULD NOT RUN") as tess:
            self.assertEqual(read_package_name(b"x", (0.0, 0.0, 1.0, 1.0)), "ICE CREAM PINT")
            rapid.assert_called_once()
            tess.assert_not_called()

    @unittest.skipUnless(HAS_RAPIDOCR, "rapidocr-onnxruntime is not installed")
    def test_rapidocr_reads_printed_text(self):
        from PIL import Image, ImageDraw, ImageFont

        canvas = Image.new("RGB", (640, 160), "white")
        draw = ImageDraw.Draw(canvas)
        try:
            font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 56)
        except OSError:
            font = ImageFont.load_default()
        draw.text((20, 40), "COLA ZERO", fill="black", font=font)
        text = pid._read_rapidocr(canvas) or ""
        self.assertIn("COLA", text.upper())


if __name__ == "__main__":
    unittest.main()
