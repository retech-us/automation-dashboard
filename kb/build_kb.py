#!/usr/bin/env python3
"""Build the dashboard copilot's knowledge base once a day.

Sources:
  * Confluence pages from the chosen spaces (REST search, read-only).
  * Constance settings and their current values for each configured instance.
    The builder signs in to the instance's admin with that instance's username
    and password, the same way a person does, then reads the Constance settings
    page. Nothing is changed on the instance.
  * The Constance guide records (names, explanations, impact).

Output: one JSON file (default /var/lib/automation-dashboard/kb/kb.json). It lives
outside the web root and must never be committed to the repository.

Secrets come only from the environment (or an --env-file that is not in the repo):
  JIRA_BASE_URL, JIRA_USER_EMAIL, JIRA_API_TOKEN       Atlassian account used for Confluence
  KB_INSTANCE_<SLUG>_URL, KB_INSTANCE_<SLUG>_USER,
  KB_INSTANCE_<SLUG>_PASSWORD                          sign-in for one instance, e.g. KB_INSTANCE_HARR_*

A source that fails keeps its previous data, marked "stale", so one outage does
not empty the knowledge base. Error text never includes URLs or credentials.

Python 3.9+ (the EC2 server runs 3.9). Standard library only.
"""
import argparse
import base64
import datetime
import http.cookiejar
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
# Django admin paths on each instance (the Constance settings page is a Django admin page).
LOGIN_PATH = '/admin/login/'
CONSTANCE_PATH = '/admin/constance/config/'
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


# ---------- Constance values per instance (sign in, then read the settings page) ----------

class InstanceReadError(Exception):
    """A sign-in or page problem. Its text is a fixed message: no URL, no credentials."""


class _FormParser(html.parser.HTMLParser):
    """Collect a page's form fields: hidden tokens, current values, and whether a sign-in form is present.

    Password-type fields are never collected as values, so a secret-style setting is not stored.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = {}
        self.values = {}
        self.has_login_form = False
        self._textarea = None
        self._select = None
        self._select_value = None
        self._select_first = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        name = a.get('name') or ''
        if tag == 'input':
            kind = (a.get('type') or 'text').lower()
            if kind == 'password':
                if name == 'password':
                    self.has_login_form = True
                return
            if not name:
                return
            if kind == 'hidden':
                self.hidden[name] = a.get('value') or ''
            elif kind == 'checkbox':
                self.values[name] = 'checked' in a
            elif kind == 'radio':
                if 'checked' in a:
                    self.values[name] = a.get('value') or ''
            elif kind not in ('submit', 'button', 'reset', 'image', 'file'):
                self.values[name] = a.get('value') or ''
        elif tag == 'textarea' and name:
            self._textarea = name
            self.values[name] = ''
        elif tag == 'select' and name:
            self._select = name
            self._select_value = None
            self._select_first = None
        elif tag == 'option' and self._select is not None:
            value = a.get('value') or ''
            if self._select_first is None:
                self._select_first = value
            if 'selected' in a:
                self._select_value = value

    def handle_endtag(self, tag):
        if tag == 'textarea' and self._textarea is not None:
            self.values[self._textarea] = self.values[self._textarea].strip()
            self._textarea = None
        elif tag == 'select' and self._select is not None:
            chosen = self._select_value if self._select_value is not None else (self._select_first or '')
            self.values[self._select] = chosen
            self._select = None

    def handle_data(self, data):
        if self._textarea is not None:
            self.values[self._textarea] += data


def _parse_form(markup):
    parser = _FormParser()
    parser.feed(markup or '')
    return parser


def _request(opener, url, form=None, referer=None):
    headers = {'Accept': 'text/html'}
    if referer:
        headers['Referer'] = referer
    body = urllib.parse.urlencode(form).encode('utf-8') if form is not None else None
    req = urllib.request.Request(url, data=body, headers=headers)
    try:
        with opener.open(req, timeout=HTTP_TIMEOUT) as resp:
            return resp.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as err:
        raise InstanceReadError(f'instance page returned HTTP {err.code}')
    except urllib.error.URLError:
        raise InstanceReadError('instance could not be reached')


def read_instance_values(base_url, username, password, names):
    """Sign in to one instance's admin and return {setting name: current value} for the known names."""
    if not names:
        raise InstanceReadError('the guide has no setting names to look for')
    base = base_url.rstrip('/')
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    login_url = base + LOGIN_PATH
    token = _parse_form(_request(opener, login_url)).hidden.get('csrfmiddlewaretoken')
    if not token:
        raise InstanceReadError('sign-in page has no form token')
    _request(opener, login_url,
             form={'csrfmiddlewaretoken': token, 'username': username, 'password': password,
                   'next': CONSTANCE_PATH},
             referer=login_url)
    page = _parse_form(_request(opener, base + CONSTANCE_PATH))
    if page.has_login_form:
        raise InstanceReadError('sign-in was refused')
    values = {k: v for k, v in page.values.items() if k in names}
    if not values:
        raise InstanceReadError('no Constance settings found on the settings page')
    return values


def fetch_instance(slug, names):
    """Return a result dict for one instance; never includes its URL or credentials."""
    key = slug.upper()
    base = os.environ.get(f'KB_INSTANCE_{key}_URL', '').strip()
    user = os.environ.get(f'KB_INSTANCE_{key}_USER', '').strip()
    password = os.environ.get(f'KB_INSTANCE_{key}_PASSWORD', '')
    if not (base and user and password):
        return {'status': 'not_configured'}
    try:
        values = read_instance_values(base, user, password, names)
    except InstanceReadError as exc:
        return {'status': 'error', 'error': str(exc)}
    except Exception as exc:  # report the class only; messages can echo the URL or credentials
        return {'status': 'error', 'error': f'read failed ({type(exc).__name__})'}
    return {'status': 'ok', 'refreshed_at': utc_now(), 'count': len(values), 'values': values}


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

    # Instances: the setting names come from the guide, so only those are read from each page.
    names = {s['name'] for s in kb['settings'] if s.get('name')}
    prev_instances = previous.get('instances', {})
    for slug in INSTANCES:
        if args.skip_instances:
            if slug in prev_instances:
                kb['instances'][slug] = prev_instances[slug]
            continue
        result = fetch_instance(slug, names)
        if result['status'] == 'error' and slug in prev_instances and prev_instances[slug].get('status') == 'ok':
            result = dict(prev_instances[slug], status='stale', error=result['error'])
        kb['instances'][slug] = result
        detail = f" ({result['error']})" if result.get('error') else ''
        log(f'instance {slug}: {result["status"]}{detail}')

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
    parser.add_argument('--skip-instances', action='store_true', help='do not sign in to any instance')
    parser.add_argument('--dry-run', action='store_true', help='fetch and report, but do not write the file')
    args = parser.parse_args(argv)
    args.spaces = [s.strip() for s in args.spaces.split(',') if s.strip()]
    if args.env_file:
        load_env_file(args.env_file)
    return build(args)


if __name__ == '__main__':
    sys.exit(main())
