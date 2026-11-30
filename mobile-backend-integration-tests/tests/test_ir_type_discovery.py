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

BASE = "https://qktp.rebotics.net"


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _payload(rows):
    return _Response(json.dumps({"results": rows}).encode("utf-8"))


class DiscoverIrTypeIdTests(unittest.TestCase):
    def setUp(self):
        runner_server.IR_TYPE_ID_CACHE.clear()
        self.addCleanup(runner_server.IR_TYPE_ID_CACHE.clear)

    def test_finds_the_type_and_caches_it_per_host(self):
        rows = [{"id": 44, "name": "Intelligent Reset"}, {"id": 2, "name": "Audit"}]
        with patch("runner_server.urllib.request.urlopen", return_value=_payload(rows)) as opened:
            self.assertEqual(runner_server.discover_ir_type_id(BASE, "tok"), "44")
            self.assertEqual(runner_server.discover_ir_type_id(BASE, "tok"), "44")
        self.assertEqual(opened.call_count, 1)

    def test_a_failed_lookup_is_not_cached(self):
        failing = urllib.error.HTTPError(BASE, 401, "Unauthorized", None, None)
        with patch("runner_server.urllib.request.urlopen", side_effect=failing):
            self.assertIsNone(runner_server.discover_ir_type_id(BASE, "bad"))
        self.assertNotIn(BASE, runner_server.IR_TYPE_ID_CACHE)

        with patch("runner_server.urllib.request.urlopen", return_value=_payload([{"id": 9, "name": "Intelligent Reset"}])):
            self.assertEqual(runner_server.discover_ir_type_id(BASE, "good"), "9")

    def test_a_host_with_no_reset_type_is_cached_as_none(self):
        with patch("runner_server.urllib.request.urlopen", return_value=_payload([{"id": 2, "name": "Audit"}])) as opened:
            self.assertIsNone(runner_server.discover_ir_type_id(BASE, "tok"))
            self.assertIsNone(runner_server.discover_ir_type_id(BASE, "tok"))
        self.assertEqual(opened.call_count, 1)


if __name__ == "__main__":
    unittest.main()
