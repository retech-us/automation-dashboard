"""Tests for reading an instance's Constance page with a typed username and password.

Run: python3 -m unittest discover -s kb/tests -t kb/tests
"""
import json
import os
import sys
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'mobile-backend-integration-tests'))

from core import constance_live  # noqa: E402

SECRET = 'S3cretPassw0rd-DO-NOT-LEAK'
USER = 'qa-user'
LOGIN_TOKEN = 'token-abc'
SESSION = 'session-xyz'

CONSTANCE_PAGE = """<!doctype html><html><body>
<form id="changelist-form" method="post">
<input type="hidden" name="csrfmiddlewaretoken" value="page-token">
<input type="checkbox" name="SHOW_BANNER" checked>
<input type="checkbox" name="SHOW_TIPS">
<input type="text" name="BLURRY_THRESHOLD_ON_MOBILE" value="0.8">
<textarea name="WELCOME_TEXT">
  Hello there
</textarea>
<select name="MATCHING_METHOD"><option value="a">Fast</option><option value="b" selected>Exact</option></select>
<input type="password" name="SFTP_PASSWORD" value="hunter2">
<input type="text" name="NEW_SETTING_NOT_IN_GUIDE" value="x">
<input type="text" name="SOME_API_KEY" value="abc">
</form></body></html>"""


def login_page(error=''):
    return ('<!doctype html><html><body><form method="post" action="/admin/login/">'
            '<input type="hidden" name="csrfmiddlewaretoken" value="%s">'
            '<input type="text" name="username"><input type="password" name="password">'
            '<input type="hidden" name="next" value="/admin/"></form>%s</body></html>') % (LOGIN_TOKEN, error)


class FakeAdmin(BaseHTTPRequestHandler):
    """A Django admin stand-in: sign-in form with a CSRF token, then the Constance settings page."""
    mode = 'ok'  # 'ok', 'no_constance', 'no_login_form', 'login_redirect', 'needs_code'
    session_valid = True  # False: the signed-in cookie is no longer accepted

    def _send(self, code, body, headers=()):
        data = body.encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        for key, value in headers:
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == '/home/':
            return self._send(200, '<html>home page</html>')
        if self.path.startswith('/admin/constance/config/'):
            if FakeAdmin.mode == 'no_constance':
                return self._send(404, 'not found')
            if FakeAdmin.session_valid and ('sessionid=' + SESSION) in (self.headers.get('Cookie') or ''):
                return self._send(200, CONSTANCE_PAGE)
            return self._send(302, '', [('Location', '/admin/login/?next=/admin/constance/config/')])
        if self.path.startswith('/admin/login/'):
            if FakeAdmin.mode == 'no_login_form':
                return self._send(200, '<html>no form here</html>')
            if FakeAdmin.mode == 'login_redirect':
                return self._send(302, '', [('Location', '/home/')])
            return self._send(200, login_page())
        self._send(404, 'not found')

    def do_POST(self):
        length = int(self.headers.get('Content-Length') or 0)
        form = urllib.parse.parse_qs(self.rfile.read(length).decode('utf-8'))
        if self.path != '/admin/login/' or form.get('csrfmiddlewaretoken', [''])[0] != LOGIN_TOKEN:
            return self._send(403, 'forbidden')
        code_ok = FakeAdmin.mode != 'needs_code' or form.get('verification_code', [''])[0] == '123456'
        if code_ok and form.get('username', [''])[0] == USER and form.get('password', [''])[0] == SECRET:
            return self._send(302, '', [('Location', '/admin/constance/config/'),
                                        ('Set-Cookie', 'sessionid=%s; Path=/' % SESSION)])
        return self._send(200, login_page('<p>Please enter the correct username and password.</p>'))

    def log_message(self, *a):
        pass


class ReadConstanceValues(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), FakeAdmin)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = 'http://127.0.0.1:%d' % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        FakeAdmin.mode = 'ok'
        FakeAdmin.session_valid = True
        constance_live._SESSIONS.clear()

    def test_signs_in_and_returns_current_values_including_new_settings(self):
        result = constance_live.read_constance_values(self.base, USER, SECRET)
        self.assertEqual(result['status'], 'ok')
        values = result['values']
        self.assertIs(values['SHOW_BANNER'], True)
        self.assertIs(values['SHOW_TIPS'], False)
        self.assertEqual(values['BLURRY_THRESHOLD_ON_MOBILE'], '0.8')
        self.assertEqual(values['WELCOME_TEXT'], 'Hello there')
        self.assertEqual(values['MATCHING_METHOD'], 'b')
        # A setting the guide does not list yet is still returned, so the guide can point it out.
        self.assertEqual(values['NEW_SETTING_NOT_IN_GUIDE'], 'x')
        self.assertEqual(result['count'], len(values))

    def test_password_fields_and_secret_looking_names_are_not_returned(self):
        values = constance_live.read_constance_values(self.base, USER, SECRET)['values']
        self.assertNotIn('SFTP_PASSWORD', values)
        self.assertNotIn('SOME_API_KEY', values)

    def test_refused_sign_in_is_reported_without_password_or_url(self):
        with self.assertRaises(constance_live.ReadError) as ctx:
            constance_live.read_constance_values(self.base, USER, 'wrong-' + SECRET)
        self.assertEqual(ctx.exception.status, 'sign_in_refused')
        text = ctx.exception.message + ctx.exception.status
        self.assertNotIn(SECRET, text)
        self.assertNotIn('127.0.0.1', text)

    def test_instance_without_constance_page_is_reported(self):
        FakeAdmin.mode = 'no_constance'
        with self.assertRaises(constance_live.ReadError) as ctx:
            constance_live.read_constance_values(self.base, USER, SECRET)
        self.assertEqual(ctx.exception.status, 'not_available')

    def test_instance_without_sign_in_form_is_reported(self):
        FakeAdmin.mode = 'no_login_form'
        with self.assertRaises(constance_live.ReadError) as ctx:
            constance_live.read_constance_values(self.base, USER, SECRET)
        self.assertEqual(ctx.exception.status, 'not_available')

    def test_sign_in_page_that_redirects_away_is_explained(self):
        FakeAdmin.mode = 'login_redirect'
        with self.assertRaises(constance_live.ReadError) as ctx:
            constance_live.read_constance_values(self.base, USER, SECRET)
        self.assertEqual(ctx.exception.status, 'not_available')
        self.assertIn('another page', ctx.exception.message)
        self.assertNotIn('127.0.0.1', ctx.exception.message)

    def test_verification_code_is_sent_when_given(self):
        FakeAdmin.mode = 'needs_code'
        with self.assertRaises(constance_live.ReadError) as ctx:
            constance_live.read_constance_values(self.base, USER, SECRET)
        self.assertEqual(ctx.exception.status, 'sign_in_refused')
        result = constance_live.read_constance_values(self.base, USER, SECRET, verification_code='123456')
        self.assertEqual(result['status'], 'ok')

    def test_signed_in_session_is_reused_without_the_password(self):
        constance_live.read_constance_values(self.base, USER, SECRET)
        result = constance_live.read_cached_values(self.base)
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['values']['BLURRY_THRESHOLD_ON_MOBILE'], '0.8')
        self.assertNotIn(SECRET, repr(constance_live._SESSIONS))

    def test_no_session_means_sign_in_is_needed(self):
        with self.assertRaises(constance_live.ReadError) as ctx:
            constance_live.read_cached_values(self.base)
        self.assertEqual(ctx.exception.status, 'sign_in_needed')

    def test_session_that_instance_ended_is_dropped(self):
        constance_live.read_constance_values(self.base, USER, SECRET)
        FakeAdmin.session_valid = False
        with self.assertRaises(constance_live.ReadError) as ctx:
            constance_live.read_cached_values(self.base)
        self.assertEqual(ctx.exception.status, 'sign_in_needed')
        self.assertNotIn(self.base, constance_live._SESSIONS)

    def test_forget_session_ends_the_sign_in(self):
        constance_live.read_constance_values(self.base, USER, SECRET)
        self.assertTrue(constance_live.forget_session(self.base))
        self.assertFalse(constance_live.forget_session(self.base))
        with self.assertRaises(constance_live.ReadError) as ctx:
            constance_live.read_cached_values(self.base)
        self.assertEqual(ctx.exception.status, 'sign_in_needed')

    def test_expired_session_is_not_used(self):
        constance_live.read_constance_values(self.base, USER, SECRET)
        constance_live._SESSIONS[self.base]['expires'] = 0
        with self.assertRaises(constance_live.ReadError) as ctx:
            constance_live.read_cached_values(self.base)
        self.assertEqual(ctx.exception.status, 'sign_in_needed')

    def test_unreachable_instance_error_does_not_echo_url_or_password(self):
        with self.assertRaises(constance_live.ReadError) as ctx:
            constance_live.read_constance_values('http://127.0.0.1:9', USER, SECRET)
        self.assertEqual(ctx.exception.status, 'error')
        text = json.dumps({'message': ctx.exception.message})
        self.assertNotIn('127.0.0.1', text)
        self.assertNotIn(SECRET, text)


class FormParsing(unittest.TestCase):
    def test_field_types(self):
        parser = constance_live._parse(CONSTANCE_PAGE)
        self.assertIs(parser.values['SHOW_BANNER'], True)
        self.assertEqual(parser.values['MATCHING_METHOD'], 'b')
        self.assertFalse(parser.has_login_form)
        self.assertTrue(constance_live._parse(login_page()).has_login_form)


if __name__ == '__main__':
    unittest.main()
