"""Apply the entity-name cleaner (name_trim) to names already stored: run folders and triple stores.

Names are collected from subject_name/object_name fields; each changed name is replaced only as a
whole value ("name", >name<), never inside evidence text. Usage:
    python tools/clean_stored_names.py [--root data/kg_output] [--db data/triple_store*.db] [--apply]
"""
import argparse
import glob
import html
import json
import os
import re
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src.postextraction.name_trim import clean_name  # noqa: E402

_TEXT = (".json", ".jsonl", ".metta", ".csv", ".tsv", ".html")
_FIELDS = ("subject_name", "object_name", "_subject_name", "_object_name")


def _walk(obj, found, sentence=""):
    if isinstance(obj, dict):
        sent = str(obj.get("sentence") or obj.get("evidence_text") or sentence)
        for k, v in obj.items():
            if k in _FIELDS and isinstance(v, str) and v.strip():
                found.setdefault(v, sent)
            else:
                _walk(v, found, sent)
    elif isinstance(obj, list):
        for v in obj:
            _walk(v, found, sentence)


def _names_in_file(path, found):
    try:
        text = open(path, encoding="utf-8").read()
    except (OSError, UnicodeDecodeError):
        return
    if path.endswith(".jsonl"):
        for line in text.splitlines():
            try:
                _walk(json.loads(line), found)
            except ValueError:
                continue
    elif path.endswith(".json"):
        try:
            _walk(json.loads(text), found)
        except ValueError:
            pass


def _names_in_db(db, found):
    try:
        for s, o in sqlite3.connect(db).execute("select subject_name, object_name from triples"):
            for n in (s, o):
                if n:
                    found.setdefault(n, "")
    except sqlite3.Error:
        pass


def _forms(name):
    """The name as written in plain text, HTML and JSON strings."""
    return [name, html.escape(name, quote=False), json.dumps(name)[1:-1]]


def _pattern(old, new):
    """Whole values only: the name between quotes or HTML tags; maps each written form to the new one."""
    forms = dict(zip(_forms(old), _forms(new)))
    alt = "|".join(re.escape(f) for f in sorted(forms, key=len, reverse=True))
    return re.compile(r'(?<=["\'>])(?:%s)(?=["\'<])' % alt), forms


def _rewrite_file(path, mapping):
    try:
        text = open(path, encoding="utf-8").read()
    except (OSError, UnicodeDecodeError):
        return 0
    n = 0
    for pat, forms in (v[0] for v in mapping.values()):
        text, k = pat.subn(lambda m: forms[m.group(0)], text)
        n += k
    if n:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    return n


def _rewrite_db(db, mapping):
    con = sqlite3.connect(db)
    n = 0
    for old, (_, new) in mapping.items():
        for col in ("subject_name", "object_name"):
            n += con.execute(f"update triples set {col}=? where {col}=?", (new, old)).rowcount
    con.commit()
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="data/kg_output")
    ap.add_argument("--db", nargs="*", default=sorted(glob.glob("data/triple_store*.db")))
    ap.add_argument("--apply", action="store_true", help="write changes (default: report only)")
    a = ap.parse_args()

    files = [p for p in glob.glob(os.path.join(a.root, "**", "*"), recursive=True) if p.endswith(_TEXT)]
    found = {}
    for p in files:
        _names_in_file(p, found)
    for db in a.db:
        _names_in_db(db, found)

    mapping = {}
    for old, sent in found.items():
        new = clean_name(old, sent)
        if new and new != old:
            mapping[old] = (_pattern(old, new), new)
            print(f"{old!r} -> {new!r}")
    print(f"names {len(found)}, changed {len(mapping)}")
    if not a.apply or not mapping:
        return
    nf = sum(1 for p in files if _rewrite_file(p, mapping))
    nr = sum(_rewrite_db(db, mapping) for db in a.db)
    print(f"files rewritten {nf}, store rows updated {nr}")


if __name__ == "__main__":
    main()
