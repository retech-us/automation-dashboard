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
RANGE = {"from": "2026-11-01", "to": "2026-11-30"}


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _payload(rows):
    return _Response(json.dumps({"results": rows}).encode("utf-8"))


def _http_error(code):
    return urllib.error.HTTPError(BASE, code, "error", None, None)


def _task(task_id, type_id, type_name):
    return {"id": task_id, "task_date": "2026-11-20", "status": "completed", "type": {"id": type_id, "name": type_name}}


class _Reset(unittest.TestCase):
    def setUp(self):
        for store in (runner_server.IR_TYPE_ID_CACHE, runner_server.IR_TYPE_NAMES_SEEN, runner_server.IR_TYPE_ERRORS):
            store.clear()
            self.addCleanup(store.clear)


class DiscoverIrTypeIdTests(_Reset):
    def test_finds_the_type_and_caches_it_per_host(self):
        rows = [{"id": 44, "name": "Intelligent Reset"}, {"id": 2, "name": "Audit"}]
        with patch("runner_server.urllib.request.urlopen", return_value=_payload(rows)) as opened:
            self.assertEqual(runner_server.discover_ir_type_id(BASE, "tok"), "44")
            self.assertEqual(runner_server.discover_ir_type_id(BASE, "tok"), "44")
        self.assertEqual(opened.call_count, 1)

    def test_understands_a_list_that_calls_the_name_title(self):
        rows = [{"id": 9, "title": "Intelligent Reset"}, {"id": 2, "title": "Audit"}]
        with patch("runner_server.urllib.request.urlopen", return_value=_payload(rows)):
            self.assertEqual(runner_server.discover_ir_type_id(BASE, "tok"), "9")

    def test_falls_back_to_the_task_types_endpoint(self):
        rows = [{"id": 9, "name": "Intelligent Reset"}]
        with patch(
            "runner_server.urllib.request.urlopen",
            side_effect=[_http_error(404), _payload(rows)],
        ) as opened:
            self.assertEqual(runner_server.discover_ir_type_id(BASE, "tok"), "9")
        self.assertEqual(opened.call_count, 2)
        self.assertIn("/api/v1/task-types/", opened.call_args_list[1].args[0].full_url)

    def test_failed_reads_are_not_cached_and_say_why(self):
        with patch(
            "runner_server.urllib.request.urlopen",
            side_effect=[_http_error(403), _http_error(404)],
        ):
            self.assertIsNone(runner_server.discover_ir_type_id(BASE, "bad"))
        self.assertNotIn(BASE, runner_server.IR_TYPE_ID_CACHE)
        self.assertEqual(runner_server.IR_TYPE_ERRORS[BASE], "tasks/types HTTP 403; task-types HTTP 404")

        with patch("runner_server.urllib.request.urlopen", return_value=_payload([{"id": 9, "name": "Intelligent Reset"}])):
            self.assertEqual(runner_server.discover_ir_type_id(BASE, "good"), "9")
        self.assertNotIn(BASE, runner_server.IR_TYPE_ERRORS)

    def test_no_reset_type_is_cached_and_its_names_are_kept_for_the_message(self):
        rows = [{"id": 2, "name": "Audit"}, {"id": 5, "name": "Planogram Reset"}]
        with patch("runner_server.urllib.request.urlopen", return_value=_payload(rows)) as opened:
            self.assertIsNone(runner_server.discover_ir_type_id(BASE, "tok"))
            self.assertIsNone(runner_server.discover_ir_type_id(BASE, "tok"))
        self.assertEqual(opened.call_count, 1)
        self.assertEqual(runner_server.IR_TYPE_NAMES_SEEN[BASE], ["Audit", "Planogram Reset"])

    def test_rows_without_a_name_are_reported_with_their_field_names(self):
        rows = [{"id": 2, "code": "x"}]
        with patch("runner_server.urllib.request.urlopen", side_effect=lambda *a, **k: _payload(rows)):
            self.assertIsNone(runner_server.discover_ir_type_id(BASE, "tok"))
        self.assertNotIn(BASE, runner_server.IR_TYPE_ID_CACHE)
        self.assertIn("returned no named types (fields: code, id)", runner_server.IR_TYPE_ERRORS[BASE])


class DiscoverFromTasksTests(_Reset):
    def test_learns_the_type_from_the_instances_own_tasks(self):
        tasks = [_task(1, 7, "Audit"), _task(2, 52, "Intelligent Reset"), _task(3, 52, "Intelligent Reset")]
        with patch("runner_server.urllib.request.urlopen", return_value=_payload(tasks)) as opened:
            found = runner_server.discover_ir_type_id_from_tasks(BASE, "tok", "stgalbt", RANGE)
        self.assertEqual(found, "52")
        self.assertEqual(runner_server.IR_TYPE_ID_CACHE[BASE], "52")
        url = opened.call_args.args[0].full_url
        self.assertIn("task_date_after=2026-11-01", url)
        self.assertNotIn("type=", url)

    def test_reports_the_types_it_saw_when_none_is_intelligent_reset(self):
        tasks = [_task(1, 7, "Audit"), _task(2, 8, "Planogram Reset")]
        with patch("runner_server.urllib.request.urlopen", return_value=_payload(tasks)):
            self.assertIsNone(runner_server.discover_ir_type_id_from_tasks(BASE, "tok", "stgalbt", RANGE))
        self.assertEqual(runner_server.IR_TYPE_NAMES_SEEN[BASE], ["Audit", "Planogram Reset"])
        self.assertNotIn(BASE, runner_server.IR_TYPE_ID_CACHE)

    def test_keeps_a_fuller_list_read_from_the_type_endpoint(self):
        runner_server.IR_TYPE_NAMES_SEEN[BASE] = ["Audit", "Planogram Reset", "Other"]
        with patch("runner_server.urllib.request.urlopen", return_value=_payload([_task(1, 7, "Audit")])):
            runner_server.discover_ir_type_id_from_tasks(BASE, "tok", "stgalbt", RANGE)
        self.assertEqual(runner_server.IR_TYPE_NAMES_SEEN[BASE], ["Audit", "Planogram Reset", "Other"])

    def test_an_unreadable_tasks_list_adds_to_the_reason(self):
        runner_server.IR_TYPE_ERRORS[BASE] = "tasks/types HTTP 404"
        with patch("runner_server.urllib.request.urlopen", side_effect=_http_error(500)):
            self.assertIsNone(runner_server.discover_ir_type_id_from_tasks(BASE, "tok", "stgalbt", RANGE))
        self.assertEqual(runner_server.IR_TYPE_ERRORS[BASE], "tasks/types HTTP 404; tasks list HTTP 500")

    def test_no_tasks_in_the_range_is_explained(self):
        with patch("runner_server.urllib.request.urlopen", return_value=_payload([])):
            self.assertIsNone(runner_server.discover_ir_type_id_from_tasks(BASE, "tok", "stgalbt", RANGE))
        self.assertIn("no tasks with a named type in this date range", runner_server.IR_TYPE_ERRORS[BASE])


if __name__ == "__main__":
    unittest.main()
