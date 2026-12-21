"""Tests for the copilot knowledge base builder and search. Run: python3 -m unittest discover -s kb/tests"""
import base64
import json
import os
import sys
import tempfile
import threading
import time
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


SPACE_IDS = {'REB': '10', 'PROD': '20'}


def reply(handler, body):
    data = json.dumps(body).encode('utf-8')
    handler.send_response(200)
    handler.send_header('Content-Type', 'application/json')
    handler.send_header('Content-Length', str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


def v2_page(pid, title, space_id, storage):
    """One page as the v2 pages API returns it (body in storage format)."""
    return {'id': str(pid), 'title': title, 'spaceId': space_id, 'status': 'current',
            'version': {'number': 1, 'createdAt': '2026-12-17T10:00:00.000Z'},
            'body': {'storage': {'value': storage}},
            '_links': {'webui': '/spaces/%s/pages/%d' % ('REB' if space_id == '10' else 'PROD', pid)}}


class FakeConfluence(BaseHTTPRequestHandler):
    seen_auth = []

    def do_GET(self):
        FakeConfluence.seen_auth.append(self.headers.get('Authorization'))
        path = self.path
        if path.startswith('/wiki/api/v2/spaces'):
            return reply(self, {'results': [{'id': i, 'key': k} for k, i in SPACE_IDS.items()], '_links': {}})
        if 'space-id=10' in path and 'cursor=next' not in path:
            body = {'results': [v2_page(1, 'Blur rules', '10',
                                        '<p>Blurry photos are rejected above the threshold.</p>')],
                    '_links': {'next': '/wiki/api/v2/pages?space-id=10&cursor=next'}}
        elif 'cursor=next' in path:
            body = {'results': [v2_page(4, 'Blur tuning', '10', '<p>Tune it with <code>CDATA</code>.</p>')],
                    '_links': {}}
        else:
            body = {'results': [v2_page(2, 'SFTP setup', '20', '<p>Configure the SFTP host.</p>')], '_links': {}}
        reply(self, body)

    def log_message(self, *a):
        pass


class ConfluenceFetch(unittest.TestCase):
    def test_pagination_auth_and_chunk_fields(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), FakeConfluence)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = 'http://127.0.0.1:%d' % server.server_address[1]
        FakeConfluence.seen_auth = []
        chunks, pages = build_kb.fetch_confluence(base, 'svc@example.com', 'TOKEN-VALUE', ['REB', 'PROD'])
        self.assertEqual(pages, 3)
        self.assertEqual({c['title'] for c in chunks}, {'Blur rules', 'Blur tuning', 'SFTP setup'})
        blur = next(c for c in chunks if c['title'] == 'Blur rules')
        self.assertEqual(blur['space'], 'REB')
        self.assertEqual(blur['updated'], '2026-12-17T10:00:00.000Z')
        self.assertTrue(blur['url'].endswith('/wiki/spaces/REB/pages/1'))
        self.assertIn('Blurry photos are rejected', blur['text'])
        tuning = next(c for c in chunks if c['title'] == 'Blur tuning')
        self.assertIn('Tune it with CDATA.', tuning['text'])
        expected = 'Basic ' + base64.b64encode(b'svc@example.com:TOKEN-VALUE').decode('ascii')
        self.assertTrue(all(a == expected for a in FakeConfluence.seen_auth))


class SlowFirstRequest(BaseHTTPRequestHandler):
    """The first request stalls longer than the client waits; later requests answer at once."""
    stalls_left = 1

    def do_GET(self):
        if SlowFirstRequest.stalls_left:
            SlowFirstRequest.stalls_left -= 1
            time.sleep(1.5)
            return
        if self.path.startswith('/wiki/api/v2/spaces'):
            return reply(self, {'results': [{'id': '10', 'key': 'REB'}], '_links': {}})
        reply(self, {'results': [v2_page(3, 'Slow page', '10', '<p>Answered after a retry.</p>')], '_links': {}})

    def log_message(self, *a):
        pass


class SettingsIndex(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, 'kb.json')
        kb = {
            'built_at': '2026-12-18T02:00:00Z',
            'settings': [
                {'name': 'BLURRY_THRESHOLD_ON_MOBILE', 'title': 'Blurry threshold on mobile', 'plain': 'Blur limit.'},
                {'name': 'SHOW_BANNER', 'title': 'Show banner', 'plain': 'Banner switch.'},
            ],
            'chunks': [
                {'id': 'confluence:1:0', 'type': 'confluence', 'title': 'Blur settings', 'space': 'REB',
                 'url': 'https://x.example/wiki/spaces/REB/pages/1', 'updated': '2026-12-17',
                 'text': 'Set BLURRY_THRESHOLD_ON_MOBILE to 0.8. Photos above it are rejected. UNKNOWN_THING is not a setting.'},
                {'id': 'confluence:1:1', 'type': 'confluence', 'title': 'Blur settings', 'space': 'REB',
                 'url': 'https://x.example/wiki/spaces/REB/pages/1', 'updated': '2026-12-17',
                 'text': 'Second part of the same page mentions BLURRY_THRESHOLD_ON_MOBILE again.'},
                {'id': 'confluence:2:0', 'type': 'confluence', 'title': 'Banner', 'space': 'PROD',
                 'url': 'https://x.example/wiki/spaces/PROD/pages/2', 'updated': '2026-12-10',
                 'text': 'The store banner is controlled by SHOW_BANNER. blurry_threshold_on_mobile in lower case is not a name.'},
            ],
        }
        with open(self.path, 'w', encoding='utf-8') as fh:
            json.dump(kb, fh)

    def test_names_map_to_the_pages_that_write_them_out(self):
        index = kb_search.settings_index(self.path)
        self.assertEqual(index['built_at'], '2026-12-18T02:00:00Z')
        pages = index['pages']
        self.assertEqual([p['title'] for p in pages['BLURRY_THRESHOLD_ON_MOBILE']], ['Blur settings', 'Banner'])
        self.assertEqual([p['title'] for p in pages['SHOW_BANNER']], ['Banner'])

    def test_a_page_listed_once_with_a_snippet_around_the_name(self):
        pages = kb_search.settings_index(self.path)['pages']
        blur = pages['BLURRY_THRESHOLD_ON_MOBILE']
        self.assertEqual(len(blur), 2)
        self.assertEqual(blur[0]['url'], 'https://x.example/wiki/spaces/REB/pages/1')
        self.assertIn('BLURRY_THRESHOLD_ON_MOBILE to 0.8', blur[0]['snippet'])
        self.assertEqual(blur[0]['space'], 'REB')

    def test_plain_words_are_ignored_and_lower_case_names_count(self):
        pages = kb_search.settings_index(self.path)['pages']
        self.assertNotIn('UNKNOWN_THING', pages)
        # The Banner page writes the name in lower case with underscores, which still counts.
        self.assertEqual([p['title'] for p in pages['BLURRY_THRESHOLD_ON_MOBILE']], ['Blur settings', 'Banner'])


class ConfluenceTimeoutRetry(unittest.TestCase):
    def test_a_stalled_request_is_retried_and_the_build_continues(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), SlowFirstRequest)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        SlowFirstRequest.stalls_left = 1
        base = 'http://127.0.0.1:%d' % server.server_address[1]
        with mock.patch.object(build_kb, 'HTTP_TIMEOUT', 0.5), mock.patch.object(build_kb.time, 'sleep'):
            chunks, pages = build_kb.fetch_confluence(base, 'svc@example.com', 'TOKEN-VALUE', ['REB'])
        self.assertEqual(pages, 1)
        self.assertEqual(chunks[0]['title'], 'Slow page')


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
        argv = ['--out', self.out, '--settings', self.settings_path] + list(extra)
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

    def test_one_long_page_cannot_fill_every_passage_slot(self):
        long_page = [{'id': 'L%d' % i, 'title': 'Long page', 'space': 'REB', 'url': 'http://x/long', 'updated': 'd',
                      'text': 'Blurry photos section %d describes the blur check.' % i} for i in range(6)]
        self.kb['chunks'] = long_page + [
            {'id': 'other', 'title': 'Other page', 'space': 'REB', 'url': 'http://x/other', 'updated': 'd',
             'text': 'A short note about blurry photos.'}]
        self.write()
        res = kb_search.search(self.path, 'blurry photos')
        titles = [p['title'] for p in res['passages']]
        self.assertLessEqual(titles.count('Long page'), kb_search.MAX_PASSAGES_PER_PAGE)
        self.assertIn('Other page', titles)

    def test_plain_word_for_a_glossary_term_finds_it(self):
        self.kb['chunks'] = [{'id': 'F', 'title': 'Matching', 'space': 'REB', 'url': 'http://x/f', 'updated': 'd',
                              'text': 'Each product has a feature vector stored for recognition.'}]
        self.write()
        res = kb_search.search(self.path, 'what is a fingerprint')
        self.assertEqual(res['passages'][0]['title'], 'Matching')

    def test_snippet_is_centred_on_the_matched_word(self):
        filler = 'Filler sentence about nothing in particular. ' * 12
        self.kb['chunks'] = [{'id': 'S', 'title': 'Snippet page', 'space': 'REB', 'url': 'http://x/s', 'updated': 'd',
                              'text': filler + 'Blurry photos are rejected above the threshold. ' + filler}]
        self.write()
        snippet = kb_search.search(self.path, 'blurry photos')['passages'][0]['snippet']
        self.assertIn('Blurry photos are rejected', snippet)

    def test_file_change_is_picked_up(self):
        kb_search.search(self.path, 'blurry')
        self.kb['chunks'][0]['text'] = 'Brand new wording about glare.'
        self.kb['chunks'][0]['title'] = 'Glare rules'
        self.write()
        res = kb_search.search(self.path, 'glare')
        self.assertEqual(res['passages'][0]['title'], 'Glare rules')


if __name__ == '__main__':
    unittest.main()
