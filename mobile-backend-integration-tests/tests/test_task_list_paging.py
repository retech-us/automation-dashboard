"""The recent-task list asks for smaller pages and waits longer for each one, so a slow retailer still answers."""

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


class TaskListPagingTests(unittest.TestCase):
    def test_pages_are_small_and_the_wait_per_page_is_longer(self):
        calls = []

        def fake_urlopen(request, context=None, timeout=None):
            calls.append((request.full_url, timeout))
            return _FakeResponse({"results": []})

        handler = runner_server.ReboticsRunnerHandler.__new__(runner_server.ReboticsRunnerHandler)
        runner_server.TASK_LOAD_JOBS.clear()
        with patch.object(runner_server, "TASK_LOAD_START", lambda work: work()), \
             patch.object(runner_server, "signed_in_backend", return_value=("https://albtqa.rebotics.net", "token")), \
             patch.object(runner_server, "intelligent_reset_type_id", return_value="26"), \
             patch.object(runner_server, "cache_lookup", return_value=None), \
             patch.object(runner_server, "cache_store", lambda *a, **k: None), \
             patch.object(runner_server.urllib.request, "urlopen", side_effect=fake_urlopen):
            tasks, error, _note, _loading = handler._fetch_instance_tasks(
                "https://albtqa.rebotics.net", "albtqa", {"from": "2026-12-10", "to": "2026-12-17"}
            )

        self.assertEqual(tasks, [])
        self.assertIsNone(error)
        self.assertEqual(len(calls), 1)
        url, timeout = calls[0]
        self.assertIn("limit=20", url)
        self.assertEqual(timeout, runner_server.TASK_LIST_TIMEOUT_SECONDS)
        self.assertGreater(timeout, 8)

    def test_the_list_still_covers_up_to_two_hundred_tasks(self):
        self.assertEqual(runner_server.TASK_PAGE_SIZE * runner_server.TASK_PAGE_LIMIT, 200)


if __name__ == "__main__":
    unittest.main()
