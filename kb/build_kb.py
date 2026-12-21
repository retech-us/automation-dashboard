#!/usr/bin/env python3
"""Build the dashboard copilot's knowledge base once a day.

Sources:
  * Confluence pages from the chosen spaces (REST search, read-only).
  * The Constance guide records (names, explanations, impact).

Instance values are not stored here. The copilot reads them live, per question, with the
token the user signed in with on the Intelligent Reset tab (see core/constance_live.py).

Output: one JSON file (default /var/lib/automation-dashboard/kb/kb.json). It lives
outside the web root and must never be committed to the repository.

Secrets come only from the environment (or an --env-file that is not in the repo):
  JIRA_BASE_URL, JIRA_USER_EMAIL, JIRA_API_TOKEN   Atlassian account used for Confluence

A source that fails keeps its previous data, marked "stale", so one outage does
not empty the knowledge base. Error text never includes URLs or credentials.

Python 3.9+ (the EC2 server runs 3.9). Standard library only.
"""
import argparse
import base64
import datetime
import html.parser
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_OUT = '/var/lib/automation-dashboard/kb/kb.json'
DEFAULT_SETTINGS = '/var/lib/automation-dashboard/constance-settings.json'
DEFAULT_SPACES = ['REB', 'REB2', 'REB3', 'PROD', 'SE', 'RN', 'RTM', 'RCS']
CHUNK_CHARS = 1200
MAX_PAGES = 5000
# Confluence can be slow on some pages: wait longer, and fetch fewer pages per request.
HTTP_TIMEOUT = 90
PAGE_SIZE = 25


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def log(msg):
    print(msg, file=sys.stderr)


# ---------- configuration ----------

def load_env_file(path):
    """Read KEY=VALUE lines into os.environ without echoing them."""
    with open(path, encoding='utf-8') as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, value = line.split('=', 1)
            key = key.strip()
            if key.startswith('export '):
                key = key[len('export '):].strip()
            os.environ.setdefault(key, value.strip().strip('"').strip("'"))


# ---------- Confluence ----------

class _TextExtractor(html.parser.HTMLParser):
    BLOCK = {'p', 'div', 'li', 'tr', 'br', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'table', 'pre', 'section'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'):
            self.skip += 1
        elif tag in self.BLOCK:
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if tag in ('script', 'style') and self.skip:
            self.skip -= 1
        elif tag in self.BLOCK:
            self.parts.append('\n')

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def html_to_text(markup):
    parser = _TextExtractor()
    parser.feed(markup or '')
    text = ''.join(parser.parts)
    lines = [re.sub(r'[ \t\r\f\v]+', ' ', ln).strip() for ln in text.split('\n')]
    out, blank = [], False
    for ln in lines:
        if not ln:
            if not blank and out:
                out.append('')
            blank = True
        else:
            out.append(ln)
            blank = False
    return '\n'.join(out).strip()


def chunk_text(text, limit=CHUNK_CHARS):
    """Split text into pieces of about `limit` characters, on line or word breaks."""
    chunks, current = [], ''
    for para in text.split('\n'):
        para = para.strip()
        if not para:
            continue
        while len(para) > limit:
            cut = para.rfind(' ', 0, limit)
            cut = cut if cut > limit // 2 else limit
            if current:
                chunks.append(current)
                current = ''
            chunks.append(para[:cut].strip())
            para = para[cut:].strip()
        if len(current) + len(para) + 1 > limit and current:
            chunks.append(current)
            current = para
        else:
            current = (current + '\n' + para) if current else para
    if current:
        chunks.append(current)
    return chunks


def _confluence_get(url, auth_header):
    req = urllib.request.Request(url, headers={'Authorization': auth_header, 'Accept': 'application/json'})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
                return json.loads(resp.read().decode('utf-8'))
        except urllib.error.HTTPError as err:
            if err.code == 429 and attempt < 3:
                time.sleep(int(err.headers.get('Retry-After', '5') or 5))
                continue
            raise RuntimeError(f'Confluence returned HTTP {err.code}')
        except OSError:  # URLError, and socket timeouts while the body is read
            if attempt < 3:
                time.sleep(2 ** attempt)
                continue
            raise RuntimeError('Confluence could not be reached')
    raise RuntimeError('Confluence request failed')


def _confluence_space_ids(base, auth, spaces):
    """Map each space's numeric id to its key, for the spaces we were asked for."""
    query = urllib.parse.urlencode({'keys': ','.join(spaces), 'limit': 50})
    data = _confluence_get(f'{base}/wiki/api/v2/spaces?{query}', auth)
    found = {s['id']: s['key'] for s in data.get('results', []) if s.get('id') and s.get('key')}
    missing = set(spaces) - set(found.values())
    if missing:
        log('Confluence spaces not found: ' + ', '.join(sorted(missing)))
    return found


def fetch_confluence(base_url, email, token, spaces, max_pages=MAX_PAGES):
    """Return (chunks, page_count). Each chunk has id, title, space, url, updated, text.

    Reads the v2 pages API one space at a time. The older v1 search slowed to minutes
    per request on deep result pages and timed out during the EC2 build.
    """
    base = base_url.rstrip('/')
    auth = 'Basic ' + base64.b64encode(f'{email}:{token}'.encode('utf-8')).decode('ascii')
    chunks, pages = [], 0
    for space_id, space in _confluence_space_ids(base, auth, spaces).items():
        query = urllib.parse.urlencode({'space-id': space_id, 'limit': PAGE_SIZE, 'body-format': 'storage'})
        url = f'{base}/wiki/api/v2/pages?{query}'
        while url and pages < max_pages:
            data = _confluence_get(url, auth)
            for item in data.get('results', []):
                pages += 1
                body = (((item.get('body') or {}).get('storage') or {}).get('value') or '')
                # Code macros keep their text inside CDATA sections; keep the text, drop the markers.
                text = html_to_text(body.replace('<![CDATA[', '').replace(']]>', ''))
                if not text:
                    continue
                page_url = base + '/wiki' + ((item.get('_links') or {}).get('webui') or '')
                updated = (item.get('version') or {}).get('createdAt') or ''
                for i, piece in enumerate(chunk_text(text)):
                    chunks.append({
                        'id': f"confluence:{item.get('id')}:{i}",
                        'type': 'confluence',
                        'title': item.get('title', ''),
                        'space': space,
                        'url': page_url,
                        'updated': updated,
                        'text': piece,
                    })
                if pages >= max_pages:
                    break
            nxt = (data.get('_links') or {}).get('next')
            url = (base + nxt) if nxt else None
    return chunks, pages


# ---------- assembly ----------

def load_settings(path):
    with open(path, encoding='utf-8') as fh:
        data = json.load(fh)
    keep = ('name', 'title', 'category_title', 'default_text', 'plain', 'impact', 'help', 'areas', 'kind')
    return [{k: s.get(k) for k in keep} for s in data.get('settings', [])]


def load_previous(path):
    try:
        with open(path, encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def write_atomic(path, payload):
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(payload, fh, ensure_ascii=False)
    os.replace(tmp, path)


def build(args):
    previous = load_previous(args.out)
    kb = {'built_at': utc_now(), 'sources': {}, 'chunks': [], 'settings': [], 'instances': {}}

    # Guide records
    try:
        kb['settings'] = load_settings(args.settings)
        kb['sources']['guide'] = {'status': 'ok', 'settings': len(kb['settings'])}
    except (OSError, ValueError) as exc:
        kb['settings'] = previous.get('settings', [])
        kb['sources']['guide'] = {'status': 'stale', 'error': f'guide file unreadable ({type(exc).__name__})'}

    # Confluence
    if args.skip_confluence:
        kb['chunks'] = previous.get('chunks', [])
        kb['sources']['confluence'] = dict(previous.get('sources', {}).get('confluence', {}), status='skipped')
    else:
        email = os.environ.get('JIRA_USER_EMAIL', '')
        token = os.environ.get('JIRA_API_TOKEN', '')
        base = os.environ.get('JIRA_BASE_URL', '')
        try:
            if not (email and token and base):
                raise RuntimeError('Atlassian settings are missing from the environment')
            chunks, pages = fetch_confluence(base, email, token, args.spaces)
            kb['chunks'] = chunks
            kb['sources']['confluence'] = {'status': 'ok', 'refreshed_at': utc_now(),
                                           'spaces': args.spaces, 'pages': pages, 'chunks': len(chunks)}
            log(f'confluence: {pages} pages, {len(chunks)} passages')
        except Exception as exc:
            kb['chunks'] = previous.get('chunks', [])
            kb['sources']['confluence'] = {'status': 'stale', 'error': str(exc)[:200],
                                           'refreshed_at': previous.get('sources', {}).get('confluence', {}).get('refreshed_at')}
            log(f'confluence: failed, kept previous data ({exc})')

    if args.dry_run:
        log('dry run: not writing the file')
        return 0
    write_atomic(args.out, kb)
    log(f'wrote {args.out}')
    # Stale data is still written, but the run fails so the systemd timer reports it (see automation-kb-failed).
    stale = sorted(name for name, src in kb['sources'].items() if src.get('status') == 'stale')
    if stale:
        log('stale sources: ' + ', '.join(stale))
        return 1
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--out', default=os.environ.get('KB_PATH', DEFAULT_OUT))
    parser.add_argument('--settings', default=os.environ.get('CONSTANCE_SETTINGS_PATH', DEFAULT_SETTINGS))
    parser.add_argument('--spaces', default=','.join(DEFAULT_SPACES), help='comma-separated Confluence space keys')
    parser.add_argument('--env-file', help='KEY=VALUE file with the secrets (keep it outside the repo)')
    parser.add_argument('--skip-confluence', action='store_true')
    parser.add_argument('--dry-run', action='store_true', help='fetch and report, but do not write the file')
    args = parser.parse_args(argv)
    args.spaces = [s.strip() for s in args.spaces.split(',') if s.strip()]
    if args.env_file:
        load_env_file(args.env_file)
    return build(args)


if __name__ == '__main__':
    sys.exit(main())
