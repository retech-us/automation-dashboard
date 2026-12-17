"""The task list says whether a sign-in is needed, so a slow read is not shown as an auth problem."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import runner_server


class IrHistoryAuthFlagTests(unittest.TestCase):
    def _history(self, remote_error, signed_token):
        handler = runner_server.ReboticsRunnerHandler.__new__(runner_server.ReboticsRunnerHandler)
        with patch.object(runner_server, "signed_in_backend", return_value=("https://albtqa.rebotics.net", signed_token)), \
             patch.object(runner_server.ReboticsRunnerHandler, "_fetch_instance_tasks", return_value=([], remote_error, None, False)), \
             patch.object(runner_server, "load_history", return_value=[]):
            return handler._handle_ir_history({"instance": ["albtqa"], "range": ["7d"]})

    def test_a_timed_out_read_with_a_valid_sign_in_is_not_an_auth_problem(self):
        report = self._history("albtqa stopped responding partway through", "token-abc")
        self.assertEqual(report["status"], "success")
        self.assertFalse(report["auth_required"])
        self.assertIn("stopped responding", report["remote_error"])

    def test_no_sign_in_needs_auth(self):
        report = self._history("Not signed in to albtqa. Enter your albtqa username and password", None)
        self.assertTrue(report["auth_required"])

    def test_an_expired_sign_in_needs_auth(self):
        report = self._history("Your saved sign-in for albtqa has expired.", None)
        self.assertTrue(report["auth_required"])

    def test_no_error_and_a_sign_in_needs_no_auth(self):
        report = self._history(None, "token-abc")
        self.assertFalse(report["auth_required"])
        self.assertIsNone(report["remote_error"])


if __name__ == "__main__":
    unittest.main()
