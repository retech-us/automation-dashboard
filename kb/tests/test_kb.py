"""Tests for the copilot knowledge base builder and search. Run: python3 -m unittest discover -s kb/tests"""
import base64
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, os.path.join(HERE, '..', '..'))

import build_kb  # noqa: E402
import kb_search  # noqa: E402

SECRET = 'S3cretPassw0rd-DO-NOT-LEAK'


class HtmlAndChunks(unittest.TestCase):
    def test_html_to_text_keeps_paragraphs_and_drops_scripts(self):
        markup = '<h1>Title</h1><p>First <b>bold</b> line.</p><script>var x=1;</script><p>Second.</p>'
        text = build_kb.html_to_text(markup)
        self.assertIn('Title', text)
        self.assertIn('First bold line.', text)
        self.assertIn('Second.', text)
        self.assertNotIn('var x', text)

    def test_chunk_text_respects_limit_and_has_no_empty_pieces(self):
        long_text = ' '.join(['word%d' % i for i in range(800)])
        pieces = build_kb.chunk_text(long_text + '\n\n' + 'short para', limit=200)
        self.assertTrue(all(0 < len(p) <= 200 for p in pieces), [len(p) for p in pieces])
        self.assertIn('short para', pieces[-1])


class FakeConfluence(BaseHTTPRequestHandler):
    seen_auth = []

    def do_GET(self):
        FakeConfluence.seen_auth.append(self.headers.get('Authorization'))
        if 'start=0' in self.path:
            body = {'results': [page(1, 'Blur rules', 'REB', '<p>Blurry photos are rejected above the threshold.</p>')],
                    '_links': {'next': '/rest/api/content/search?cql=x&start=50'}}
        else:
            body = {'results': [page(2, 'SFTP setup', 'PROD', '<p>Configure the SFTP host.</p>')], '_links': {}}
        data = json.dumps(body).encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def page(pid, title, space, html):
    return {'id': str(pid), 'title': title, 'space': {'key': space},
            'version': {'when': '2026-12-17T10:00:00.000Z'}, 'body': {'view': {'value': html}},
            '_links': {'webui': '/spaces/%s/pages/%d' % (space, pid)}}


class ConfluenceFetch(unittest.TestCase):
    def test_pagination_auth_and_chunk_fields(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), FakeConfluence)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = 'http://127.0.0.1:%d' % server.server_address[1]
        FakeConfluence.seen_auth = []
        chunks, pages = build_kb.fetch_confluence(base, 'svc@example.com', 'TOKEN-VALUE', ['REB', 'PROD'])
        self.assertEqual(pages, 2)
        self.assertEqual({c['title'] for c in chunks}, {'Blur rules', 'SFTP setup'})
        blur = next(c for c in chunks if c['title'] == 'Blur rules')
        self.assertEqual(blur['space'], 'REB')
        self.assertTrue(blur['url'].endswith('/wiki/spaces/REB/pages/1'))
        self.assertIn('Blurry photos are rejected', blur['text'])
        expected = 'Basic ' + base64.b64encode(b'svc@example.com:TOKEN-VALUE').decode('ascii')
        self.assertTrue(all(a == expected for a in FakeConfluence.seen_auth))


# A Django admin stand-in: sign-in form with a CSRF token, then the Constance settings page.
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
<input type="text" name="NOT_IN_GUIDE" value="x">
</form></body></html>"""


def login_page(error):
    return ('<!doctype html><html><body><form method="post" action="/admin/login/">'
            '<input type="hidden" name="csrfmiddlewaretoken" value="%s">'
            '<input type="text" name="username"><input type="password" name="password">'
            '<input type="hidden" name="next" value="/admin/"></form>%s</body></html>') % (LOGIN_TOKEN, error)


class FakeInstance(BaseHTTPRequestHandler):
    USER = 'qa-user'
    PASSWORD = SECRET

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
        if self.path.startswith('/admin/constance/config/'):
            if ('sessionid=' + SESSION) in (self.headers.get('Cookie') or ''):
                return self._send(200, CONSTANCE_PAGE)
            return self._send(302, '', [('Location', '/admin/login/?next=/admin/constance/config/')])
        if self.path.startswith('/admin/login/'):
            return self._send(200, login_page(''))
        self._send(404, 'not found')

    def do_POST(self):
        length = int(self.headers.get('Content-Length') or 0)
        form = urllib.parse.parse_qs(self.rfile.read(length).decode('utf-8'))
        if self.path != '/admin/login/' or form.get('csrfmiddlewaretoken', [''])[0] != LOGIN_TOKEN:
            return self._send(403, 'forbidden')
        if form.get('username', [''])[0] == self.USER and form.get('password', [''])[0] == self.PASSWORD:
            return self._send(302, '', [('Location', '/admin/constance/config/'),
                                        ('Set-Cookie', 'sessionid=%s; Path=/' % SESSION)])
        return self._send(200, login_page('<p>Please enter the correct username and password.</p>'))

    def log_message(self, *a):
        pass


class InstanceSignIn(unittest.TestCase):
    NAMES = {'SHOW_BANNER', 'SHOW_TIPS', 'BLURRY_THRESHOLD_ON_MOBILE', 'WELCOME_TEXT', 'MATCHING_METHOD',
             'SFTP_PASSWORD'}

    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), FakeInstance)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = 'http://127.0.0.1:%d' % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_signs_in_and_reads_current_values_of_known_settings(self):
        values = build_kb.read_instance_values(self.base, 'qa-user', SECRET, self.NAMES)
        self.assertEqual(values, {'SHOW_BANNER': True, 'SHOW_TIPS': False,
                                  'BLURRY_THRESHOLD_ON_MOBILE': '0.8', 'WELCOME_TEXT': 'Hello there',
                                  'MATCHING_METHOD': 'b'})

    def test_password_fields_and_names_outside_the_guide_are_not_stored(self):
        values = build_kb.read_instance_values(self.base, 'qa-user', SECRET, self.NAMES)
        self.assertNotIn('SFTP_PASSWORD', values)
        self.assertNotIn('NOT_IN_GUIDE', values)

    def test_refused_sign_in_is_reported_without_url_or_password(self):
        with self.assertRaises(build_kb.InstanceReadError) as ctx:
            build_kb.read_instance_values(self.base, 'qa-user', 'not-the-password', self.NAMES)
        self.assertEqual(str(ctx.exception), 'sign-in was refused')

    def test_fetch_instance_uses_the_instance_env_and_reports_ok(self):
        env = {'KB_INSTANCE_HARR_URL': self.base, 'KB_INSTANCE_HARR_USER': 'qa-user',
               'KB_INSTANCE_HARR_PASSWORD': SECRET}
        with mock.patch.dict(os.environ, env):
            result = build_kb.fetch_instance('harr', self.NAMES)
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['values']['BLURRY_THRESHOLD_ON_MOBILE'], '0.8')
        self.assertEqual(result['count'], 5)

    def test_failed_instance_read_never_contains_url_or_credentials(self):
        env = {'KB_INSTANCE_HARR_URL': self.base, 'KB_INSTANCE_HARR_USER': 'qa-user',
               'KB_INSTANCE_HARR_PASSWORD': 'nope-' + SECRET}
        with mock.patch.dict(os.environ, env):
            result = build_kb.fetch_instance('harr', self.NAMES)
        text = json.dumps(result)
        self.assertEqual(result['status'], 'error')
        self.assertNotIn(SECRET, text)
        self.assertNotIn('127.0.0.1', text)

    def test_unreachable_instance_reports_the_error_class_only(self):
        env = {'KB_INSTANCE_KRCS_URL': 'http://127.0.0.1:9', 'KB_INSTANCE_KRCS_USER': 'u',
               'KB_INSTANCE_KRCS_PASSWORD': SECRET}
        with mock.patch.dict(os.environ, env):
            result = build_kb.fetch_instance('krcs', self.NAMES)
        self.assertEqual(result['status'], 'error')
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertNotIn('127.0.0.1', json.dumps(result))

    def test_page_without_known_settings_is_an_error(self):
        with self.assertRaises(build_kb.InstanceReadError) as ctx:
            build_kb.read_instance_values(self.base, 'qa-user', SECRET, {'SOMETHING_ELSE'})
        self.assertEqual(str(ctx.exception), 'no Constance settings found on the settings page')

    def test_unconfigured_instance_is_reported_not_read(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            for key in ('KB_INSTANCE_WAKE_URL', 'KB_INSTANCE_WAKE_USER', 'KB_INSTANCE_WAKE_PASSWORD'):
                os.environ.pop(key, None)
            self.assertEqual(build_kb.fetch_instance('wake', self.NAMES), {'status': 'not_configured'})


class FormParsing(unittest.TestCase):
    def test_checkbox_select_textarea_and_password_fields(self):
        parser = build_kb._parse_form(CONSTANCE_PAGE)
        self.assertIs(parser.values['SHOW_BANNER'], True)
        self.assertIs(parser.values['SHOW_TIPS'], False)
        self.assertEqual(parser.values['MATCHING_METHOD'], 'b')
        self.assertEqual(parser.values['WELCOME_TEXT'], 'Hello there')
        self.assertNotIn('SFTP_PASSWORD', parser.values)
        self.assertFalse(parser.has_login_form)
        self.assertEqual(parser.hidden['csrfmiddlewaretoken'], 'page-token')

    def test_login_form_is_recognised(self):
        self.assertTrue(build_kb._parse_form(login_page('')).has_login_form)


class BuildKeepsGoodData(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.settings_path = os.path.join(self.tmp, 'settings.json')
        with open(self.settings_path, 'w', encoding='utf-8') as fh:
            json.dump({'settings': [{'name': 'BLUR_THRESHOLD', 'title': 'Blur threshold', 'default_text': '0.5',
                                     'plain': 'Blur limit.', 'impact': 'Photos rejected.', 'areas': ['Scan'],
                                     'category_title': 'Matching', 'kind': 'number', 'extra': 'dropped'}]}, fh)
        self.out = os.path.join(self.tmp, 'kb', 'kb.json')

    def run_build(self, *extra):
        argv = ['--out', self.out, '--settings', self.settings_path, '--skip-instances'] + list(extra)
        return build_kb.main(argv)

    def test_failed_confluence_keeps_previous_passages_marked_stale(self):
        os.makedirs(os.path.dirname(self.out), exist_ok=True)
        previous = {'chunks': [{'id': 'confluence:1:0', 'title': 'Old page', 'text': 'kept', 'space': 'REB',
                                'url': 'u', 'updated': 'd', 'type': 'confluence'}],
                    'sources': {'confluence': {'status': 'ok', 'refreshed_at': '2026-12-17T02:00:00Z'}},
                    'instances': {}}
        with open(self.out, 'w', encoding='utf-8') as fh:
            json.dump(previous, fh)
        env = {'JIRA_BASE_URL': 'http://127.0.0.1:9', 'JIRA_USER_EMAIL': 'a@b.c', 'JIRA_API_TOKEN': SECRET}
        with mock.patch.dict(os.environ, env), mock.patch.object(build_kb.time, 'sleep', lambda s: None):
            self.assertEqual(self.run_build(), 0)
        with open(self.out, encoding='utf-8') as fh:
            kb = json.load(fh)
        self.assertEqual(kb['sources']['confluence']['status'], 'stale')
        self.assertEqual([c['title'] for c in kb['chunks']], ['Old page'])
        with open(self.out, encoding='utf-8') as fh:
            self.assertNotIn(SECRET, fh.read())
        self.assertEqual(kb['settings'][0]['name'], 'BLUR_THRESHOLD')
        self.assertNotIn('extra', kb['settings'][0])

    def test_failed_instance_keeps_previous_values_marked_stale(self):
        os.makedirs(os.path.dirname(self.out), exist_ok=True)
        previous = {'settings': [], 'chunks': [], 'sources': {},
                    'instances': {'harr': {'status': 'ok', 'refreshed_at': '2026-12-17T02:00:00Z',
                                           'values': {'BLUR_THRESHOLD': 0.8}}}}
        with open(self.out, 'w', encoding='utf-8') as fh:
            json.dump(previous, fh)
        env = {'KB_INSTANCE_HARR_URL': 'http://127.0.0.1:9', 'KB_INSTANCE_HARR_USER': 'u',
               'KB_INSTANCE_HARR_PASSWORD': SECRET}
        with mock.patch.dict(os.environ, env, clear=True):
            argv = ['--out', self.out, '--settings', self.settings_path, '--skip-confluence']
            self.assertEqual(build_kb.main(argv), 0)
        with open(self.out, encoding='utf-8') as fh:
            kb = json.load(fh)
        self.assertEqual(kb['instances']['harr']['status'], 'stale')
        self.assertEqual(kb['instances']['harr']['values'], {'BLUR_THRESHOLD': 0.8})
        self.assertNotIn(SECRET, json.dumps(kb))

    def test_missing_guide_file_keeps_previous_settings(self):
        os.makedirs(os.path.dirname(self.out), exist_ok=True)
        with open(self.out, 'w', encoding='utf-8') as fh:
            json.dump({'settings': [{'name': 'OLD_ONE'}], 'chunks': [], 'instances': {}}, fh)
        os.remove(self.settings_path)
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(self.run_build('--skip-confluence'), 0)
        with open(self.out, encoding='utf-8') as fh:
            kb = json.load(fh)
        self.assertEqual(kb['settings'], [{'name': 'OLD_ONE'}])
        self.assertEqual(kb['sources']['guide']['status'], 'stale')


class SearchAnswers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, 'kb.json')
        self.kb = {
            'built_at': '2026-12-18T02:00:00Z',
            'sources': {'confluence': {'status': 'ok'}},
            'chunks': [
                {'id': 'c1', 'title': 'Blur rules', 'space': 'REB', 'url': 'http://x/1', 'updated': 'd',
                 'text': 'Blurry photos are rejected when the blur score is above the threshold.'},
                {'id': 'c2', 'title': 'SFTP setup', 'space': 'PROD', 'url': 'http://x/2', 'updated': 'd',
                 'text': 'Configure the SFTP host and port before exporting planograms.'},
            ],
            'settings': [
                {'name': 'BLUR_THRESHOLD', 'title': 'Blur threshold', 'category_title': 'Matching',
                 'default_text': '0.5', 'plain': 'Blur limit for photos.', 'impact': 'Photos are rejected.',
                 'areas': ['Scan']},
                {'name': 'SFTP_HOST', 'title': 'SFTP host', 'category_title': 'Export', 'default_text': '',
                 'plain': 'Host for SFTP exports.', 'impact': 'Exports go to this host.', 'areas': []},
            ],
            'instances': {
                'harr': {'status': 'ok', 'refreshed_at': '2026-12-18T02:00:00Z',
                         'values': {'BLUR_THRESHOLD': 0.8}},
                'krcs': {'status': 'not_configured'},
            },
        }
        self.write()

    def write(self):
        with open(self.path, 'w', encoding='utf-8') as fh:
            json.dump(self.kb, fh)
        stamp = os.path.getmtime(self.path) + 1
        os.utime(self.path, (stamp, stamp))

    def test_topic_question_returns_passages_and_settings(self):
        res = kb_search.search(self.path, 'blurry photos')
        self.assertEqual(res['passages'][0]['title'], 'Blur rules')
        self.assertEqual(res['settings'][0]['name'], 'BLUR_THRESHOLD')
        self.assertFalse(res['empty'])

    def test_word_variant_blurry_finds_blur(self):
        res = kb_search.search(self.path, 'blurry')
        names = [s['name'] for s in res['settings']]
        self.assertIn('BLUR_THRESHOLD', names)
        self.assertEqual(res['settings'][0]['matched'], ['blurry'])
        self.assertEqual(res['passages'][0]['title'], 'Blur rules')

    def test_variant_rule_matches_shared_start_only(self):
        self.assertEqual(kb_search._variant('blurry', 'blurry'), 1.0)
        self.assertEqual(kb_search._variant('blurry', 'blur'), kb_search.VARIANT_WEIGHT)
        self.assertEqual(kb_search._variant('blur', 'blurriness'), kb_search.VARIANT_WEIGHT)
        self.assertEqual(kb_search._variant('blurry', 'blurriness'), kb_search.VARIANT_WEIGHT)
        self.assertEqual(kb_search._variant('sftp', 'host'), 0.0)
        self.assertEqual(kb_search._variant('cat', 'car'), 0.0)

    def test_searches_every_category_in_one_question(self):
        res = kb_search.search(self.path, 'blur sftp')
        categories = {s['category'] for s in res['settings']}
        self.assertEqual(categories, {'Matching', 'Export'})

    def test_exact_name_puts_that_setting_first_with_instance_value(self):
        res = kb_search.search(self.path, 'what does BLUR_THRESHOLD do?', 'harr')
        first = res['settings'][0]
        self.assertEqual(first['name'], 'BLUR_THRESHOLD')
        self.assertEqual(first['instance']['value'], '0.8')
        self.assertTrue(first['instance']['changed'])
        self.assertEqual(len([s for s in res['settings'] if s['name'] == 'BLUR_THRESHOLD']), 1)

    def test_setting_not_stored_in_instance_says_so(self):
        res = kb_search.search(self.path, 'SFTP_HOST', 'harr')
        entry = res['settings'][0]['instance']
        self.assertEqual(entry, {'slug': 'harr', 'status': 'ok', 'refreshed_at': '2026-12-18T02:00:00Z',
                                 'stored': False})

    def test_instance_not_configured_is_reported(self):
        res = kb_search.search(self.path, 'blur', 'krcs')
        self.assertEqual(res['instance']['status'], 'not_configured')
        self.assertNotIn('value', res['settings'][0]['instance'])

    def test_nonsense_question_is_empty(self):
        res = kb_search.search(self.path, 'zzqx vbnm')
        self.assertTrue(res['empty'])
        self.assertEqual(res['passages'], [])

    def test_file_change_is_picked_up(self):
        kb_search.search(self.path, 'blurry')
        self.kb['chunks'][0]['text'] = 'Brand new wording about glare.'
        self.kb['chunks'][0]['title'] = 'Glare rules'
        self.write()
        res = kb_search.search(self.path, 'glare')
        self.assertEqual(res['passages'][0]['title'], 'Glare rules')


if __name__ == '__main__':
    unittest.main()
