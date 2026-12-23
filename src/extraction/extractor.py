from __future__ import annotations
"""Layer 6 — LLM extraction engine. Builds prompts, calls Gemma, validates via Pydantic."""
import concurrent.futures
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from pydantic import ValidationError
from openai import OpenAI
import httpx

from src.schema.taxonomy import TAXONOMY, ENTITY_TAXONOMY, RelationType, EntityType
from src.schema.pydantic_model import BiologicalRelation, ExtractionResult
from src.sentences import split_sentences
from src.schema.biolink_generated import INVERSE_TO_CANONICAL, REPLACED_BY
from src.schema.biolink_scope import NOT_PROMPTED
from src.llm_client import llm_slot, _cache, _cache_key, _count
import types

logger = logging.getLogger(__name__)

# ── Config from .env ──────────────────────────────────────────────────────────
_BASE_URL    = os.getenv("LLM_BASE_URL",    "http://localhost:11434/v1")
_API_KEY     = os.getenv("LLM_API_KEY",     "ollama")
_MODEL       = os.getenv("LLM_MODEL",       "gemma2:27b")
_TEMPERATURE = float(os.getenv("LLM_TEMPERATURE", "0.0"))
_MAX_RETRIES = int(os.getenv("MAX_RETRIES", "3"))
_QUEUE_PATH  = Path(os.getenv("REJECTED_QUEUE", "data/rejected.jsonl"))
# Room for a dense chunk's answer: a cut-off answer is split and asked again, which costs far more
_OUT_RESERVE      = int(os.getenv("LLM_EXTRACTION_OUTPUT_TOKENS", "5120"))
_WALL_TIMEOUT     = int(os.getenv("LLM_WALL_TIMEOUT",  "300"))
_WALL_TIMEOUT     = max(_WALL_TIMEOUT, _OUT_RESERVE // 10 + 60)   # a full answer at 10 tokens/s still fits
_HEALTH_TIMEOUT   = float(os.getenv("LLM_HEALTH_TIMEOUT", "8"))   # raise for slow networks
_COMPACT_TAXONOMY = os.getenv("LLM_COMPACT_TAXONOMY", "0").strip().lower() in ("1", "true", "yes")
_MAX_ENTITIES     = int(os.getenv("LLM_MAX_ENTITIES", "0"))
_CACHED_SYSTEM_PROMPT: dict = {}


def _get_system_prompt(chunk: dict = None) -> str:
    """System prompt; Biolink-generated relations whose domain/range fit no entity in the chunk are left out."""
    from src.schema.biolink_scope import hidden_relations
    hidden = hidden_relations({e.get("label") for e in (chunk or {}).get("entities", [])}) if chunk else NOT_PROMPTED
    if hidden not in _CACHED_SYSTEM_PROMPT:
        _CACHED_SYSTEM_PROMPT[hidden] = _system_prompt(hidden)
    return _CACHED_SYSTEM_PROMPT[hidden]

def _client(url: str = "") -> OpenAI:
    # Fresh client per call — keepalive disabled to prevent silent stale-connection hangs.
    return OpenAI(
        api_key    = _API_KEY,
        base_url   = url or _BASE_URL,
        http_client = httpx.Client(
            limits  = httpx.Limits(
                max_keepalive_connections = 0,
                max_connections           = 1,
            ),
            timeout = httpx.Timeout(600.0, connect=10.0),
        ),
    )


# ── JSON schema block (given to LLM in system prompt) ────────────────────────

_RELATION_VALUES = " | ".join(r.value for r in RelationType if r.value not in NOT_PROMPTED)
_ENTITY_VALUES   = " | ".join(e.value for e in EntityType)

_JSON_SCHEMA = """\
Required JSON output format — return ONLY this structure, nothing else:
{
  "relations": [
    {
      "extraction_viable": true,
      "subject_name":  "<verbatim entity text>",
      "subject_type":  "<EntityType value>",
      "relation":      "<RelationType value>",
      "object_name":   "<verbatim entity text>",
      "object_type":   "<EntityType value>",
      "negated":       false,
      "confidence":    0.0,
      "reasoning":     "<one sentence of 12–25 words: why this relation type, quoting the supporting words>",
      "species":       "<e.g. Homo sapiens>",
      "tissue":        "<e.g. hippocampus>",
      "condition":     "<e.g. caloric restriction>",
      "effect_size":   "<e.g. 40% reduction>",
      "source":        "<cited — only for earlier work the paper cites>",
      "evidence":      "<predicted — only for activity inferred by an analysis>"
    }
  ]
}

Leave out species, tissue, condition and effect_size when the text does not state them, source when it is the paper's own result, and evidence when it was measured — keep answers short.

If no relation can be extracted, return:
{
  "relations": [
    {
      "extraction_viable": false,
      "subject_name": "", "subject_type": "OTHER", "relation": null,
      "object_name": "", "object_type": "OTHER", "negated": false,
      "confidence": 0.0, "reasoning": "<explain why no relation found — min 50 chars>",
      "species": "", "tissue": "", "condition": "", "effect_size": ""
    }
  ]
}"""


# ── Taxonomy block ────────────────────────────────────────────────────────────

def _taxonomy_block(hidden: frozenset = frozenset()) -> str:
    lines = ["RELATION TYPES — use ONLY values from this list:\n"]
    for rel, entry in TAXONOMY.items():
        if rel.value in hidden:
            continue
        if _COMPACT_TAXONOMY:
            not_this = entry.get("not_this", "")
            not_clause = f" [NOT: {not_this}]" if not_this else ""
            lines.append(f"  {rel.value}: {entry['definition']}{not_clause}")
        else:
            lines.append(
                f"  {rel.value}\n"
                f"    → {entry['definition']}\n"
                + (f"    EXAMPLE: {entry['example']}\n" if entry.get("example") else "")
                + (f"    NOT THIS: {entry['not_this']}\n" if entry.get("not_this") else "")
            )
    return "\n".join(lines)


def _entity_taxonomy_block() -> str:
    lines = ["ENTITY TYPES — use ONLY values from this list:\n"]
    for etype, entry in ENTITY_TAXONOMY.items():
        if _COMPACT_TAXONOMY:
            not_this = entry.get("not_this", "")
            not_clause = f" [NOT: {not_this}]" if not_this else ""
            lines.append(f"  {etype.value}: {entry['definition']}{not_clause}")
        else:
            lines.append(
                f"  {etype.value}\n"
                f"    → {entry['definition']}\n"
                + (f"    EXAMPLE: {entry['example']}\n" if entry.get("example") else "")
                + (f"    NOT THIS: {entry['not_this']}\n" if entry.get("not_this") else "")
            )
    return "\n".join(lines)


# ── Full system prompt ────────────────────────────────────────────────────────
# Shape the LLM's strategy before it starts —
# how to think about the task, not just what to put in each field. Fixed text first, so a server's
# prefix cache serves it for every chunk and pass.
def _system_prompt(hidden: frozenset = frozenset()) -> str:
    return (
        "You are a biomedical relation extraction expert.\n"
        "Extract biological relations from text and return ONLY valid JSON.\n\n"
        + _entity_taxonomy_block()
        + f"\nVALID relation values: {_RELATION_VALUES}\n"
        + f"VALID entity type values: {_ENTITY_VALUES}\n\n"
        + _JSON_SCHEMA
        + "\n\nRULES:\n"
        "1. Decide extraction_viable FIRST — true if a valid relation exists, false otherwise. "
        "   If false, stop: leave all other fields at defaults.\n"
        "2. relation MUST be one of the VALID relation values above — never invent a new type. "
        "   The relation types are the formal predicates from Biolink Model, Hetionet, and OpenBioLink. "
        "   These schemas are domain-agnostic: their definitions apply equally to molecular biology, "
        "   clinical medicine, epidemiology, and outcomes research. "
        "   When selecting a relation type, reason from the formal definition alone — "
        "   the example is one illustrative instance, not a restriction on subject or domain. "
        "   The not_this field distinguishes between similar relation types; it does not restrict "
        "   the domain, subject type, or context in which the relation can apply. "
        "   Only set extraction_viable=false if the formal definition genuinely does not apply "
        "   to the relation described in the text, after reading all definitions carefully.\n"
        "3. Take subject_name and object_name from the PRE-TAGGED ENTITIES list, verbatim, when the entity is "
        "   there. When a finding involves a specific biological entity the list misses, use its name exactly "
        "   as written in the text — never a paraphrase, a description or a pronoun. "
        "   Do NOT add species prefixes ('mammalian', 'human') unless the text says so.\n"
        "4. Produce exactly one JSON object per distinct subject–relation–object triple. "
        "   Do not merge different triples into one.\n"
        "5. Return ONLY the JSON — no explanation, no markdown fences, no extra text.\n"
        "6. subject_type and object_type MUST be one of the VALID entity type values above, chosen "
        "   by checking the ENTITY TYPES definitions — not by guessing from the bare name. "
        "   Each pre-tagged entity below shows a 'type=' hint from Layer 4 NER — use it as a signal, "
        "   but it may use different vocabulary than the entity types above (e.g. it might say "
        "   'CHEMICAL' or 'Gene' instead of a listed value); when it doesn't exactly match a VALID "
        "   entity type value, translate it to the closest fitting type using the definitions, don't "
        "   copy it verbatim. Only use OTHER after checking every definition above and genuinely "
        "   finding no match — it should be rare, not a default for uncertainty.\n"
        "7. When the text attributes an effect to a gene generically — 'mutations of GENE', "
        "   'variants in GENE', 'GENE deficiency' — and does NOT name one specific, identifiable "
        "   variant (an rsID, HGVS notation like c.467G>A, or a specific named mutation), use GENE "
        "   itself as the subject/object with entity_type=GENE. Do not invent a separate collective "
        "   entity like 'GENE mutations' typed as GENOMIC_VARIANT — that type is for one specific, "
        "   identifiable variant, not a generic reference to the class of mutations affecting a gene. "
        "   Only use GENOMIC_VARIANT/SEQUENCE_VARIANT when a specific variant is actually named.\n"
        "8. HAS_INHERITANCE_MODE exception to Rule 3: when the text states an inheritance pattern "
        "   ('autosomal recessive', 'autosomal dominant', 'X-linked', 'mitochondrial', etc.), produce "
        "   the triple even if the pattern is not in PRE-TAGGED ENTITIES. Subject=disease, "
        "   object=pattern phrase from text, entity_type=PHENOTYPE.\n"
        "9. Do not collapse similar clinical terms — 'developmental delay' and 'intellectual disability' "
        "   are distinct. Extract each named entity separately; never suppress a triple because a "
        "   similar one already exists.\n"
        "10. Subjects and objects must be specific, named biological entities. Never use a bare "
        "   category word ('gene', 'mutant', 'allele', 'transcripts', 'SNP', 'functional') or a "
        "   study-specific group label ('O lines', 'delayed-breeding populations', '156 genes', "
        "   'treated group'). Use the specific entity the text refers to (e.g. the organism, gene or "
        "   phenotype); if there is none, set extraction_viable=false for that relation.\n"
        "11. Negative findings are relations too. When the text reports that A did NOT change, affect, "
        "   regulate or associate with B (B was unaffected, unaltered or not elevated), extract that "
        "   relation with negated=true — even when Layer 4 flagged no negation. A claim the text reports as "
        "   falsified, refuted, disproved, rejected or not supported is negated too.\n"
        "12. Use a directional relation (upregulates/downregulates, activates/inhibits) only when the text "
        "   states the direction for that entity. If it says levels were reversed, restored or normalized, "
        "   the direction is opposite to the change the text reports for that entity; if no such change is "
        "   stated, use regulates.\n"
        "13. When the text reports a change in an entity's level, extract the change (with the tissue in the "
        "   tissue field), not an additional expressed_in relation.\n"
        "14. Extract biological findings only — never how the experiment was done (reference genes used for "
        "   normalization, reagents, kits, instruments, cell lines used as tools).\n"
        "15. Findings the paper attributes to earlier work (a citation, 'previously', 'has been shown') are "
        "   relations too: extract them with source=cited. The paper's own results have source=study.\n"
        "16. Activity predicted by an analysis (upstream regulator or pathway analysis, z-scores, enrichment) "
        "   is not a measured change in amount: choose the relation whose definition covers activity, with "
        "   evidence=predicted; relations about abundance are for measured mRNA or protein levels. The condition "
        "   or treatment the analysis was run on is the subject, and each regulator it lists is its own relation: "
        "   'regulators X, Y and Z were activated in the disease' → three relations, disease→X, disease→Y, "
        "   disease→Z.\n"
        "17. Keep the scope the text gives a finding — time point, group (e.g. healthy vs diseased), cell or "
        "   model system — in condition and tissue. A negated finding without its scope becomes false: if "
        "   the text limits it, the scope is required. species is the organism the finding was observed in (cells from human donors → "
        "   Homo sapiens), not the paper's main organism; leave it empty unless the text names it — never "
        "   infer it from citations.\n"
        "18. Expand lists into one relation per member, with full names: 'MMPs 3, 8 and 13' → MMP3, MMP8, "
        "   MMP13; 'IL-6 and IL-8 protein' → IL-6, IL-8. Never return a list or a fragment as one entity, "
        "   and never stop part-way: a list of fifteen gives fifteen relations.\n"
        "19. A comparison is a directional finding: 'X is higher/more accessible/enriched in A than in B' — "
        "   A is the subject, X the object, B in condition, and the relation is the one whose definition carries "
        "   that direction. Never drop the direction by choosing a relation without one, and never relate two "
        "   cell types or groups because they share a statistic.\n"
        "20. Extract every finding — this paper's results and every specific result it cites from other "
        "   studies (rule 15), including those in the discussion. Skip only general definitions: what a disease "
        "   or cell type is, its usual symptoms, where a molecule is normally found.\n"
        "21. Classify a finding by what was measured, then choose the relation whose definition fits it: an "
        "   enrichment or over-representation is a statistical association, not a change in expression "
        "   (evidence=predicted); something found in a tissue or place is a part–whole relation; a variant that "
        "   disrupts or creates a binding site acts on that factor, with the effect in condition.\n\n"
        + _taxonomy_block(hidden)     # last: the part that differs by chunk, so servers reuse the rest
    )


def _user_message(chunk: dict) -> str:
    return (_chunk_context(chunk) + "\n\nExtract ALL biological relations from the text above — be exhaustive, "
                                    "do not skip any. Return JSON only.")


def _chunk_context(chunk: dict) -> str:
    """Section, text, and the Layer 4 entity and negation lists the extraction rules refer to."""
    text     = chunk.get("text", "")
    section  = chunk.get("section", "unknown")
    entities = chunk.get("entities", [])
    negated  = chunk.get("negated_entities", [])

    if _MAX_ENTITIES > 0 and len(entities) > _MAX_ENTITIES:
        entities = entities[:_MAX_ENTITIES]

    entity_block = ""
    if entities:
        entity_block = "\n\nPRE-TAGGED ENTITIES FROM LAYER 4:\n" + "\n".join(
            f"  [{e['text']}]  type={e.get('label', '?')}  "
            f"{'[NEGATED — set negated=true for any relation involving this entity]' if e.get('negated') else ''}"
            for e in entities
        )

    negation_block = ""
    if negated:
        negation_block = (
            f"\n\nNEGATION FLAG: Layer 4 detected negation in this chunk. "
            f"The following entities are ABSENT: "
            + ", ".join(f"[{e['text']}]" for e in negated)
            + "\nSet negated=true for any relation involving these entities."
        )

    return f"SECTION: {section}\n\nTEXT:\n{text}" + entity_block + negation_block


# ── JSON parser ───────────────────────────────────────────────────────────────

def _parse_json(raw: str) -> dict:
    raw = raw.strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
    raw = re.sub(r"\s*```\s*$", "", raw)
    return json.loads(raw.strip())


# ── Rejected queue ────────────────────────────────────────────────────────────

def _log_rejected(chunk: dict, error: str, attempts: int) -> None:
    _QUEUE_PATH.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "timestamp":   datetime.now(timezone.utc).isoformat(),
        "document_id": chunk.get("document_id", ""),
        "section":     chunk.get("section", ""),
        "text":        chunk.get("text", "")[:500],
        "error":       error,
        "attempts":    attempts,
        "model":       _MODEL,
        "base_url":    _BASE_URL,
    }
    with open(_QUEUE_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


# ── Helpers ───────────────────────────────────────────────────────────────────

def _is_truncation_error(error: str) -> bool:
    """Return True if the error is a JSON truncation (token limit hit mid-response)."""
    truncation_signals = [
        "Unterminated string", "Expecting ',' delimiter",
        "Expecting property name", "Expecting value", "Extra data",
    ]
    return any(s.lower() in error.lower() for s in truncation_signals)

_MAX_SPLIT_DEPTH = 2           # halves, then quarters

# "maximum context length is 32768 tokens ... your prompt contains at least 27649 input tokens"
_CONTEXT_ERROR = re.compile(r"maximum context length is (\d+).*?(?:prompt contains at least|messages resulted in) (\d+)",
                            re.S)
_MIN_ANSWER = 1024             # less room than this: the chunk is read in smaller parts instead


def _key(messages: list):
    return _cache_key({"model": _MODEL, "messages": messages, "temperature": _TEMPERATURE,
                       "max_tokens": _OUT_RESERVE, "response_format": {"type": "json_object"}})


def _kept(messages: list):
    """The kept answer to this request, shaped like a completion; None when there is none."""
    key = _key(messages)
    answer = _cache(key) if key else None
    if answer is None:
        return None
    _count(cached=1)
    return types.SimpleNamespace(choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=answer))])


def _completion(messages: list, url: str = ""):
    """Chat completion with _OUT_RESERVE tokens for the answer, or what the context window leaves after the prompt.
    A complete answer is kept for the same request later."""
    def create(max_tokens):
        r = _client(url).chat.completions.create(model=_MODEL, messages=messages, temperature=_TEMPERATURE,
                                                 max_tokens=max_tokens, response_format={"type": "json_object"})
        key = _key(messages)
        if key and r.choices and r.choices[0].message.content and r.choices[0].finish_reason == "stop":
            _cache(key, r.choices[0].message.content)
        return r
    max_tokens = _OUT_RESERVE
    while True:
        try:
            return create(max_tokens)
        except Exception as exc:
            # the server counts "at least" N prompt tokens and may report more on the next try: ask with less each time
            m = _CONTEXT_ERROR.search(str(exc))
            room = int(m.group(1)) - int(m.group(2)) - 256 if m else 0
            if room < _MIN_ANSWER or room >= max_tokens:
                raise
            max_tokens = room


def _in_parts(chunk: dict, depth: int, relations: list) -> list:
    """The chunk read again as two halves, added to the relations found so far; each relation once."""
    if depth < _MAX_SPLIT_DEPTH and ". " in chunk.get("text", ""):
        for sc in _split_chunk(chunk):
            relations = relations + extract(sc, _depth=depth + 1).relations
    seen, unique = set(), []
    for r in relations:
        key = (getattr(r, "subject_name", "").lower(), r.relation.value if r.relation else "",
               getattr(r, "object_name", "").lower(), bool(r.negated))
        if key not in seen:
            seen.add(key)
            unique.append(r)
    return unique


def _canonical_direction(r: dict) -> dict:
    """A Biolink inverse predicate ('regulated by') becomes its canonical relation with subject and object swapped;
    a deprecated one becomes its Biolink replacement."""
    rel = re.sub(r"[^a-z0-9]+", "_", str(r.get("relation") or "").lower()).strip("_") if isinstance(r, dict) else ""
    if rel in REPLACED_BY:
        return {**r, "relation": REPLACED_BY[rel]}
    canon = INVERSE_TO_CANONICAL.get(rel)
    if not canon:
        return r
    out = {**r, "relation": canon}
    for k in [k for k in r if k.startswith("subject_")]:
        o = "object_" + k[len("subject_"):]
        out[k], out[o] = r.get(o), r.get(k)
    return out


def _valid_relations(raw_relations: list) -> list:
    """Every relation that validates; one bad relation no longer loses the rest.
    Raises the first error when none are valid, so the reply is retried."""
    relations, first_error = [], None
    for r in raw_relations:
        try:
            relations.append(BiologicalRelation(**_canonical_direction(r)))
        except (ValidationError, TypeError) as e:
            first_error = first_error or e
    if raw_relations and not relations and first_error:
        raise first_error
    return relations


def _salvage_relations(raw: str) -> list:
    """The complete relations of a reply cut off at the output limit."""
    start = raw.find("[", raw.find('"relations"'))
    if start < 0:
        return []
    decoder, found, i = json.JSONDecoder(), [], start + 1
    while True:
        while i < len(raw) and raw[i] in " \t\r\n,":
            i += 1
        try:
            obj, i = decoder.raw_decode(raw, i)
        except ValueError:
            break
        if isinstance(obj, dict):
            found.append(obj)
    try:
        return _valid_relations(found)
    except (ValidationError, TypeError):
        return []


def _split_chunk(chunk: dict) -> list:
    """Split a chunk's text in half at a sentence boundary, returning two sub-chunks (with other metadata)."""
    text = chunk.get("text", "")
    sentences = split_sentences(text)
    mid = len(sentences) // 2
    half1 = " ".join(sentences[:mid])
    half2 = " ".join(sentences[mid:])
    base = {k: v for k, v in chunk.items() if k != "text"}
    return [
        {**base, "text": half1, "_sub_chunk": "1/2"},
        {**base, "text": half2, "_sub_chunk": "2/2"},
    ]


# ── Core extraction ───────────────────────────────────────────────────────────

_NEGATION_PASS = os.getenv("NEGATION_PASS", "true").lower() == "true"

_NEGATION_ASK = (
    "List ONLY the negative findings in the text above: statements that an entity did NOT change, "
    "affect, regulate or associate with another (B was unaffected by A; X was not elevated in C; "
    "A had no effect on B). Return them as relations with negated=true, using the same JSON format. "
    "Return an empty relations list if there are none. Return JSON only."
)


# English negation words (grammar, not domain): a negated fact needs one in a sentence naming both entities
_NEGATION_WORDS = re.compile(r"\b(not|no|nor|neither|never|without|absence|absent|lack(?:s|ed|ing)?|fail(?:s|ed)?|"
                             r"un(?:affected|changed|altered|detectable|detected|supported)|insignificant|nonsignificant|"
                             r"falsif(?:y|ied|ies|ication)|refut(?:e|ed|es|ation)|disprov(?:e|ed|es|en)|rejected|ruled out)\b"
                             r"|n't\b", re.I)


def _text_negates(relation, chunk: dict) -> bool:
    """A sentence naming both entities states a negative finding; a positive finding marked negated is
    dropped. Kept when no sentence names both."""
    subj, obj = relation.subject_name.lower(), relation.object_name.lower()
    sentences = [x for x in re.split(r"(?<=[.!?])\s+", chunk.get("text", "")) if subj in x.lower() and obj in x.lower()]
    return not sentences or any(_NEGATION_WORDS.search(x) for x in sentences)


def _second_pass(user: str, name: str, chunk: dict = None) -> list:
    """One small follow-up request with the extraction rules; [] when it fails."""
    messages = [{"role": "system", "content": _get_system_prompt(chunk)}, {"role": "user", "content": user}]
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    try:
        response = _kept(messages)
        if response is None:
            with llm_slot() as url:
                response = pool.submit(_completion, messages, url).result(timeout=_WALL_TIMEOUT)
        raw = response.choices[0].message.content or ""
        try:
            return _valid_relations(_parse_json(raw).get("relations", []))
        except (json.JSONDecodeError, ValidationError, TypeError, AttributeError):
            return _salvage_relations(raw)
    except Exception as e:
        logger.warning("%s pass skipped for a chunk: %s", name, e)
        return []
    finally:
        pool.shutdown(wait=False)


def _negative_findings(chunk: dict) -> list:
    """A second, small pass for negative findings, which the main pass tends to skip."""
    relations = _second_pass(f"{_chunk_context(chunk)}\n\n{_NEGATION_ASK}", "Negation", chunk)   # entity list: Rule 3
    return [r for r in relations if r.negated and r.relation and r.extraction_viable and _text_negates(r, chunk)]


_COVERAGE_PASS = os.getenv("COVERAGE_PASS", "true").lower() == "true"
_COVERAGE_MAX = int(os.getenv("COVERAGE_MAX_SENTENCES", "12"))
_NO_FINDINGS_SECTION = re.compile(r"method|material|reference|acknowledg|funding|author|disclosure", re.I)
_COVERAGE_ASK = (
    "Each sentence above names two or more of the tagged entities, and no finding has been taken from it yet. "
    "Extract the findings these sentences state, with the same rules and JSON format. A sentence that only "
    "describes a method or defines a term has none. Return an empty relations list if there are none. "
    "Return JSON only."
)


def _uncovered(chunk: dict, relations: list) -> list:
    """Sentences with 2+ tagged entities and no relation between them."""
    names = {e["text"].lower() for e in chunk.get("entities", []) if len(e.get("text", "")) >= 2}
    out = []
    for sentence in re.split(r"(?<=[.!?])\s+", chunk.get("text", "")):
        low = sentence.lower()
        named = {n for n in names if re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", low)}
        named = {n for n in named if not any(n != m and n in m for m in named)}     # 'IL6' inside 'IL6R'
        if len(named) < 2 or any(r.subject_name.lower() in low and r.object_name.lower() in low for r in relations):
            continue
        out.append(sentence)
    return out[:_COVERAGE_MAX]


def _missed_findings(chunk: dict, relations: list) -> list:
    """Second pass over sentences with no extracted relation."""
    if _NO_FINDINGS_SECTION.search(chunk.get("section") or ""):
        return []
    sentences = _uncovered(chunk, relations)
    if not sentences:
        return []
    text = " ".join(sentences)
    low = text.lower()
    tagged = [e for e in chunk.get("entities", []) if e.get("text", "").lower() in low]
    entity_block = "\n".join(f"  [{e['text']}]  type={e.get('label', '?')}" for e in tagged)
    found = _second_pass(f"SECTION: {chunk.get('section', 'unknown')}\n\nTEXT:\n{text}\n\n"
                         f"PRE-TAGGED ENTITIES FROM LAYER 4:\n{entity_block}\n\n{_COVERAGE_ASK}", "Coverage", chunk)
    # both names must be in those sentences
    return [r for r in found if r.relation and r.extraction_viable
            and any(r.subject_name.lower() in s.lower() and r.object_name.lower() in s.lower() for s in sentences)]


_MEMBER_LIST = re.compile(r"^([A-Z][A-Z-]+?)(s?)\s+(\d+[A-Za-z]?(?:\s*(?:,|and|&|,\s*and)\s*\d+[A-Za-z]?)*)$")


_SLASH_LIST = re.compile(r"^([A-Z][A-Z0-9-]*?[A-Z-])(\d+[A-Z]?)((?:/\d+[A-Z]?)+)$")


def _members(name: str) -> list:
    """A family with numbered members, one name each: 'MMPs 3, 8 and 13' → ['MMP3', 'MMP8', 'MMP13'];
    'NFKB1/2' → ['NFKB1', 'NFKB2']."""
    slash = _SLASH_LIST.match((name or "").strip())
    if slash:
        return [slash.group(1) + n for n in [slash.group(2)] + slash.group(3).strip("/").split("/")]
    m = _MEMBER_LIST.match((name or "").strip())
    numbers = re.findall(r"\d+[A-Za-z]?", m.group(3)) if m else []
    if not m or not (m.group(2) or len(numbers) > 1):        # 'COVID 19', 'HLA-B 27' stay as written
        return [name]
    return [m.group(1) + n for n in numbers]


def _expand_lists(relations: list) -> list:
    """One relation per member when the model returned a numbered list as one entity.
    Lists on both sides stay as written: pairwise ('respectively') or every pair can't be told apart."""
    out = []
    for r in relations:
        subs, objs = _members(r.subject_name), _members(r.object_name)
        if len(subs) == 1 and len(objs) == 1 or len(subs) > 1 and len(objs) > 1:
            out.append(r)
            continue
        out += [r.model_copy(update={"subject_name": s, "object_name": o}) for s in subs for o in objs]
    return out


# Separator between list items: comma, semicolon or slash, with optional 'and'/'or'
_LIST_GAP = re.compile(r"\s*(?:[,;/]\s*(?:(?:and|or)\s+)?|(?:and|or)\s+)", re.I)
# 'and' + up to 3 words joining a second list of 3+ items ('IL17F and signaling factors STAT3, PI3K, AP1')
_LIST_BRIDGE = re.compile(r"\s*(?:[,;]\s*)?(?:and|or)\s+(?:[a-z][a-z/-]*\s+){1,3}", re.I)
_LIST_MIN = 3


def _list_runs(text: str, names: list) -> list:
    """[(sentence, [names])] for each list of 3+ tagged entities."""
    runs = []
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        low, spans = sentence.lower(), []
        for n in names:
            for m in re.finditer(rf"(?<![\w-]){re.escape(n.lower())}(?![\w-])", low):
                spans.append((m.start(), m.end(), n))
        spans.sort(key=lambda s: (s[0], -s[1]))
        kept = [s for i, s in enumerate(spans) if not any(o[0] <= s[0] and s[1] <= o[1] and o != s for o in spans)]
        segments, bridged = [kept[:1]] if kept else [], []
        for prev, cur in zip(kept, kept[1:]):
            gap = sentence[prev[1]:cur[0]]
            if _LIST_GAP.fullmatch(gap):
                segments[-1].append(cur)
            else:
                bridged.append(bool(_LIST_BRIDGE.fullmatch(gap)))
                segments.append([cur])
        run = segments[:1] and segments[0]
        for joined, seg in zip(bridged, segments[1:]):
            if joined and len(seg) >= _LIST_MIN:
                run = run + seg
                continue
            if len(run) >= _LIST_MIN:
                runs.append((sentence, [s[2] for s in run]))
            run = seg
        if len(run) >= _LIST_MIN:
            runs.append((sentence, [s[2] for s in run]))
    return runs


def _complete_lists(relations: list, chunk: dict) -> list:
    """Add the missing list items to a finding the model gave for 2+ items (incl. the first, or half the list)."""
    names = list(dict.fromkeys(e["text"] for e in chunk.get("entities", []) if len(e.get("text", "")) >= 2))
    runs = _list_runs(chunk.get("text", ""), names)
    if not runs:
        return relations
    key = lambda r: (r.subject_name.lower(), r.relation, r.object_name.lower(), bool(r.negated))
    seen, added = {key(r) for r in relations}, []
    for sentence, items in runs:
        low, s_low = [i.lower() for i in items], sentence.lower()
        groups = {}                                         # (subject, relation, negated) → [relations]
        for r in relations:
            if r.object_name.lower() in low and r.subject_name.lower() not in low and r.subject_name.lower() in s_low:
                groups.setdefault((r.subject_name.lower(), r.relation, bool(r.negated)), []).append(r)
        for (subject, _, _), rels in groups.items():
            covered = {r.object_name.lower() for r in rels}
            rivals = [len({x.object_name.lower() for x in g}) for (s, *_), g in groups.items()
                      if s == subject and g is not rels]
            if len(covered) < 2 or any(n >= len(covered) for n in rivals):
                continue
            if low[0] not in covered and 2 * len(covered) < len(items):  # anchors likely from other sentences
                continue
            for item in items:
                new = rels[0].model_copy(update={"object_name": item})
                if key(new) not in seen:
                    seen.add(key(new))
                    added.append(new)
    return relations + added


def _compact(text: str) -> str:
    return re.sub(r"[\W_]+", "", (text or "").lower())


def _grounded(relations: list, chunk: dict) -> list:
    """Drop relations with a name that is neither tagged nor in the chunk text."""
    tagged = {_compact(e.get("text")) for e in chunk.get("entities", [])}
    text = _compact(chunk.get("text"))
    ok = lambda n: bool(_compact(n)) and (_compact(n) in tagged or _compact(n) in text)
    return [r for r in relations if not r.extraction_viable or (ok(r.subject_name) and ok(r.object_name))]


def _tidy(relations: list, chunk: dict) -> list:
    """Expand and complete lists; clear negations the text does not state."""
    return [r.model_copy(update={"negated": False}) if r.negated and not _text_negates(r, chunk) else r
            for r in _complete_lists(_expand_lists(_grounded(relations, chunk)), chunk)]


def extract(chunk: dict, _depth: int = 0) -> ExtractionResult:
    """Extract relations from one chunk, plus the coverage and negation passes."""
    result = _extract_main(chunk, _depth)
    result = result.model_copy(update={"relations": _tidy(result.relations, chunk)})
    if _depth or result.rejected:
        return result
    key = lambda r: (r.subject_name.lower(), r.relation.value if r.relation else "", r.object_name.lower(),
                     bool(r.negated))
    relations, seen = list(result.relations), {key(r) for r in result.relations}
    # sequential: the LLM server holds few long requests
    if _COVERAGE_PASS:
        relations += [r for r in _tidy(_missed_findings(chunk, relations), chunk) if key(r) not in seen]
        seen = {key(r) for r in relations}
    if _NEGATION_PASS:
        relations += [r for r in _expand_lists(_negative_findings(chunk)) if key(r) not in seen]
    return result if len(relations) == len(result.relations) else ExtractionResult(relations=relations)


def _extract_main(chunk: dict, _depth: int = 0) -> ExtractionResult:
    """
    Extract biological relations from one annotated chunk.

    If the LLM response is truncated (token limit hit mid-JSON), the chunk
    is automatically split in half and each half is extracted separately.
    """
    system  = _get_system_prompt(chunk)
    user    = _user_message(chunk)
    messages = [
        {"role": "system", "content": system},
        {"role": "user",   "content": user},
    ]

    last_error = ""
    last_raw   = ""

    # Health-check once before the retry loop
    _server_root = _BASE_URL.rstrip("/").removesuffix("v1").rstrip("/")
    try:
        httpx.get(f"{_server_root}/health", timeout=_HEALTH_TIMEOUT)
    except Exception:
        try:
            httpx.get(f"{_server_root}/v1/models",
                      headers={"Authorization": f"Bearer {_API_KEY}"}, timeout=_HEALTH_TIMEOUT)
        except Exception as _he:
            raise ConnectionError(f"vLLM server unreachable at {_BASE_URL} — {_he}")

    for attempt in range(1, _MAX_RETRIES + 1):
        try:
            # Wall-clock timeout via ThreadPoolExecutor — fires even when the
            # server sends TCP keepalive bytes (unlike httpx read timeout).
            _pool   = concurrent.futures.ThreadPoolExecutor(max_workers=1)
            try:
                response = _kept(messages)
                if response is None:
                    with llm_slot() as url:            # shared with the negation pass and figure reads
                        response = _pool.submit(_completion, list(messages), url).result(timeout=_WALL_TIMEOUT)
                last_raw = response.choices[0].message.content or ""
            except concurrent.futures.TimeoutError:
                _pool.shutdown(wait=False)
                raise TimeoutError(
                    f"LLM did not respond within {_WALL_TIMEOUT}s — server overloaded"
                )
            finally:
                _pool.shutdown(wait=False)

            data          = _parse_json(last_raw)
            raw_relations = data.get("relations", [data])
            return ExtractionResult(relations=_valid_relations(raw_relations))

        except (json.JSONDecodeError, ValidationError, KeyError, TypeError) as exc:
            last_error = str(exc)

            if _is_truncation_error(last_error):
                # Keep what the cut-off reply finished, then read the chunk in smaller parts
                unique = _in_parts(chunk, _depth, _salvage_relations(last_raw))
                if unique:
                    return ExtractionResult(relations=unique)

            if attempt < _MAX_RETRIES:
                messages.append({"role": "assistant", "content": last_raw})
                messages.append({
                    "role":    "user",
                    "content": (
                        f"Your output failed validation (attempt {attempt}/{_MAX_RETRIES}).\n"
                        f"Error: {last_error}\n\n"
                        f"Valid relation values: {_RELATION_VALUES}\n"
                        f"Valid entity type values: {_ENTITY_VALUES}\n\n"
                        "Fix the specific field mentioned and return corrected JSON only."
                    ),
                })

        except TimeoutError as exc:
            last_error = str(exc)
            if attempt < _MAX_RETRIES:
                time.sleep(5 * attempt)
                messages = [
                    {"role": "system", "content": system},
                    {"role": "user",   "content": user},
                ]
            else:
                break

        except Exception as exc:
            last_error = str(exc)
            if not _CONTEXT_ERROR.search(last_error):
                break
            if len(messages) > 2:          # the retry's added turns overflowed the window: ask again without them
                messages = messages[:2]
                continue
            unique = _in_parts(chunk, _depth, [])      # the prompt itself leaves too little room
            if unique:
                return ExtractionResult(relations=unique)
            break

    _log_rejected(chunk, last_error, _MAX_RETRIES)
    return ExtractionResult(
        relations        = [],
        rejected         = True,
        rejection_reason = last_error,
    )


def extract_batch(chunks: list) -> list:
    """
    Extract relations from a list of annotated chunks in parallel.

    Chunks are processed concurrently up to LLM_CHUNK_CONCURRENCY workers
    (default 4, capped by the global LLM_GLOBAL_CONCURRENCY semaphore).

    Saves a per-chunk progress file so the batch can resume from cached
    results if the pipeline restarts mid-run.

    Progress file: data/checkpoints/{doc_id}_layer6_progress.jsonl
    Delete it to force a full re-extraction.
    """
    import json as _json
    import threading as _threading
    import concurrent.futures as _cf

    _WORKERS = int(os.getenv("LLM_CHUNK_CONCURRENCY", "4"))

    doc_id   = (chunks[0].get("document_id", "") if chunks else "")
    from src.pipeline_checkpoint import checkpoint_name
    _safe_id = checkpoint_name(doc_id) if doc_id else "unknown"
    _ckpt_dir = Path(os.getenv("CHECKPOINTS_DIR", "data/checkpoints"))
    _ckpt_dir.mkdir(parents=True, exist_ok=True)
    _progress_path = _ckpt_dir / f"{_safe_id}_layer6_progress.jsonl"
    _file_lock = _threading.Lock()
    _completed: dict = {}
    if _progress_path.exists():
        try:
            for line in _progress_path.read_text(encoding="utf-8").splitlines():
                entry = _json.loads(line)
                _completed[entry["chunk_index"]] = entry["result"]
        except Exception:
            pass

    def _process_one(args):
        i, chunk = args
        chunk_index = chunk.get("chunk_index", i)

        if chunk_index in _completed and not _completed[chunk_index].get("rejected"):   # a rejected one is tried again
            cached    = _completed[chunk_index]
            relations = [BiologicalRelation(**r) for r in cached.get("relations", [])]
            return i, ExtractionResult(
                relations=relations,
                rejected=cached.get("rejected", False),
                rejection_reason=cached.get("rejection_reason"),
            )

        result = extract(chunk)

        try:
            entry = {
                "chunk_index": chunk_index,
                "result": {
                    "relations":        [r.model_dump() for r in result.relations],
                    "rejected":         result.rejected,
                    "rejection_reason": result.rejection_reason,
                }
            }
            with _file_lock:
                with open(_progress_path, "a", encoding="utf-8") as _f:
                    _f.write(_json.dumps(entry) + "\n")
        except Exception:
            pass

        return i, result

    indexed_results = []
    with _cf.ThreadPoolExecutor(max_workers=_WORKERS) as pool:
        for i, result in pool.map(_process_one, enumerate(chunks)):
            indexed_results.append((i, result))

    indexed_results.sort(key=lambda x: x[0])
    results = [r for _, r in indexed_results]

    try:
        _progress_path.unlink(missing_ok=True)
    except Exception:
        pass

    return results
