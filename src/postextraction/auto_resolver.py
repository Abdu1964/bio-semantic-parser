"""Auto-resolution — runs before human_review.jsonl is written.
High/medium confidence fixes are committed directly to KG.
Only genuinely unresolvable items go to human review.
"""
import json
import logging
import os
import re
from src.llm_client import cached_create
from typing import Optional

logger = logging.getLogger(__name__)

_LLM_BASE_URL = os.getenv("LLM_BASE_URL", "http://localhost:11434/v1")
_LLM_API_KEY  = os.getenv("LLM_API_KEY", "ollama")
_LLM_MODEL    = os.getenv("LLM_MODEL", "gemma2:27b")

_llm_client = None


def _get_client():
    global _llm_client
    if _llm_client is None:
        from openai import OpenAI
        _llm_client = OpenAI(api_key=_LLM_API_KEY, base_url=_LLM_BASE_URL, timeout=20.0)
    return _llm_client


def _call_llm(prompt: str, max_tokens: int = 120) -> str:
    try:
        resp = cached_create(_get_client(), 
            model=_LLM_MODEL,
            temperature=0.0,
            max_tokens=max_tokens,
            messages=[{"role": "user", "content": prompt}],
        )
        return (resp.choices[0].message.content or "").strip()
    except Exception as e:
        logger.debug("auto_resolver LLM call failed: %s", e)
        return ""


def _parse_json(text: str) -> Optional[dict]:
    m = re.search(r'\{[^}]+\}', text, re.DOTALL)
    if not m:
        return None
    try:
        return json.loads(m.group())
    except Exception:
        return None


def _resolve_entity_id(name: str, entity_type: str, context: str, species: str = "") -> Optional[dict]:
    """Re-run normalization with the source passage."""
    from src.postextraction.entity_normalization import normalize_entity
    result = normalize_entity(name, entity_type, existing_id=None, species=species, context=context)
    cid = result.get("canonical_id", "")
    if cid and not cid.startswith("TEXT:") and cid != "NEEDS_REVIEW":
        return result
    return None


def _plain(value) -> str:
    """Enum → its value ('RelationType.INHIBITS' → 'inhibits'); everything else → str."""
    return str(getattr(value, "value", value) or "")


def _valid_relations() -> set:
    from src.schema.taxonomy import RelationType
    return {r.value for r in RelationType}


def _as_relation(raw: str) -> str:
    """Normalise an LLM relation answer; '' unless it is a taxonomy relation."""
    rel = re.sub(r"^relationtype\.", "", str(raw or "").strip().lower()).replace(" ", "_").replace("-", "_")
    return rel if rel in _valid_relations() else ""


def _record_text(record: dict, fallback: str = "") -> str:
    """The passage this triple came from — its chunk, else its evidence sentences."""
    return (record.get("_chunk_text")
            or " ".join(x for x in (record.get("subject_evidence"), record.get("object_evidence")) if x)
            or fallback)


def _llm_fix_relation(record: dict, source_text: str) -> Optional[str]:
    """Ask the LLM for a corrected taxonomy relation; returns it, or None."""
    allowed = ", ".join(sorted(_valid_relations()))
    prompt = (
        f'A biomedical relation was extracted but failed validation.\n'
        f'Triple:\n'
        f'  Subject: {_plain(record.get("subject_name"))} (type: {_plain(record.get("subject_type"))})\n'
        f'  Relation: {_plain(record.get("relation"))}\n'
        f'  Object: {_plain(record.get("object_name"))} (type: {_plain(record.get("object_type"))})\n'
        f'Validation issue: {(record.get("validation_reasoning") or record.get("review_reason") or "")[:300]}\n'
        f'Source text: "{source_text[:1500]}"\n\n'
        f'Choose the relation that the source text actually states between these two entities.\n'
        f'Allowed relations (use one exactly): {allowed}\n'
        f'If no allowed relation fits, answer "none".\n\n'
        f'Respond ONLY with JSON: {{"relation": "<one allowed relation or none>", "confidence": "<high|medium|low>"}}'
    )
    data = _parse_json(_call_llm(prompt, max_tokens=60))
    if not data or data.get("confidence", "low") == "low":
        return None
    return _as_relation(data.get("relation")) or None


_WORKERS = int(os.getenv("AUTO_RESOLVE_WORKERS", "4"))


def _unresolved_id(cid: str) -> bool:
    return not cid or cid.startswith("TEXT:") or cid == "NEEDS_REVIEW"


def _worth_trying(r: dict) -> bool:
    """Only records a retry can fix: network-failed entities or REVIEW/SKIPPED relations."""
    if not r.get("flagged_for_review") or r.get("is_contradiction"):
        return False
    if r.get("subject_non_canonical") or r.get("object_non_canonical"):
        return False                                   # discarded at the gate anyway
    sides = [s for s in ("subject", "object") if _unresolved_id(r.get(f"{s}_id", ""))]
    if any(not r.get(f"{s}_network_degraded") for s in sides):
        return False                                   # lookups already ran without network errors
    return bool(sides) or r.get("validation_verdict") in ("REVIEW", "SKIPPED")


def _resolve_one(r: dict, text_by_doc: dict) -> bool:
    """Retry one flagged record in place; True if it can now go to the KG."""
    source_text = _record_text(r, text_by_doc.get(r.get("document_id", ""), ""))
    resolved = False

    # ── Case 1: entities whose lookup failed on the network ──
    for side in ("subject", "object"):
        if not _unresolved_id(r.get(f"{side}_id", "")):
            continue
        fix = _resolve_entity_id(r.get(f"{side}_name", ""), r.get(f"{side}_type", "OTHER"),
                                 source_text, r.get("species", ""))
        if fix and not fix.get("needs_review"):
            r[f"{side}_id"]             = fix["canonical_id"]
            r[f"{side}_canonical_name"] = fix.get("canonical_name", "")
            r[f"{side}_id_source"]      = fix.get("id_source", "")
            r[f"{side}_needs_review"]   = False
            r[f"{side}_source_url"]     = fix.get("source_url", "")
            r[f"{side}_network_degraded"] = False
            logger.info("auto_resolver: resolved %s %r → %s", side, r[f"{side}_name"], fix["canonical_id"])
            resolved = True
    if _unresolved_id(r.get("subject_id", "")) or _unresolved_id(r.get("object_id", "")):
        return False

    # ── Case 2: REVIEW/SKIPPED — fix the relation, then re-validate ──
    verdict = r.get("validation_verdict", "")
    if verdict in ("REVIEW", "SKIPPED"):
        new_rel = _llm_fix_relation(r, source_text)
        if not new_rel:
            return False
        from src.postextraction import semantic_validation
        checked = semantic_validation.validate({**r, "relation": new_rel}, source_text)
        if checked.get("validation_verdict") != "VALID":
            return False
        r.update({k: v for k, v in checked.items() if k.startswith("validation_") or k == "relation"})
        r["auto_resolved_relation"] = True
        logger.info("auto_resolver: re-validated [%s] → [%s] → [%s]",
                    r.get("subject_name"), new_rel, r.get("object_name"))
        resolved = True
    return resolved and r.get("validation_verdict") not in ("REVIEW", "REJECT", "SKIPPED")


def auto_resolve_flagged(records: list, text_by_doc: dict) -> tuple:
    """Retry flagged records that a retry can fix (in parallel). Returns (records, n_resolved)."""
    from concurrent.futures import ThreadPoolExecutor
    todo = [r for r in records if _worth_trying(r)]
    with ThreadPoolExecutor(max_workers=_WORKERS) as ex:
        from src.postextraction.entity_normalization import in_document
        results = list(ex.map(in_document(lambda r: _resolve_one(r, text_by_doc)), todo))
    for r, ok in zip(todo, results):
        if ok:
            r["flagged_for_review"] = False
            r["auto_resolved"]      = True
            r["review_reason"]      = ""
    logger.info("auto_resolver: retried %d record(s); %d resolved", len(todo), sum(results))
    return records, sum(results)
