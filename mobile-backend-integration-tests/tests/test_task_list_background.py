"""The recent-task list shows tasks as each page arrives and keeps reading in the background."""

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import runner_server


class _FakeResponse:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self._body


def _rows(first_id, count):
    return {"results": [{"id": first_id + n} for n in range(count)]}


def _normalize(payload, instance):
    return [{"task_id": str(row["id"]), "status": "completed"} for row in payload["results"]]


class TaskListBackgroundTests(unittest.TestCase):
    def setUp(self):
        runner_server.TASK_LOAD_JOBS.clear()
        self.handler = runner_server.ReboticsRunnerHandler.__new__(runner_server.ReboticsRunnerHandler)
        self.range_info = {"from": "2026-12-15", "to": "2026-12-17"}

    def _fetch(self):
        return self.handler._fetch_instance_tasks(
            "https://albtqa.rebotics.net", "albtqa", self.range_info
        )

    def test_tasks_are_visible_while_later_pages_are_still_loading(self):
        seen_while_loading = []
        pages = [_rows(1, runner_server.TASK_PAGE_SIZE), _rows(100, 3)]

        calls = []

        def fake_urlopen(request, context=None, timeout=None):
            calls.append(request.full_url)
            if len(calls) == 2:
                # Page one has arrived and page two is still in flight: a page poll sees the partial list.
                seen_while_loading.append(self._fetch())
            return _FakeResponse(pages.pop(0))

        with patch.object(runner_server, "TASK_LOAD_START", lambda work: work()), \
             patch.object(runner_server, "signed_in_backend", return_value=("https://albtqa.rebotics.net", "token")), \
             patch.object(runner_server, "intelligent_reset_type_id", return_value="35"), \
             patch.object(runner_server, "cache_lookup", return_value=None), \
             patch.object(runner_server, "cache_store", lambda *a, **k: None), \
             patch.object(runner_server, "normalize_instance_tasks", _normalize), \
             patch.object(runner_server.urllib.request, "urlopen", side_effect=fake_urlopen):
            final = self._fetch()

        self.assertEqual(len(seen_while_loading), 1)
        partial_tasks, partial_message, _host, partial_loading = seen_while_loading[0]
        self.assertTrue(partial_loading)
        self.assertIsNone(partial_message)
        self.assertEqual(len(partial_tasks), runner_server.TASK_PAGE_SIZE)

        tasks, message, _host, loading = final
        self.assertFalse(loading)
        self.assertIsNone(message)
        self.assertEqual(len(tasks), runner_server.TASK_PAGE_SIZE + 3)
        self.assertNotIn(("https://albtqa.rebotics.net", "albtqa"), runner_server.TASK_LOAD_JOBS)

    def test_a_failed_read_is_started_again_on_the_next_request(self):
        outcomes = [Exception("The read operation timed out"), _rows(1, 2)]
        calls = []

        def fake_urlopen(request, context=None, timeout=None):
            calls.append(request.full_url)
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return _FakeResponse(outcome)

        with patch.object(runner_server, "TASK_LOAD_START", lambda work: work()), \
             patch.object(runner_server, "signed_in_backend", return_value=("https://albtqa.rebotics.net", "token")), \
             patch.object(runner_server, "intelligent_reset_type_id", return_value="35"), \
             patch.object(runner_server, "cache_lookup", return_value=None), \
             patch.object(runner_server, "cache_store", lambda *a, **k: None), \
             patch.object(runner_server, "normalize_instance_tasks", _normalize), \
             patch.object(runner_server.urllib.request, "urlopen", side_effect=fake_urlopen):
            tasks, message, _host, loading = self._fetch()
            self.assertFalse(loading)
            self.assertEqual(tasks, [])
            self.assertIn("Could not read tasks", message)

            tasks, message, _host, loading = self._fetch()

        self.assertEqual(len(calls), 2)
        self.assertFalse(loading)
        self.assertIsNone(message)
        self.assertEqual([task["task_id"] for task in tasks], ["1", "2"])


    def test_a_poll_reports_a_failed_read_and_a_load_click_retries_it(self):
        outcomes = [Exception("The read operation timed out"), _rows(1, 2)]
        calls = []

        def fake_urlopen(request, context=None, timeout=None):
            calls.append(request.full_url)
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return _FakeResponse(outcome)

        with patch.object(runner_server, "TASK_LOAD_START", lambda work: work()), \
             patch.object(runner_server, "signed_in_backend", return_value=("https://albtqa.rebotics.net", "token")), \
             patch.object(runner_server, "intelligent_reset_type_id", return_value="35"), \
             patch.object(runner_server, "cache_lookup", return_value=None), \
             patch.object(runner_server, "cache_store", lambda *a, **k: None), \
             patch.object(runner_server, "normalize_instance_tasks", _normalize), \
             patch.object(runner_server.urllib.request, "urlopen", side_effect=fake_urlopen):
            self._fetch()  # the Load click starts the read, which fails

            _tasks, message, _host, loading = self.handler._fetch_instance_tasks(
                "https://albtqa.rebotics.net", "albtqa", self.range_info, poll=True
            )
            self.assertEqual(len(calls), 1)
            self.assertFalse(loading)
            self.assertIn("Could not read tasks", message)

            tasks, message, _host, loading = self._fetch()  # a Load click retries it

        self.assertEqual(len(calls), 2)
        self.assertFalse(loading)
        self.assertEqual([task["task_id"] for task in tasks], ["1", "2"])


if __name__ == "__main__":
    unittest.main()
