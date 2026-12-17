"""The recent-task list asks the backend for the window with the names the backend filters on."""

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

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


class TaskListDateFilterTests(unittest.TestCase):
    def test_the_window_is_sent_as_from_date_and_to_date(self):
        calls = []

        def fake_urlopen(request, context=None, timeout=None):
            calls.append(request.full_url)
            return _FakeResponse({"results": []})

        handler = runner_server.ReboticsRunnerHandler.__new__(runner_server.ReboticsRunnerHandler)
        runner_server.TASK_LOAD_JOBS.clear()
        with patch.object(runner_server, "TASK_LOAD_START", lambda work: work()), \
             patch.object(runner_server, "signed_in_backend", return_value=("https://albtqa.rebotics.net", "token")), \
             patch.object(runner_server, "intelligent_reset_type_id", return_value="35"), \
             patch.object(runner_server, "cache_lookup", return_value=None), \
             patch.object(runner_server, "cache_store", lambda *a, **k: None), \
             patch.object(runner_server.urllib.request, "urlopen", side_effect=fake_urlopen):
            handler._fetch_instance_tasks(
                "https://albtqa.rebotics.net", "albtqa", {"from": "2026-12-14", "to": "2026-12-17"}
            )

        self.assertEqual(len(calls), 1)
        query = parse_qs(urlsplit(calls[0]).query)
        self.assertEqual(query["from_date"], ["2026-12-14"])
        self.assertEqual(query["to_date"], ["2026-12-17"])
        self.assertNotIn("task_date_after", query)
        self.assertNotIn("task_date_before", query)


if __name__ == "__main__":
    unittest.main()
