"""Tests for reading live Constance values with an instance token. Run: python3 -m unittest discover -s kb/tests"""
import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'mobile-backend-integration-tests'))

from core import constance_live  # noqa: E402

TOKEN = 'token-from-other-tab-login'


class FakeInstance(BaseHTTPRequestHandler):
    """Answers like the instance endpoint: 200 for the right token, otherwise 401 (or 403 for a non-superuser)."""
    mode = 'ok'

    def do_GET(self):
        if self.path != '/api/v1/constance/values/':
            return self._send(404, {'detail': 'Not found.'})
        auth = self.headers.get('Authorization') or ''
        if auth != 'Token ' + TOKEN:
            return self._send(401, {'detail': 'Invalid token.'})
        if FakeInstance.mode == 'forbidden':
            return self._send(403, {'detail': 'You do not have permission.'})
        if FakeInstance.mode == 'garbage':
            return self._send(200, ['not', 'a', 'dict'])
        self._send(200, {'count': 2, 'values': {'SHOW_BANNER': True, 'BLURRY_THRESHOLD_ON_MOBILE': '0.8'}})

    def _send(self, code, body):
        data = json.dumps(body).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


class LiveValues(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), FakeInstance)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = 'http://127.0.0.1:%d' % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        FakeInstance.mode = 'ok'

    def test_signed_in_token_returns_current_values(self):
        result = constance_live.fetch_live_values(self.base, TOKEN)
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['values']['SHOW_BANNER'], True)
        self.assertEqual(result['values']['BLURRY_THRESHOLD_ON_MOBILE'], '0.8')
        self.assertEqual(result['count'], 2)
        self.assertTrue(result['fetched_at'].endswith('Z'))

    def test_refused_token_is_reported_so_it_can_be_forgotten(self):
        result = constance_live.fetch_live_values(self.base, 'expired-token')
        self.assertEqual(result['status'], 'not_signed_in')
        self.assertTrue(result['token_rejected'])
        self.assertNotIn('expired-token', json.dumps(result))

    def test_non_superuser_is_told_why_and_token_is_kept(self):
        FakeInstance.mode = 'forbidden'
        result = constance_live.fetch_live_values(self.base, TOKEN)
        self.assertEqual(result['status'], 'forbidden')
        self.assertNotIn('token_rejected', result)

    def test_instance_without_the_endpoint_is_reported(self):
        original = constance_live.VALUES_PATH
        self.addCleanup(setattr, constance_live, 'VALUES_PATH', original)
        constance_live.VALUES_PATH = '/api/v1/does-not-exist/'
        result = constance_live.fetch_live_values(self.base, TOKEN)
        self.assertEqual(result['status'], 'not_available')

    def test_unexpected_answer_is_an_error(self):
        FakeInstance.mode = 'garbage'
        result = constance_live.fetch_live_values(self.base, TOKEN)
        self.assertEqual(result['status'], 'error')

    def test_unreachable_instance_error_does_not_echo_the_url(self):
        result = constance_live.fetch_live_values('http://127.0.0.1:9', TOKEN, timeout=2)
        self.assertEqual(result['status'], 'error')
        self.assertNotIn('127.0.0.1', json.dumps(result))
        self.assertNotIn(TOKEN, json.dumps(result))


if __name__ == '__main__':
    unittest.main()
