"""Tests for the copilot knowledge base builder and search. Run: python3 -m unittest discover -s kb/tests"""
import base64
import json
import os
import sys
import tempfile
import threading
import types
import unittest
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


class FakeCursor:
    def __init__(self, rows, log):
        self.rows, self.log = rows, log

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params):
        self.log.append((sql, params))

    def fetchall(self):
        return self.rows


class FakeConn:
    def __init__(self, rows, log):
        self.rows, self.log = rows, log
        self.closed = False

    def cursor(self):
        return FakeCursor(self.rows, self.log)

    def close(self):
        self.closed = True


class InstanceReads(unittest.TestCase):
    def fake_psycopg2(self, rows, log, connect_kwargs):
        def connect(url, **kwargs):
            connect_kwargs.update(kwargs)
            return FakeConn(rows, log)
        return types.SimpleNamespace(connect=connect)

    def test_reads_prefixed_rows_read_only_and_decodes_json(self):
        prefix = build_kb.CONSTANCE_PREFIX
        rows = [(prefix + 'BLUR_THRESHOLD', '0.8'), (prefix + 'SHOW_BANNER', 'true'),
                (prefix + 'LABEL', 'plain text')]
        log, kwargs = [], {}
        with mock.patch.dict(sys.modules, {'psycopg2': self.fake_psycopg2(rows, log, kwargs)}):
            values, non_json = build_kb.read_instance_values('postgresql://ro:x@h/db')
        self.assertEqual(values, {'BLUR_THRESHOLD': 0.8, 'SHOW_BANNER': True, 'LABEL': 'plain text'})
        self.assertEqual(non_json, 1)
        self.assertIn('default_transaction_read_only=on', kwargs['options'])
        self.assertEqual(log[0][1], (len(prefix), prefix))

    def test_instance_error_never_contains_the_connection_string(self):
        def connect(url, **kwargs):
            raise RuntimeError('could not connect to ' + url)
        fake = types.SimpleNamespace(connect=connect)
        with mock.patch.dict(os.environ, {'KB_DB_HARR': 'postgresql://ro:%s@db.example/x' % SECRET}), \
                mock.patch.dict(sys.modules, {'psycopg2': fake}):
            result = build_kb.fetch_instance('harr')
        self.assertEqual(result['status'], 'error')
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertIn('RuntimeError', result['error'])

    def test_unconfigured_instance_is_reported_not_read(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('KB_DB_KRCS', None)
            self.assertEqual(build_kb.fetch_instance('krcs'), {'status': 'not_configured'})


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
        argv = ['--out', self.out, '--settings', self.settings_path, '--skip-db'] + list(extra)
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
