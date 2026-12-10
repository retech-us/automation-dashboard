"""Excel export: the .xlsx writer, the download endpoint, and the two Intelligent Reset buttons."""

import io
import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mobile-backend-integration-tests"))

import runner_server  # noqa: E402
from core import xlsx_export  # noqa: E402

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
IR_FLOW = (ROOT / "assets/js/ir-flow.js").read_text(encoding="utf-8")
INDEX = (ROOT / "index.html").read_text(encoding="utf-8")


def read_sheet(workbook_bytes, number=1):
    """Return the rows of one sheet as lists of text or numbers, using only the standard library."""
    with zipfile.ZipFile(io.BytesIO(workbook_bytes)) as archive:
        root = ElementTree.fromstring(archive.read(f"xl/worksheets/sheet{number}.xml"))
    rows = []
    for row in root.iter("{%s}row" % NS["m"]):
        values = []
        for cell in row:
            if cell.get("t") == "inlineStr":
                values.append("".join(t.text or "" for t in cell.iter("{%s}t" % NS["m"])))
            else:
                values.append(float(cell.find("m:v", NS).text))
        rows.append(values)
    return rows


class WorkbookTests(unittest.TestCase):
    def test_the_file_is_a_valid_zip_with_every_part_excel_needs(self):
        data = xlsx_export.build_xlsx([{"name": "A", "columns": ["x"], "rows": [["1"]]}])
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            self.assertIsNone(archive.testzip())
            names = set(archive.namelist())
            for part in ("[Content_Types].xml", "_rels/.rels", "xl/workbook.xml", "xl/_rels/workbook.xml.rels",
                         "xl/styles.xml", "xl/worksheets/sheet1.xml"):
                self.assertIn(part, names)
            for name in names:
                ElementTree.fromstring(archive.read(name))  # every part is well formed XML

    def test_headers_text_and_numbers_round_trip(self):
        data = xlsx_export.build_xlsx([{"name": "Actions", "columns": ["Product", "Count"], "rows": [["Cola", 3], ["Tea", 2.5]]}])
        self.assertEqual(read_sheet(data), [["Product", "Count"], ["Cola", 3.0], ["Tea", 2.5]])

    def test_header_is_bold_frozen_and_filterable(self):
        data = xlsx_export.build_xlsx([{"name": "A", "columns": ["a", "b"], "rows": [["1", "2"]]}])
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            sheet = archive.read("xl/worksheets/sheet1.xml").decode()
            styles = archive.read("xl/styles.xml").decode()
        self.assertIn('state="frozen"', sheet)
        self.assertIn('<autoFilter ref="A1:B2"/>', sheet)
        self.assertIn("<b/>", styles)

    def test_special_characters_and_odd_values_are_kept_or_made_safe(self):
        rows = [["a & b <c> \"d\"", {"k": [1, 2]}, True, None, "bad\x00char\x0b"]]
        data = xlsx_export.build_xlsx([{"name": "S", "columns": list("12345"), "rows": rows}])
        out = read_sheet(data)[1]
        self.assertEqual(out[0], 'a & b <c> "d"')
        self.assertEqual(json.loads(out[1]), {"k": [1, 2]})  # nested data is written as JSON text, not dropped
        self.assertEqual(out[2], "Yes")
        self.assertEqual(out[-1], "badchar")  # the empty cell is simply not written

    def test_long_text_is_cut_to_the_excel_cell_limit(self):
        data = xlsx_export.build_xlsx([{"name": "S", "columns": ["t"], "rows": [["x" * 40000]]}])
        self.assertEqual(len(read_sheet(data)[1][0]), xlsx_export.MAX_CELL_CHARS)

    def test_sheet_names_are_valid_and_unique(self):
        self.assertEqual(xlsx_export.sheet_name("A/B:C*D?[E]"), "A B C D  E")
        self.assertEqual(len(xlsx_export.sheet_name("x" * 80)), 31)
        data = xlsx_export.build_xlsx([{"name": "Same", "columns": ["a"], "rows": []}, {"name": "same", "columns": ["a"], "rows": []}])
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            workbook = archive.read("xl/workbook.xml").decode()
        self.assertIn('name="Same"', workbook)
        self.assertIn('name="same (2)"', workbook)

    def test_column_letters_past_z(self):
        self.assertEqual([xlsx_export.column_letter(i) for i in (0, 25, 26, 27, 701, 702)], ["A", "Z", "AA", "AB", "ZZ", "AAA"])

    def test_bad_input_is_rejected(self):
        for bad in (None, [], [1], [{"name": "A"}], [{"name": "A", "columns": ["a"], "rows": "no"}]):
            with self.assertRaises(ValueError):
                xlsx_export.build_xlsx(bad)

    def test_file_names_cannot_escape_the_download_folder(self):
        self.assertEqual(xlsx_export.safe_filename("../../etc/passwd"), "etc_passwd.xlsx")
        self.assertEqual(xlsx_export.safe_filename("report 1.xlsx"), "report_1.xlsx")
        self.assertEqual(xlsx_export.safe_filename(""), "export.xlsx")


class EndpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), runner_server.ReboticsRunnerHandler)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def post(self, body):
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/runner/export_xlsx",
            data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST")
        return urllib.request.urlopen(request, timeout=10)

    def test_the_endpoint_returns_a_downloadable_workbook(self):
        sheets = [{"name": "Actions", "columns": ["Product"], "rows": [["Cola"]]}]
        with self.post({"filename": "pre_photo_actions_task_1.xlsx", "sheets": sheets}) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers["Content-Type"], xlsx_export.XLSX_MIME)
            self.assertIn('attachment; filename="pre_photo_actions_task_1.xlsx"', response.headers["Content-Disposition"])
            self.assertEqual(read_sheet(response.read()), [["Product"], ["Cola"]])

    def test_bad_input_gets_a_clear_error_not_a_broken_file(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.post({"filename": "x.xlsx", "sheets": []})
        self.assertEqual(caught.exception.code, 400)
        self.assertIn("at least one sheet", json.loads(caught.exception.read())["error"])


class PlacementListTests(unittest.TestCase):
    def test_the_marked_ok_list_is_not_cut_short_so_the_export_is_complete(self):
        source = (ROOT / "mobile-backend-integration-tests/core/scan_issue_investigator.py").read_text(encoding="utf-8")
        self.assertIn('"ok_wrong_position_items": ok_wrong,', source)
        self.assertNotIn('"ok_wrong_position_items": ok_wrong[:', source)


class PageButtonTests(unittest.TestCase):
    def test_pre_photo_actions_widget_has_an_export_button(self):
        header = INDEX.index("<h3>Pre-photo actions</h3>")
        self.assertIn('id="ir-export-generated"', INDEX[header:header + 900])
        self.assertIn("exportGeneratedActions(meta, generated, exportGeneratedButton)", IR_FLOW)
        self.assertIn("exportGeneratedButton.disabled = generatedCount === 0;", IR_FLOW)

    def test_marked_ok_widget_has_an_export_button(self):
        card = INDEX.index('id="ir-placement-check"')
        self.assertIn('id="ir-export-placement"', INDEX[card:card + 1400])
        self.assertIn("exportPlacementReport(report, lastPlacementArgs, button)", IR_FLOW)

    def test_both_buttons_use_the_one_download_path(self):
        self.assertEqual(IR_FLOW.count("fetch('/api/runner/export_xlsx'"), 1)
        for name in ("function exportGeneratedActions(", "function exportPlacementReport(", "function sheetFromObjects("):
            self.assertIn(name, IR_FLOW)

    def test_every_field_on_an_action_reaches_the_sheet(self):
        # named columns first, then every other field, skipping only fields empty on every row
        self.assertIn("Object.keys(row).forEach((key) => {", IR_FLOW)
        self.assertIn("rows.some((other) => other[key] != null && other[key] !== '')", IR_FLOW)
        self.assertIn("...item,", IR_FLOW)

    def test_placement_export_covers_pre_and_post_photo(self):
        self.assertIn("Object.keys(labels).forEach((key) => {", IR_FLOW)
        self.assertIn("'Pre-photo'", IR_FLOW)
        self.assertIn("'Post-photo'", IR_FLOW)

    def test_scripts_are_cache_busted_together(self):
        self.assertIn("ir-flow.js?v=20261210i", INDEX)


if __name__ == "__main__":
    unittest.main()
