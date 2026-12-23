"""Merge stored local concepts (LOCAL:… IDs) into the node they mean: an existing KG node (same name,
database synonym, or same meaning confirmed by the LLM), else an ontology term the LLM confirms, else
one shared local ID for same-meaning local concepts of different papers. Report-only unless --apply.
    python tools/merge_local_concepts.py [--save plan.json]
    python tools/merge_local_concepts.py --apply --plan plan.json
"""
import argparse
import glob
import json
import os
import re
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src.postextraction import atomspace_alignment as aa, concept_alignment as ca  # noqa: E402
from src.postextraction import entity_normalization as en  # noqa: E402
from src.postextraction.name_matching import term_key  # noqa: E402
from src.publish.metta_writer import _metta_id  # noqa: E402

_TEXT = (".json", ".jsonl", ".metta", ".csv", ".tsv", ".html")
_FIELDS = ("id", "canonical_name", "id_source", "source_url", "synonyms")


def _stores(extra: list) -> list:
    return sorted(set(glob.glob("data/triple_store*.db") + glob.glob("data/staging/*.db") + (extra or [])))


def _local_concepts(dbs: list) -> dict:
    """LOCAL id → concept dict (names, type family, a sentence) from every store."""
    out = {}
    for db in dbs:
        try:
            con = sqlite3.connect(db)
            cols = {r[1] for r in con.execute("PRAGMA table_info(triples)")}
            for side in ("subject", "object"):
                ev = "evidence" if "evidence" in cols else "''"
                for cid, name, typ, evd in con.execute(
                        f"SELECT {side}_id, {side}_name, {side}_type, {ev} FROM triples WHERE {side}_id LIKE 'LOCAL:%'"):
                    c = out.setdefault(cid, {
                        "id": cid, "key": cid, "prefix": "local", "rank": ca.rank(cid),
                        "fam": en._TYPE_FAMILY.get(typ or "", "concept"), "label": name or "", "type": typ or "",
                        "names": set(), "evidence": [], "mentions": 0, "origin": "local", "rec": {"id": cid},
                        "definition": "", "xrefs": set()})
                    c["names"].add(name or "")
                    c["mentions"] += 1
                    try:
                        text = json.loads(evd)[0].get("text", "") if evd and evd[:1] == "[" else (evd or "")
                    except Exception:
                        text = ""
                    if text and len(c["evidence"]) < 2:
                        c["evidence"].append(str(text)[:400])
            con.close()
        except sqlite3.Error:
            continue
    for c in out.values():
        c["names"] = {n for n in c["names"] if n.strip()}
    return out


def _syns(v) -> set:
    return {s.strip() for s in (v.split(";") if isinstance(v, str) else v or []) if s.strip()}


def _fits(c: dict, cid: str) -> bool:
    """The ID is the kind of thing the local concept's type names."""
    return not (en._kind_conflict(c["type"], cid) or en._kind_doubt(c["type"], cid))


def _same(pairs: list, concepts: dict) -> list:
    """LLM verdict SAME for each (a, b), with both definitions and the paper's sentences."""
    from concurrent.futures import ThreadPoolExecutor
    need = sorted({b for _, b in pairs if not concepts[b].get("definition")})
    with ThreadPoolExecutor(8) as ex:
        for cid, (xrefs, definition) in zip(need, ex.map(ca._lookup, need)):
            concepts[cid]["xrefs"], concepts[cid]["definition"] = xrefs, definition
    with ThreadPoolExecutor(8) as ex:
        return [v.get("relation") == "SAME" for v in ex.map(lambda p: ca._verify(concepts[p[0]], concepts[p[1]]), pairs)]


def plan(dbs: list) -> dict:
    """LOCAL id → {fields of the concept it joins, how, to_name}. Every merge is confirmed SAME by the LLM."""
    from concurrent.futures import ThreadPoolExecutor
    local = _local_concepts(dbs)
    kg = {}
    for cid, c in aa._kg_concepts().items():
        if not ca.is_local(cid):     # the node's own names only: names papers attached to it can be wrong
            kg[cid] = {**c, "names": {c["label"]} | _syns(c["rec"].get("synonyms")), "evidence": []}
    print(f"local concepts {len(local)}, KG concepts with real IDs {len(kg)}", flush=True)
    concepts = {**kg, **local}
    result = {}

    def take(a, b, how):
        rec = {**kg[b]["rec"], "id": b}
        result[a] = {**{f: rec.get(f) or "" for f in _FIELDS}, "how": how, "to_name": kg[b]["label"]}

    def confirm(found: list):
        found = [(a, b, how) for a, b, how in found if a not in result]
        for (a, b, how), ok in zip(found, _same([(a, b) for a, b, _ in found], concepts)):
            if ok and a not in result:
                take(a, b, how)

    ok = lambda a, b: not ca._blocked(local[a], kg[b]) and _fits(local[a], b)
    # 1. Same name as the node's label or database synonym, same kind
    by_key = {}
    for b, c in kg.items():
        for n in c["names"]:
            by_key.setdefault((term_key(n), c["fam"]), b)
    found = []
    for a, c in local.items():
        b = next((by_key[k] for k in ((term_key(n), c["fam"]) for n in c["names"]) if k in by_key), None)
        if b and ok(a, b):
            found.append((a, b, "same name in the KG"))
    confirm(found)
    # 2. Database synonym, then meaning (SapBERT candidates)
    todo = [a for a in local if a not in result]
    syn = ((a, next((b for b, c in kg.items() if c["fam"] == local[a]["fam"] and ok(a, b)
                     and aa._synonym_says_same(local[a], c)), None)) for a in todo)
    confirm([(a, b, "database synonym") for a, b in syn if b])
    todo = [a for a in local if a not in result]
    confirm([(a, b, f"same meaning (LLM, {s:.2f})")
             for s, a, b in ca._semantic_candidates(concepts, left=todo, right=list(kg)) if ok(a, b)])
    # 3. A term of a preferred ontology, of the right kind, confirmed SAME
    todo = [a for a in local if a not in result]

    def onto(a):
        c = local[a]
        try:
            return a, en._verified_candidate(c["label"], c["type"], (c["evidence"] or [""])[0], [])
        except Exception:
            return a, None

    hits = {}
    with ThreadPoolExecutor(8) as ex:
        for a, hit in ex.map(onto, todo):
            cid = (hit or {}).get("canonical_id", "")
            if (cid and en._resolved(cid) and _fits(local[a], cid)
                    and en._ontology_rank(en._ontology_prefix_of(cid)) < len(en._ONTOLOGY_RANK)):
                hits[a] = hit
                concepts.setdefault(cid, {"id": cid, "label": hit.get("canonical_name", ""), "evidence": [],
                                          "names": {hit.get("canonical_name", "")} | _syns(hit.get("synonyms")),
                                          "definition": ""})
    for (a, hit), same in zip(hits.items(), _same([(a, h["canonical_id"]) for a, h in hits.items()], concepts)):
        if same:
            result[a] = {"id": hit["canonical_id"], "canonical_name": hit.get("canonical_name", ""),
                         "id_source": hit.get("id_source", ""), "source_url": hit.get("source_url", ""),
                         "synonyms": hit.get("synonyms", ""), "how": "ontology term (LLM)",
                         "to_name": hit.get("canonical_name", "")}
    # 4. Same-meaning local concepts of different papers share one local ID
    todo = [a for a in local if a not in result]
    sub = {a: local[a] for a in todo}
    pairs = [(s, a, b) for s, a, b in ca._semantic_candidates(sub) if not ca._blocked(sub[a], sub[b])]
    with ThreadPoolExecutor(8) as ex:
        verdicts = list(ex.map(lambda p: ca._verify(sub[p[1]], sub[p[2]]), pairs))
    uf = ca._UnionFind()
    for (s, a, b), v in zip(pairs, verdicts):
        if v.get("relation") == "SAME":
            uf.union(a, b)
    groups = {}
    for a in todo:
        groups.setdefault(uf.find(a), []).append(a)
    for members in groups.values():
        keep = min(members, key=lambda m: (-local[m]["mentions"], m))
        for m in members:
            if m != keep:
                result[m] = {"id": keep, "how": "same meaning as another paper's local concept (LLM)",
                             "to_name": local[keep]["label"]}
    for a, r in sorted(result.items(), key=lambda x: x[1]["how"]):
        print(f"{local[a]['label']!r} -> {r['to_name']!r} {r['id']}  [{r['how']}]")
    print(f"local concepts {len(local)}: merged {len(result)}, still local {len(local) - len(result)}")
    return result


def _forms(cid: str) -> list:
    m = _metta_id(cid)
    return [cid, m, m.lower()]


_NODE_LIST = re.compile(r"((?:const|var|let)\s+\w*NODES\w*\s*=\s*)(\[.*?\]);\s*\n", re.S)


def _one_per_id(m) -> str:
    """A page's node list with each id once (the first kept)."""
    try:
        nodes = json.loads(m.group(2))
    except ValueError:
        return m.group(0)
    seen = set()
    keep = [n for n in nodes if not (n.get("id") in seen or seen.add(n.get("id")))]
    return m.group(0) if len(keep) == len(nodes) else m.group(1) + json.dumps(keep, ensure_ascii=False) + ";\n"


def _rewrite_files(root: str, plan_: dict) -> int:
    pats = []
    for old, r in plan_.items():
        for o, n in zip(_forms(old), _forms(r["id"])):
            pats.append((re.compile(r"(?<![\w/-])%s(?![\w/-])" % re.escape(o)), n))
    changed = 0
    for p in glob.glob(os.path.join(root, "**", "*"), recursive=True):
        if not p.endswith(_TEXT):
            continue
        try:
            text = open(p, encoding="utf-8").read()
        except (OSError, UnicodeDecodeError):
            continue
        new = text
        for pat, rep in pats:
            new = pat.sub(rep, new)
        if new != text and p.endswith(".html"):
            new = _NODE_LIST.sub(_one_per_id, new)       # two merged nodes would share an id: the graph won't draw
        if new != text:
            open(p, "w", encoding="utf-8").write(new)
            changed += 1
    return changed


def _rewrite_db(db: str, plan_: dict) -> tuple:
    con, moved, dropped = sqlite3.connect(db), 0, 0
    cols = {r[1] for r in con.execute("PRAGMA table_info(triples)")}
    for old, r in plan_.items():
        for side in ("subject", "object"):
            sets = {f"{side}_{f}": r.get(f) for f in _FIELDS if f"{side}_{f}" in cols and (f == "id" or r.get(f))}
            for (rowid,) in con.execute(f"SELECT rowid FROM triples WHERE {side}_id=?", (old,)).fetchall():
                try:
                    con.execute(f"UPDATE triples SET {', '.join(k + '=?' for k in sets)} WHERE rowid=?",
                                (*sets.values(), rowid))
                    moved += 1
                except sqlite3.IntegrityError:            # the same fact already exists on the merged node
                    con.execute("DELETE FROM triples WHERE rowid=?", (rowid,))
                    dropped += 1
    con.commit()
    con.close()
    return moved, dropped


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", nargs="*", default=[])
    ap.add_argument("--root", default="data/kg_output")
    ap.add_argument("--save")
    ap.add_argument("--plan")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    dbs = _stores(a.db)
    p = json.load(open(a.plan)) if a.plan else plan(dbs)
    if a.save:
        json.dump(p, open(a.save, "w"), ensure_ascii=False, indent=1)
    if not a.apply:
        return
    moved = dropped = 0
    for db in dbs:
        m, d = _rewrite_db(db, p)
        moved, dropped = moved + m, dropped + d
    print(f"store rows moved {moved}, duplicates merged {dropped}, files rewritten {_rewrite_files(a.root, p)}")


if __name__ == "__main__":
    main()
