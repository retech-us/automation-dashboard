"""Keyword search over the copilot knowledge base written by kb/build_kb.py.

Ranking is field-weighted term matching with inverse document frequency. No language
model is used; the caller shows the matching passages and setting records as they are.
Python 3.9+.
"""
import json
import math
import os
import re
import threading

STOP = {
    'a', 'an', 'the', 'is', 'are', 'was', 'were', 'be', 'what', 'which', 'who', 'how', 'do', 'does', 'did',
    'of', 'to', 'in', 'on', 'for', 'and', 'or', 'my', 'i', 'it', 'its', 'this', 'that', 'with', 'should',
    'when', 'can', 'if', 'at', 'by', 'from', 'me', 'show', 'tell', 'about', 'setting', 'settings', 'value',
    'values', 'default', 'why', 'there', 'any', 'some', 'we', 'our', 'you', 'your', 'not',
}
CHUNK_FIELDS = {'title': 4, 'text': 1}
SETTING_FIELDS = {'title': 4, 'name': 3, 'category_title': 2, 'areas': 2, 'plain': 2, 'impact': 2, 'help': 1}
VARIANT_WEIGHT = 0.6  # a word that shares its start with a query word counts this much (blurry / blur)
MIN_SHARED = 4  # letters the two words must share for a variant match
MAX_PASSAGES = 4
MAX_PASSAGES_PER_PAGE = 2
MAX_SETTINGS = 5
SNIPPET = 320

_lock = threading.Lock()
_cache = {'path': None, 'mtime': None, 'kb': None, 'chunks': None, 'settings': None, 'vocab': None}


def _stem(t):
    return t[:-1] if len(t) > 4 and t.endswith('s') and not t.endswith('ss') else t


def _variant(q, t):
    """1.0 for the same word; VARIANT_WEIGHT when the words share their start (blurry, blur, blurriness)."""
    if q == t:
        return 1.0
    n = min(len(q), len(t))
    p = 0
    while p < n and q[p] == t[p]:
        p += 1
    return VARIANT_WEIGHT if p >= MIN_SHARED and p >= n - 2 else 0.0


def tokens(text):
    if isinstance(text, (list, tuple)):
        text = ' '.join(str(x) for x in text)
    parts = re.split(r'[^a-z0-9]+', str(text or '').lower())
    return [_stem(t) for t in parts if len(t) > 1 and t not in STOP]


def _index(records, fields):
    """Return (docs, df): docs is [(record, {token: weight})], df counts docs per token."""
    docs, df = [], {}
    for rec in records:
        terms = {}
        for field, weight in fields.items():
            for t in tokens(rec.get(field)):
                terms[t] = terms.get(t, 0) + weight
        for t in terms:
            df[t] = df.get(t, 0) + 1
        docs.append((rec, terms))
    return docs, df


def load(path):
    """Read the knowledge base, reusing the parsed index while the file is unchanged."""
    mtime = os.path.getmtime(path)
    with _lock:
        if _cache['path'] == path and _cache['mtime'] == mtime and _cache['kb'] is not None:
            return _cache
        with open(path, encoding='utf-8') as fh:
            kb = json.load(fh)
        chunks = _index(kb.get('chunks', []), CHUNK_FIELDS)
        settings = _index(kb.get('settings', []), SETTING_FIELDS)
        vocab = set(chunks[1]) | set(settings[1])
        _cache.update({'path': path, 'mtime': mtime, 'kb': kb, 'chunks': chunks, 'settings': settings,
                       'vocab': vocab})
        return _cache


# A setting name as it is written in Confluence: upper case, digits and underscores.
NAME_WORD = re.compile(r'\b[A-Z][A-Z0-9_]{2,}\b')
# Names written in lower case with underscores (show_banner) also count; plain lower-case words do not.
NAME_MIXED = re.compile(r'\b[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+\b')
MAX_PAGES_PER_SETTING = 5
# Plain words people use for the short forms the guide's glossary defines (kept to those, no guesses).
SYNONYMS = [
    ('out of stock', ['oos']),
    ('on shelf availability', ['osa']),
    ('ftp', ['sftp']),
    ('fingerprint', ['feature', 'vector']),
]
_index_cache = {'key': None, 'value': None}


def _around(text, word, width=110):
    m = re.search(re.escape(word), text, re.IGNORECASE)
    if not m:
        return ''
    start, end = max(0, m.start() - width), min(len(text), m.end() + width)
    return ('…' if start else '') + ' '.join(text[start:end].split()) + ('…' if end < len(text) else '')


def settings_index(path):
    """Map each setting name to the Confluence pages that write it out in full (exact name, upper case).

    Built once per knowledge-base file; the result is reused until the file changes.
    """
    mtime = os.path.getmtime(path)
    key = (path, mtime)
    if _index_cache['key'] == key:
        return _index_cache['value']
    cache = load(path)
    names = {rec['name'] for rec, _ in cache['settings'][0]}
    pages = {}
    for rec, _ in cache['chunks'][0]:
        text = rec.get('text') or ''
        mentions = set()
        for word in NAME_WORD.findall(text) + NAME_MIXED.findall(text):
            key = word.upper()
            if key in names and (word == key or '_' in key):
                mentions.add((key, word))
        for key, word in sorted(mentions):
            found = pages.setdefault(key, [])
            if len(found) >= MAX_PAGES_PER_SETTING or any(p['url'] == rec.get('url') for p in found):
                continue
            found.append({'title': rec.get('title'), 'space': rec.get('space'), 'url': rec.get('url'),
                          'updated': rec.get('updated'), 'snippet': _around(text, word)})
    value = {'built_at': cache['kb'].get('built_at'), 'sources': cache['kb'].get('sources') or {}, 'pages': pages}
    _index_cache.update({'key': key, 'value': value})
    return value


def _expand(qterms, vocab):
    """Map each query word to {index word: factor} for every index word it matches."""
    return {q: {t: f for t in vocab for f in [_variant(q, t)] if f} for q in qterms}


def _score(docs, df, n_docs, expansion):
    hits = []
    for rec, terms in docs:
        score, matched = 0.0, []
        for q, found in expansion.items():
            best = 0.0
            for t, w in terms.items():
                f = found.get(t)
                if f:
                    best = max(best, w * f * math.log(1 + n_docs / df[t]))
            if best > 0:
                score += best
                matched.append(q)
        if score > 0:
            hits.append((score, rec, matched))
    hits.sort(key=lambda h: (-h[0], h[1].get('id') or h[1].get('name') or ''))
    return hits


def _text(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _instance_entry(kb, slug, name, default_text):
    if not slug:
        return None
    inst = (kb.get('instances') or {}).get(slug)
    if inst is None:
        return {'slug': slug, 'status': 'unknown'}
    info = {'slug': slug, 'status': inst.get('status'), 'refreshed_at': inst.get('refreshed_at')}
    if inst.get('error'):
        info['error'] = inst['error']
    if inst.get('status') not in ('ok', 'stale') or name is None:
        return info
    values = inst.get('values') or {}
    if name not in values:
        info['stored'] = False
        return info
    value = _text(values[name])
    info.update({'stored': True, 'value': value,
                 'changed': value.strip().lower() != str(default_text or '').strip().lower()})
    return info


def _snippet(text):
    s = re.sub(r'\s+', ' ', str(text or '')).strip()
    return s if len(s) <= SNIPPET else s[:SNIPPET - 1].rstrip() + '…'


def _snippet_at(text, words):
    """A window of about SNIPPET characters around the first place one of `words` appears.

    Falls back to the start of the passage when none of the words is in it.
    """
    s = re.sub(r'\s+', ' ', str(text or '')).strip()
    first = None
    for w in words:
        m = re.search(r'\b' + re.escape(w), s, re.IGNORECASE)
        if m and (first is None or m.start() < first):
            first = m.start()
    if first is None:
        return _snippet(s)
    start = max(0, first - 100)
    end = min(len(s), start + SNIPPET)
    return ('…' if start else '') + s[start:end].strip() + ('…' if end < len(s) else '')


def search(path, query, instance=''):
    """Answer one question from the knowledge base file at `path`."""
    query = (query or '').strip()[:500]
    instance = (instance or '').strip()[:40]
    cache = load(path)
    kb = cache['kb']
    settings_docs, settings_df = cache['settings']
    chunk_docs, chunk_df = cache['chunks']
    by_name = {rec['name']: rec for rec, _ in settings_docs}

    exact = None
    for word in query.split():
        candidate = re.sub(r'[^A-Za-z0-9_]', '', word)
        for key in (candidate, candidate.upper()):
            if key and key in by_name:
                exact = by_name[key]
                break
        if exact:
            break

    qterms = list(dict.fromkeys(tokens(query)))
    lowered = query.lower()
    for phrase, terms in SYNONYMS:
        if phrase in lowered:
            qterms.extend(t for t in terms if t not in qterms)
    expansion = _expand(qterms, cache['vocab'])
    # Every setting in the file is searched, whatever its category.
    setting_hits = _score(settings_docs, settings_df, len(settings_docs) or 1, expansion)
    chunk_hits = _score(chunk_docs, chunk_df, len(chunk_docs) or 1, expansion)

    selected = []
    if exact:
        selected.append((None, exact, []))
    for hit in setting_hits:
        if exact and hit[1]['name'] == exact['name']:
            continue
        if len(selected) >= MAX_SETTINGS:
            break
        selected.append(hit)

    settings = []
    for score, rec, matched in selected:
        item = {'name': rec['name'], 'title': rec.get('title'), 'category': rec.get('category_title'),
                'default': rec.get('default_text'), 'explanation': rec.get('plain'),
                'impact': rec.get('impact'), 'matched': matched}
        item['instance'] = _instance_entry(kb, instance, rec['name'], rec.get('default_text'))
        settings.append(item)

    passages = []
    per_page = {}
    for score, rec, matched in chunk_hits:
        if len(passages) >= MAX_PASSAGES:
            break
        url = rec.get('url')
        if per_page.get(url, 0) >= MAX_PASSAGES_PER_PAGE:
            continue  # one long page should not fill every slot
        per_page[url] = per_page.get(url, 0) + 1
        words = {t for q in matched for t in expansion.get(q, {})}
        passages.append({'title': rec.get('title'), 'space': rec.get('space'), 'url': url,
                         'updated': rec.get('updated'), 'snippet': _snippet_at(rec.get('text'), words),
                         'matched': matched})

    sources = kb.get('sources') or {}
    return {
        'query': query,
        'built_at': kb.get('built_at'),
        'sources': sources,
        'instance': _instance_entry(kb, instance, None, None),
        'settings': settings,
        'passages': passages,
        'empty': not settings and not passages,
    }
