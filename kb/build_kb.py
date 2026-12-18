#!/usr/bin/env python3
"""Build the dashboard copilot's knowledge base once a day.

Sources:
  * Confluence pages from the chosen spaces (REST search, read-only).
  * Constance settings and their current values for each configured instance,
    read from that instance's PostgreSQL database (read-only role).
  * The Constance guide records (names, explanations, impact).

Output: one JSON file (default /var/lib/automation-dashboard/kb/kb.json). It lives
outside the web root and must never be committed to the repository.

Secrets come only from the environment (or an --env-file that is not in the repo):
  JIRA_BASE_URL, JIRA_USER_EMAIL, JIRA_API_TOKEN   Atlassian account used for Confluence
  KB_DB_<SLUG>   PostgreSQL URL for one instance, e.g. KB_DB_HARR (read-only role)

A source that fails keeps its previous data, marked "stale", so one outage does
not empty the knowledge base. Error text never includes URLs or credentials.

Python 3.9+ (the EC2 server runs 3.9). psycopg2 is needed only for instance reads.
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
# Same slugs as the dashboard's Intelligent Reset instance picker (custom excluded).
INSTANCES = ['harr', 'krcs', 'albt', 'albtqa', 'stgsams', 'schn', 'stgalbt', 'qktp', 'qktpdev',
             'epsilon', 'prgm', 'prge', 'wake']
CONSTANCE_PREFIX = 'constance:rebotics_management:'
CHUNK_CHARS = 1200
MAX_PAGES = 2000
HTTP_TIMEOUT = 30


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
        except urllib.error.URLError:
            if attempt < 3:
                time.sleep(2 ** attempt)
                continue
            raise RuntimeError('Confluence could not be reached')
    raise RuntimeError('Confluence request failed')


def fetch_confluence(base_url, email, token, spaces, max_pages=MAX_PAGES):
    """Return (chunks, page_count). Each chunk has id, title, space, url, updated, text."""
    base = base_url.rstrip('/')
    auth = 'Basic ' + base64.b64encode(f'{email}:{token}'.encode('utf-8')).decode('ascii')
    space_list = ', '.join('"%s"' % s for s in spaces)
    cql = f'type = page AND space in ({space_list})'
    query = urllib.parse.urlencode({'cql': cql, 'limit': 50, 'start': 0,
                                    'expand': 'space,version,body.view'})
    url = f'{base}/wiki/rest/api/content/search?{query}'
    chunks, pages = [], 0
    while url and pages < max_pages:
        data = _confluence_get(url, auth)
        for item in data.get('results', []):
            pages += 1
            body = ((item.get('body') or {}).get('view') or {}).get('value', '')
            text = html_to_text(body)
            if not text:
                continue
            page_url = base + '/wiki' + ((item.get('_links') or {}).get('webui') or '')
            space = (item.get('space') or {}).get('key', '')
            updated = ((item.get('version') or {}).get('when') or '')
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
        url = (base + '/wiki' + nxt) if nxt else None
    return chunks, pages


# ---------- Constance values per instance ----------

def read_instance_values(db_url):
    """Return (values, non_json_count) for one instance, read-only."""
    import psycopg2  # imported here so the other sources run without it
    conn = psycopg2.connect(db_url, connect_timeout=10,
                            options='-c default_transaction_read_only=on -c statement_timeout=30000')
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT key, value FROM constance_config WHERE substr(key, 1, %s) = %s',
                        (len(CONSTANCE_PREFIX), CONSTANCE_PREFIX))
            rows = cur.fetchall()
    finally:
        conn.close()
    values, non_json = {}, 0
    for key, raw in rows:
        name = key[len(CONSTANCE_PREFIX):]
        text = raw if isinstance(raw, str) else (raw.decode('utf-8', 'replace') if isinstance(raw, bytes) else str(raw))
        try:
            values[name] = json.loads(text)
        except ValueError:
            values[name] = text
            non_json += 1
    return values, non_json


def fetch_instance(slug):
    """Return a result dict for one instance; never includes the connection string."""
    env_name = 'KB_DB_' + slug.upper()
    url = os.environ.get(env_name, '').strip()
    if not url:
        return {'status': 'not_configured'}
    try:
        values, non_json = read_instance_values(url)
    except ImportError:
        return {'status': 'error', 'error': 'psycopg2 is not installed on this runner'}
    except Exception as exc:  # report the class only; messages can echo connection details
        return {'status': 'error', 'error': f'database read failed ({type(exc).__name__})'}
    return {'status': 'ok', 'refreshed_at': utc_now(), 'count': len(values),
            'non_json_values': non_json, 'values': values}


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

    # Instances
    prev_instances = previous.get('instances', {})
    for slug in INSTANCES:
        if args.skip_db:
            if slug in prev_instances:
                kb['instances'][slug] = prev_instances[slug]
            continue
        result = fetch_instance(slug)
        if result['status'] == 'error' and slug in prev_instances and prev_instances[slug].get('status') == 'ok':
            result = dict(prev_instances[slug], status='stale', error=result['error'])
        kb['instances'][slug] = result
        log(f'instance {slug}: {result["status"]}')

    if args.dry_run:
        log('dry run: not writing the file')
        return 0
    write_atomic(args.out, kb)
    log(f'wrote {args.out}')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--out', default=os.environ.get('KB_PATH', DEFAULT_OUT))
    parser.add_argument('--settings', default=os.environ.get('CONSTANCE_SETTINGS_PATH', DEFAULT_SETTINGS))
    parser.add_argument('--spaces', default=','.join(DEFAULT_SPACES), help='comma-separated Confluence space keys')
    parser.add_argument('--env-file', help='KEY=VALUE file with the secrets (keep it outside the repo)')
    parser.add_argument('--skip-confluence', action='store_true')
    parser.add_argument('--skip-db', action='store_true')
    parser.add_argument('--dry-run', action='store_true', help='fetch and report, but do not write the file')
    args = parser.parse_args(argv)
    args.spaces = [s.strip() for s in args.spaces.split(',') if s.strip()]
    if args.env_file:
        load_env_file(args.env_file)
    return build(args)


if __name__ == '__main__':
    sys.exit(main())
