"""The Intelligent Reset task list defaults to the last 3 days, so the backend has fewer tasks to read."""

import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mobile-backend-integration-tests"))
from core.ir_history import resolve_range  # noqa: E402

TODAY = date(2026, 12, 17)


class DefaultRangeTests(unittest.TestCase):
    def test_no_range_means_the_last_three_days(self):
        window = resolve_range(None, today=TODAY)
        self.assertEqual((window["from"], window["to"]), ("2026-12-15", "2026-12-17"))
        self.assertEqual(window["preset"], "3d")

    def test_seven_days_is_still_available(self):
        window = resolve_range("7d", today=TODAY)
        self.assertEqual(window["from"], "2026-12-11")

    def test_the_page_selects_three_days_and_still_offers_seven(self):
        index_html = (ROOT / "index.html").read_text(encoding="utf-8")
        picker = index_html[index_html.index('id="ir-range-picker"'):]
        picker = picker[:picker.index("</select>")]
        self.assertIn('<option value="3d" selected>Last 3 days</option>', picker)
        self.assertIn('<option value="7d">Last 7 days</option>', picker)
        self.assertNotIn('value="7d" selected', picker)


if __name__ == "__main__":
    unittest.main()
