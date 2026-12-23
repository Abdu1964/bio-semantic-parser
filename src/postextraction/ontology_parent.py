"""A broader ontology term for a concept with no ID of its own ('loss of proteostasis' → proteostasis),
so a local node is linked to its related concepts by subclass_of (ONTOLOGY_PARENT=false turns this off)."""
import logging
import os
from concurrent.futures import ThreadPoolExecutor

from src.postextraction import entity_normalization as en
from src.postextraction.lookup_cache import PersistentCache

logger = logging.getLogger(__name__)
ENABLED = os.getenv("ONTOLOGY_PARENT", "false").lower() == "true"
_WORKERS = int(os.getenv("ONTOLOGY_PARENT_WORKERS", "8"))
_cache = PersistentCache("ontology_parent_cache")


def _needs_parent(r: dict, side: str) -> bool:
    cid = r.get(f"{side}_id", "")
    return bool(r.get(f"{side}_name")) and (not en._resolved(cid) or str(cid).startswith("LOCAL:"))


def _pick_parent(name: str, entity_type: str, context: str) -> dict:
    """The candidate the term is a kind (or part) of, chosen by the LLM; {} when none fits."""
    key = (name.lower().strip(), entity_type)
    if key in _cache:
        return _cache[key]
    words = set(en.tokens(name)) - en._GENERIC_WORDS - en._FILLER_WORDS
    cands = []
    for c in en._ols4_candidates(name, [], rows=15):
        label_words = set(en.tokens(c[1])) | {t for s in (c[3] or "").split("; ") for t in en.tokens(s)}
        if words & label_words and c[1].lower() != name.lower() and not en._kind_doubt(entity_type, c[0]) \
                and not en._kind_conflict(entity_type, c[0]) and en._ontology_rank(c[2]) < len(en._ONTOLOGY_RANK):
            cands.append(c)
    cands = sorted(cands, key=lambda c: en._ontology_rank(c[2]))[:8]
    if not cands:
        _cache[key] = {}
        return {}
    listing = "\n".join(f"{i}. {c[1]}" for i, c in enumerate(cands, 1))
    prompt = (f'Term: "{name}" (type: {entity_type})\nSentence: "{context[:400]}"\n\nOntology terms:\n{listing}\n\n'
              "Which term is a broader concept that the term, as used here, is a kind of (or a part or state of)? "
              "It must be more general, not the same concept and not merely related. "
              "If several fit, pick the most specific. Answer with the number only, or NONE.")
    out = {}
    try:
        from src.llm_client import call_llm
        import re
        raw = call_llm([{"role": "user", "content": prompt}], temperature=0.0, max_tokens=8, json_mode=False)
        m = re.search(r"\d+", raw or "")
        if m and 1 <= int(m.group()) <= len(cands):
            cid, label, prefix, syns, iri = cands[int(m.group()) - 1]
            out = {"id": cid, "canonical_name": label, "ontology_prefix": prefix, "source_url": iri or ""}
    except Exception as e:
        logger.warning("Parent pick failed for %r: %s", name, e)
        return {}
    _cache[key] = out
    return out


def attach_parents(records: list) -> int:
    """Set {side}_parent on names still without an ontology ID; returns how many got one."""
    if not ENABLED:
        return 0
    todo = {}
    for r in records:
        for side in ("subject", "object"):
            if _needs_parent(r, side):
                todo.setdefault((r[f"{side}_name"], str(r.get(f"{side}_type", ""))),
                                r.get(f"{side}_evidence") or r.get("evidence") or "")
    with ThreadPoolExecutor(_WORKERS) as ex:
        found = dict(zip(todo, ex.map(lambda k: _pick_parent(k[0], k[1], str(todo[k])), todo)))
    n = 0
    for r in records:
        for side in ("subject", "object"):
            p = found.get((r.get(f"{side}_name"), str(r.get(f"{side}_type", "")))) if _needs_parent(r, side) else None
            if p:
                r[f"{side}_parent"] = p
                n += 1
    return n


def parent_edges(records: list) -> list:
    """One 'X subclass_of parent' record per local node that has a parent (records already in the KG)."""
    out, seen = [], set()
    for r in records:
        for side in ("subject", "object"):
            p, cid = r.get(f"{side}_parent"), r.get(f"{side}_id", "")
            if not p or not str(cid).startswith("LOCAL:") or (cid, p["id"]) in seen:
                continue
            seen.add((cid, p["id"]))
            out.append({**{k: v for k, v in r.items() if not k.startswith(("subject_", "object_"))},
                        "subject_id": cid, "subject_name": r.get(f"{side}_name"), "subject_type": r.get(f"{side}_type"),
                        "relation": "subclass_of", "negated": False,
                        "object_id": p["id"], "object_name": p["canonical_name"],
                        "object_canonical_name": p["canonical_name"], "object_type": r.get(f"{side}_type"),
                        "object_source_url": p.get("source_url", ""), "object_id_source": "ols4",
                        "confidence": 1.0, "validation_verdict": "VALID", "is_contradiction": False,
                        "flagged_for_review": False, "evidence": "", "source": "ontology",
                        "reasoning": "ontology parent of a concept with no ID of its own (chosen by the LLM)"})
    return out
