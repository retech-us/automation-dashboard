"""Intelligent Reset task-type discovery for instances without a hard-coded type id."""

import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR.parents[1]))
sys.path.insert(0, str(TESTS_DIR.parents[0]))
import runner_server  # noqa: E402

BASE = "https://stgalbt.rebotics.net"


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _payload(rows):
    return _Response(json.dumps({"results": rows}).encode("utf-8"))


def _http_error(code):
    return urllib.error.HTTPError(BASE, code, "error", None, None)


class DiscoverIrTypeIdTests(unittest.TestCase):
    def setUp(self):
        runner_server.IR_TYPE_ID_CACHE.clear()
        runner_server.IR_TYPE_NAMES_SEEN.clear()
        self.addCleanup(runner_server.IR_TYPE_ID_CACHE.clear)
        self.addCleanup(runner_server.IR_TYPE_NAMES_SEEN.clear)

    def test_finds_the_type_and_caches_it_per_host(self):
        rows = [{"id": 44, "name": "Intelligent Reset"}, {"id": 2, "name": "Audit"}]
        with patch("runner_server.urllib.request.urlopen", return_value=_payload(rows)) as opened:
            self.assertEqual(runner_server.discover_ir_type_id(BASE, "tok"), "44")
            self.assertEqual(runner_server.discover_ir_type_id(BASE, "tok"), "44")
        self.assertEqual(opened.call_count, 1)

    def test_falls_back_to_the_task_types_endpoint(self):
        rows = [{"id": 9, "name": "Intelligent Reset"}]
        with patch(
            "runner_server.urllib.request.urlopen",
            side_effect=[_http_error(404), _payload(rows)],
        ) as opened:
            self.assertEqual(runner_server.discover_ir_type_id(BASE, "tok"), "9")
        self.assertEqual(opened.call_count, 2)
        self.assertIn("/api/v1/task-types/", opened.call_args_list[1].args[0].full_url)

    def test_failed_reads_are_not_cached(self):
        with patch(
            "runner_server.urllib.request.urlopen",
            side_effect=[_http_error(401), _http_error(401)],
        ):
            self.assertIsNone(runner_server.discover_ir_type_id(BASE, "bad"))
        self.assertNotIn(BASE, runner_server.IR_TYPE_ID_CACHE)

        with patch("runner_server.urllib.request.urlopen", return_value=_payload([{"id": 9, "name": "Intelligent Reset"}])):
            self.assertEqual(runner_server.discover_ir_type_id(BASE, "good"), "9")

    def test_no_reset_type_is_cached_and_its_names_are_kept_for_the_message(self):
        rows = [{"id": 2, "name": "Audit"}, {"id": 5, "name": "Planogram Reset"}]
        with patch("runner_server.urllib.request.urlopen", return_value=_payload(rows)) as opened:
            self.assertIsNone(runner_server.discover_ir_type_id(BASE, "tok"))
            self.assertIsNone(runner_server.discover_ir_type_id(BASE, "tok"))
        self.assertEqual(opened.call_count, 1)
        self.assertEqual(runner_server.IR_TYPE_NAMES_SEEN[BASE], ["Audit", "Planogram Reset"])

    def test_an_empty_list_is_not_cached(self):
        with patch("runner_server.urllib.request.urlopen", return_value=_payload([])):
            self.assertIsNone(runner_server.discover_ir_type_id(BASE, "tok"))
        self.assertNotIn(BASE, runner_server.IR_TYPE_ID_CACHE)


if __name__ == "__main__":
    unittest.main()
