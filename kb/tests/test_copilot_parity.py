"""The copilot ranks in two places: kb_search.py (runner) and constance-copilot.js (browser fallback).

They must keep the same stop words, field weights and word-variant rule, or the same question can
get different answers depending on which copy runs. This test reads both and compares them.
Run: python3 -m unittest discover -s kb/tests
"""
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..'))

import kb_search  # noqa: E402

JS = os.path.join(HERE, '..', '..', 'assets', 'js', 'constance-copilot.js')


def _js_source():
    with open(JS, encoding='utf-8') as fh:
        return fh.read()


def _js_stop_words(src):
    block = re.search(r'const STOP = new Set\(\[(.*?)\]\);', src, re.S).group(1)
    return set(re.findall(r"'([^']+)'", block))


def _js_fields(src):
    block = re.search(r'const FIELDS = \{(.*?)\};', src, re.S).group(1)
    return {k: int(v) for k, v in re.findall(r'(\w+):\s*(\d+)', block)}


def _js_synonyms(src):
    block = re.search(r'const SYNONYMS = \[(.*?)\];', src, re.S).group(1)
    return [(phrase, re.findall(r"'([^']+)'", terms))
            for phrase, terms in re.findall(r"\['([^']+)', \[([^\]]*)\]\]", block)]


def _js_number(src, name):
    return float(re.search(r'const %s = ([0-9.]+);' % name, src).group(1))


class CopilotParity(unittest.TestCase):
    def setUp(self):
        self.src = _js_source()

    def test_stop_words_match(self):
        self.assertEqual(_js_stop_words(self.src), set(kb_search.STOP))

    def test_field_weights_match(self):
        self.assertEqual(_js_fields(self.src), {k: v for k, v in kb_search.SETTING_FIELDS.items()})

    def test_plain_word_mappings_match(self):
        self.assertEqual(_js_synonyms(self.src), [(p, list(t)) for p, t in kb_search.SYNONYMS])

    def test_variant_rule_constants_match(self):
        self.assertEqual(_js_number(self.src, 'VARIANT_WEIGHT'), kb_search.VARIANT_WEIGHT)
        self.assertEqual(int(_js_number(self.src, 'MIN_SHARED')), kb_search.MIN_SHARED)


if __name__ == '__main__':
    unittest.main()
