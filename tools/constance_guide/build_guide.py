#!/usr/bin/env python3
"""Build the Constance settings guide data (settings + categories) for the dashboard tab.

Inputs (paths are arguments, nothing is read from the repo):
  --rows         JSON list, one object per Constance setting (name, title, repo,
                 category, category_title, group, kind, default_text, default_value,
                 help, areas, read_count, reads, links).
  --explanations Directory of JSON files, each {"SETTING_NAME": {"plain": ..., "impact": ...}}.
                 Every *.json in it is merged; a name in two files is an error.
  --out          Where to write {"settings": [...], "categories": [...]}.
  --report       Optional path for a plain-text report: settings with no plain
                 explanation yet, and explanations for names that are no longer in rows.

A setting with no explanation still appears in the guide. Its text falls back to the
help text from the settings page, and the report lists it so someone can write the
explanation. Run again after adding explanation files.

The rows and explanations contain internal setting data. Do not commit them, or the
output, to this repository. Keep them in a private location and pass the paths.
"""

import argparse
import glob
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from categories import CATEGORY_DESC, FALLBACK_IMPACT, ICONS  # noqa: E402

REQUIRED_ROW_KEYS = (
    "name",
    "title",
    "category",
    "category_title",
    "help",
    "default_text",
    "default_value",
    "kind",
    "repo",
    "group",
    "areas",
    "read_count",
    "reads",
    "links",
)

# Titles come from variable names; these put the common acronyms back.
TITLE_FIXES = [
    (r"\bUPC a\b", "UPC-A", 0),
    (r"\bcode128\b", "Code 128", 0),
    (r"\bupc\b", "UPC", re.IGNORECASE),
    (r"\bupcs\b", "UPCs", re.IGNORECASE),
]


def fix_title(title):
    for pattern, replacement, flags in TITLE_FIXES:
        title = re.sub(pattern, replacement, title, flags=flags)
    return title


def load_rows(path):
    with open(path, encoding="utf-8") as f:
        rows = json.load(f)
    if not isinstance(rows, list):
        raise ValueError(f"{path}: expected a JSON list of settings")
    for i, row in enumerate(rows):
        missing = [k for k in REQUIRED_ROW_KEYS if k not in row]
        if missing:
            raise ValueError(
                f"{path}: row {i} ({row.get('name', '?')}) is missing {missing}"
            )
    names = [r["name"] for r in rows]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise ValueError(f"{path}: duplicate setting names: {dupes}")
    return rows


def load_explanations(directory):
    merged, source = {}, {}
    for path in sorted(glob.glob(os.path.join(directory, "*.json"))):
        with open(path, encoding="utf-8") as f:
            part = json.load(f)
        if not isinstance(part, dict):
            raise ValueError(f"{path}: expected a JSON object keyed by setting name")
        for name, exp in part.items():
            if name in merged:
                raise ValueError(
                    f"setting {name} is explained in both {source[name]} and {path}"
                )
            merged[name] = exp
            source[name] = path
    return merged


def build(rows, explanations):
    settings, missing = [], []
    for r in rows:
        exp = explanations.get(r["name"]) or {}
        plain = (exp.get("plain") or "").strip()
        impact = (exp.get("impact") or "").strip()
        if not plain:
            missing.append(r["name"])
            plain = (
                r["help"]
                or "No plain explanation yet. See the technical details below."
            )
        if not impact:
            impact = FALLBACK_IMPACT
        extra = {k: exp[k] for k in ("example", "risk") if (exp.get(k) or "").strip()}
        settings.append(
            {
                **extra,
                "name": r["name"],
                "title": fix_title(r["title"]),
                "repo": r["repo"],
                "category": r["category"],
                "category_title": r["category_title"],
                "group": r["group"],
                "kind": r["kind"],
                "default_text": r["default_text"],
                "default_value": r["default_value"],
                "help": r["help"],
                "plain": plain,
                "impact": impact,
                "areas": r["areas"],
                "read_count": r["read_count"],
                "reads": r["reads"],
                "links": r["links"],
            }
        )

    categories, seen = [], []
    for r in rows:
        if r["category"] not in seen:
            seen.append(r["category"])
    for cid in seen:
        if cid not in ICONS or cid not in CATEGORY_DESC:
            raise ValueError(
                f"category '{cid}' has no icon or description in categories.py"
            )
        title = next(x["category_title"] for x in rows if x["category"] == cid)
        categories.append(
            {"id": cid, "title": title, "icon": ICONS[cid], "desc": CATEGORY_DESC[cid]}
        )

    stale = sorted(set(explanations) - {r["name"] for r in rows})
    return {"settings": settings, "categories": categories}, missing, stale


def write_report(path, missing, stale):
    lines = [f"Settings with no plain explanation yet: {len(missing)}"]
    lines += [f"  {name}" for name in missing]
    lines += ["", f"Explanations for settings that are not in the rows: {len(stale)}"]
    lines += [f"  {name}" for name in stale]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def main(argv=None):
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--rows", required=True)
    p.add_argument("--explanations", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--report")
    args = p.parse_args(argv)

    rows = load_rows(args.rows)
    explanations = load_explanations(args.explanations)
    data, missing, stale = build(rows, explanations)

    out_dir = os.path.dirname(os.path.abspath(args.out))
    os.makedirs(out_dir, exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    if args.report:
        write_report(args.report, missing, stale)

    print(
        f"settings: {len(data['settings'])} | missing plain text: {len(missing)} | "
        f"explanations not in rows: {len(stale)} | categories: {len(data['categories'])}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
