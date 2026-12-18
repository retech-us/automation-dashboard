import contextlib
import io
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import build_guide as bg  # noqa: E402


def row(name, category="match", **extra):
    base = {
        "name": name,
        "title": name.replace("_", " ").capitalize(),
        "repo": "management",
        "category": category,
        "category_title": "Product recognition & matching",
        "group": "G",
        "kind": "number",
        "default_text": "0.5",
        "default_value": 0.5,
        "help": "Help for " + name,
        "areas": ["Planogram comparison"],
        "read_count": 0,
        "reads": [],
        "links": [],
    }
    base.update(extra)
    return base


class BuildGuideTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, data):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        return path

    def test_merges_explanation_and_keeps_setting_without_one(self):
        rows = [row("A_SETTING"), row("B_SETTING")]
        exps = {"A_SETTING": {"plain": "Plain A", "impact": "Impact A"}}
        data, missing, stale = bg.build(rows, exps)
        by_name = {s["name"]: s for s in data["settings"]}
        self.assertEqual(by_name["A_SETTING"]["plain"], "Plain A")
        self.assertEqual(by_name["A_SETTING"]["impact"], "Impact A")
        self.assertEqual(by_name["B_SETTING"]["plain"], "Help for B_SETTING")
        self.assertEqual(by_name["B_SETTING"]["impact"], bg.FALLBACK_IMPACT)
        self.assertEqual(missing, ["B_SETTING"])
        self.assertEqual(stale, [])

    def test_no_plain_and_no_help_uses_placeholder(self):
        data, missing, _ = bg.build([row("C_SETTING", help="")], {})
        self.assertEqual(
            data["settings"][0]["plain"],
            "No plain explanation yet. See the technical details below.",
        )
        self.assertEqual(missing, ["C_SETTING"])

    def test_example_and_risk_are_passed_through_when_given(self):
        data, _, _ = bg.build([row("A_SETTING"), row("B_SETTING")], {
            "A_SETTING": {"plain": "p", "example": "E", "risk": "R"}})
        by_name = {s["name"]: s for s in data["settings"]}
        self.assertEqual(by_name["A_SETTING"]["example"], "E")
        self.assertEqual(by_name["A_SETTING"]["risk"], "R")
        self.assertNotIn("example", by_name["B_SETTING"])

    def test_stale_explanation_is_reported_not_written(self):
        data, _, stale = bg.build(
            [row("A_SETTING")],
            {"A_SETTING": {"plain": "p"}, "GONE_SETTING": {"plain": "old"}},
        )
        self.assertEqual(stale, ["GONE_SETTING"])
        self.assertEqual([s["name"] for s in data["settings"]], ["A_SETTING"])

    def test_categories_in_first_seen_order_with_icon_and_desc(self):
        rows = [
            row("A", category="capture"),
            row("B", category="match"),
            row("C", category="capture"),
        ]
        data, _, _ = bg.build(rows, {})
        self.assertEqual([c["id"] for c in data["categories"]], ["capture", "match"])
        self.assertEqual(data["categories"][0]["icon"], bg.ICONS["capture"])
        self.assertEqual(data["categories"][0]["desc"], bg.CATEGORY_DESC["capture"])

    def test_unknown_category_fails_loudly(self):
        with self.assertRaises(ValueError):
            bg.build([row("A", category="no_such_category")], {})

    def test_title_acronyms_are_restored(self):
        self.assertEqual(bg.fix_title("UPC a barcode"), "UPC-A barcode")
        self.assertEqual(bg.fix_title("code128 labels"), "Code 128 labels")
        self.assertEqual(bg.fix_title("upcs list"), "UPCs list")

    def test_row_missing_required_key_fails(self):
        bad = row("A")
        del bad["help"]
        path = self.write("rows.json", [bad])
        with self.assertRaises(ValueError):
            bg.load_rows(path)

    def test_duplicate_setting_in_rows_fails(self):
        path = self.write("rows.json", [row("A"), row("A")])
        with self.assertRaises(ValueError):
            bg.load_rows(path)

    def test_same_name_in_two_explanation_files_fails(self):
        explain_dir = os.path.join(self.dir, "out")
        os.makedirs(explain_dir)
        for fname in ("out_01.json", "out_02.json"):
            with open(os.path.join(explain_dir, fname), "w", encoding="utf-8") as f:
                json.dump({"A_SETTING": {"plain": "x"}}, f)
        with self.assertRaises(ValueError):
            bg.load_explanations(explain_dir)

    def test_main_writes_output_and_report(self):
        rows_path = self.write("rows.json", [row("A_SETTING"), row("B_SETTING")])
        explain_dir = os.path.join(self.dir, "out")
        os.makedirs(explain_dir)
        with open(os.path.join(explain_dir, "out_01.json"), "w", encoding="utf-8") as f:
            json.dump({"A_SETTING": {"plain": "p"}}, f)
        out = os.path.join(self.dir, "result", "settings.json")
        report = os.path.join(self.dir, "report.txt")
        with contextlib.redirect_stdout(io.StringIO()):
            code = bg.main(
                [
                    "--rows",
                    rows_path,
                    "--explanations",
                    explain_dir,
                    "--out",
                    out,
                    "--report",
                    report,
                ]
            )
        self.assertEqual(code, 0)
        with open(out, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(len(data["settings"]), 2)
        with open(report, encoding="utf-8") as f:
            self.assertIn("B_SETTING", f.read())


if __name__ == "__main__":
    unittest.main()
