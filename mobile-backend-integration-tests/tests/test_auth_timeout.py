"""Sign-in must wait long enough for slow instances and say which call timed out."""

import socket
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR.parents[1]))
sys.path.insert(0, str(TESTS_DIR.parents[0]))
import runner_server  # noqa: E402


class IsTimeoutErrorTests(unittest.TestCase):
    def test_recognises_plain_and_wrapped_timeouts(self):
        self.assertTrue(runner_server.is_timeout_error(socket.timeout("The read operation timed out")))
        self.assertTrue(runner_server.is_timeout_error(TimeoutError()))
        self.assertTrue(runner_server.is_timeout_error(urllib.error.URLError(socket.timeout("x"))))
        self.assertTrue(runner_server.is_timeout_error(Exception("The read operation timed out")))

    def test_other_errors_are_not_timeouts(self):
        self.assertFalse(runner_server.is_timeout_error(ValueError("bad password")))


class LoginTimeoutTests(unittest.TestCase):
    def test_login_waits_longer_than_ten_seconds(self):
        self.assertGreaterEqual(runner_server.AUTH_LOGIN_TIMEOUT_S, 30)
        self.assertGreaterEqual(runner_server.AUTH_ME_TIMEOUT_S, 20)

    def test_login_uses_the_longer_timeout(self):
        with patch("runner_server.urllib.request.urlopen", side_effect=socket.timeout("The read operation timed out")) as opened:
            with self.assertRaises(ValueError):
                runner_server.get_auth_token("stgalbt", "someone", "secret")
        self.assertEqual(opened.call_args.kwargs["timeout"], runner_server.AUTH_LOGIN_TIMEOUT_S)

    def test_a_login_timeout_names_the_endpoint_and_the_wait(self):
        with patch("runner_server.urllib.request.urlopen", side_effect=socket.timeout("The read operation timed out")):
            with self.assertRaises(ValueError) as caught:
                runner_server.get_auth_token("stgalbt", "someone", "secret")
        message = str(caught.exception)
        self.assertIn("stgalbt.rebotics.net", message)
        self.assertIn("/api/v1/2fa/verify/", message)
        self.assertIn(f"{runner_server.AUTH_LOGIN_TIMEOUT_S}s", message)

    def test_a_wrong_password_is_still_reported_as_such(self):
        error = urllib.error.HTTPError("https://x", 400, "Bad Request", None, None)
        with patch("runner_server.urllib.request.urlopen", side_effect=error):
            with self.assertRaises(ValueError) as caught:
                runner_server.get_auth_token("stgalbt", "someone", "secret")
        self.assertIn("HTTP Error 400", str(caught.exception))
        self.assertNotIn("did not answer", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
