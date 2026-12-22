"""Apply the entity-name cleaner (name_trim) to names already stored: run folders and triple stores.

Names are collected from subject/object name fields; each changed name is replaced only as a
whole value ("name", >name<), never inside evidence text. With --llm, each name and its sentence also
go to the LLM (batched, as in Layer 7); its answer is used only when it is the name without extra words.
    python tools/clean_stored_names.py [--llm] [--save plan.json]          # report
    python tools/clean_stored_names.py --apply [--plan plan.json]          # write
"""
import argparse
import concurrent.futures as cf
import glob
import html
import json
import os
import re
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src.postextraction.name_trim import clean_name, shorter_name  # noqa: E402

_TEXT = (".json", ".jsonl", ".metta", ".csv", ".tsv", ".html")
_FIELDS = ("subject_name", "object_name", "_subject_name", "_object_name", "subject", "object")
_BATCH = int(os.getenv("NAME_CHECK_BATCH", "20"))
_WORKERS = int(os.getenv("NAME_CHECK_WORKERS", "4"))


def _ctx(v) -> str:
    """Evidence text from a string, a dict or a list of them."""
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        return str(v.get("text") or v.get("sentence") or v.get("evidence") or "")
    if isinstance(v, list):
        return " ".join(_ctx(x) for x in v[:2])
    return ""


def _walk(obj, found, sentence=""):
    if isinstance(obj, dict):
        sent = _ctx(obj.get("sentence") or obj.get("evidence_text") or obj.get("evidence")) or sentence
        for k, v in obj.items():
            if k in _FIELDS and isinstance(v, str) and v.strip():
                if len(found.get(v, "")) < len(sent):
                    found[v] = sent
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
        rows = sqlite3.connect(db).execute("select subject_name, object_name, evidence from triples")
        for s, o, ev in rows:
            try:
                ev = _ctx(json.loads(ev)) if ev and ev[:1] in "[{" else (ev or "")
            except ValueError:
                ev = ""
            for n in (s, o):
                if n and len(found.get(n, "")) < len(ev):
                    found[n] = ev
                elif n:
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


def _llm_batch(items):
    """{name: corrected} for one batch of (name, sentence); only names without extra words are kept."""
    from src.llm_client import call_llm, parse_json
    from src.postextraction.semantic_validation import _NAME_HINT
    lines = "\n".join(f"{i}. name: {n}\n   sentence: {s[:400]}" for i, (n, s) in enumerate(items, 1))
    prompt = ("Each biomedical entity name below was extracted from its sentence. For each, give "
              f"{_NAME_HINT}.\n\n{lines}\n\n"
              'Return JSON: {"names": [{"i": 1, "name": "<name>"}, ...]}')
    try:
        data = parse_json(call_llm([{"role": "user", "content": prompt}], temperature=0.0,
                                   max_tokens=60 * len(items) + 100))
    except Exception as e:
        print(f"batch failed: {e}", file=sys.stderr)
        return {}
    out = {}
    for r in (data or {}).get("names", []) if isinstance(data, dict) else []:
        try:
            old = items[int(r.get("i")) - 1][0]
        except (TypeError, ValueError, IndexError):
            continue
        new = str(r.get("name") or "").strip()
        if shorter_name(old, new):
            out[old] = new
    return out


def _llm_names(found, done):
    """LLM check of every name not already changed by the cleaner, in parallel batches."""
    todo = [(n, s) for n, s in found.items() if n not in done and s and len(n.split()) > 1]
    batches = [todo[i:i + _BATCH] for i in range(0, len(todo), _BATCH)]
    print(f"LLM check: {len(todo)} names in {len(batches)} batches", flush=True)
    out = {}
    with cf.ThreadPoolExecutor(_WORKERS) as ex:
        for k, res in enumerate(ex.map(_llm_batch, batches), 1):
            out.update(res)
            if k % 10 == 0:
                print(f"  {k}/{len(batches)} batches, {len(out)} changed", flush=True)
    return out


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
    ap.add_argument("--db", nargs="*", default=sorted(glob.glob("data/triple_store*.db") + glob.glob("data/staging/*.db")))
    ap.add_argument("--apply", action="store_true", help="write changes (default: report only)")
    ap.add_argument("--llm", action="store_true", help="also check each name with the LLM")
    ap.add_argument("--save", help="write the planned changes to this JSON file")
    ap.add_argument("--plan", help="apply the changes from a saved plan instead of recomputing")
    a = ap.parse_args()

    files = [p for p in glob.glob(os.path.join(a.root, "**", "*"), recursive=True) if p.endswith(_TEXT)]
    found = {}
    for p in files:
        _names_in_file(p, found)
    for db in a.db:
        _names_in_db(db, found)

    if a.plan:
        plan = {o: n for o, n in json.load(open(a.plan, encoding="utf-8")).items() if shorter_name(o, n)}
    else:
        plan = {}
        for old, sent in found.items():
            new = clean_name(old, sent)
            if new and new != old:
                plan[old] = new
        if a.llm:
            for old, new in _llm_names(found, plan).items():
                plan[old] = clean_name(new, found.get(old, "")) or new
    plan = {o: n for o, n in plan.items() if o in found and n and n != o}
    for old, new in sorted(plan.items()):
        print(f"{old!r} -> {new!r}")
    print(f"names {len(found)}, changed {len(plan)}")
    if a.save:
        json.dump(plan, open(a.save, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    mapping = {old: (_pattern(old, new), new) for old, new in plan.items()}
    if not a.apply or not mapping:
        return
    nf = sum(1 for p in files if _rewrite_file(p, mapping))
    nr = sum(_rewrite_db(db, mapping) for db in a.db)
    print(f"files rewritten {nf}, store rows updated {nr}")


if __name__ == "__main__":
    main()
