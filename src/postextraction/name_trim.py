"""An entity's name without the extra words of its text span ('gene a is' → 'gene'; 'reversibly inhibiting
TACE/ ADAM17' → 'TACE/ ADAM17'; 'CLEC7A ≥' → 'CLEC7A'), before ID lookup and node naming.
1. symbols at the ends; 2. grammar (spaCy parse): a verb that heads the span gives way to its object, and
function words at the ends go; 3. only if what is left is still headed by a verb (not a noun phrase): the LLM picks the name,
which must be words of the span; 'neurons that express GAD67' is a noun phrase and is kept. Tokens with capitals or digits (symbols, 'vitamin A') are never removed."""
import functools
import logging
import os
import re
import sys

logger = logging.getLogger(__name__)

ENABLED = os.getenv("NAME_TRIM", "true").lower() == "true"
_LLM = os.getenv("NAME_TRIM_LLM", "true").lower() == "true"

_EDGE_SYMBOLS = re.compile(r"^[^\w(\[α-ωΑ-Ω]+|[^\w)\]+%'′α-ωΑ-Ω]+$")
_LEAD_DROP = {"DET", "PRON", "ADP", "CCONJ", "SCONJ", "PART", "PUNCT", "AUX", "INTJ"}
_TRAIL_DROP = _LEAD_DROP | {"ADV"}
_CLAUSE_POS = {"VERB", "AUX"}
_OBJECT_DEPS = ("dobj", "obj", "attr", "oprd", "nsubjpass", "nsubj")


def _nlp():
    """The spaCy model with a parser: the one Layer 4 already loaded, else load it once."""
    pre = getattr(sys.modules.get("api.pipeline_utils"), "_preextractor", None)
    for m in getattr(pre, "_models", []) or []:
        if "parser" in m.pipe_names and "tagger" in m.pipe_names:
            return m
    return _load()


@functools.lru_cache(maxsize=1)
def _load():
    import spacy
    return spacy.load(os.getenv("NAME_TRIM_MODEL", os.getenv("NER_MODEL_4", "en_core_sci_lg")))


def _protected(tok) -> bool:
    """A symbol-like token: a digit, or a capital after the first letter, or one capital letter ('A')."""
    t = tok.text
    return any(c.isdigit() for c in t) or any(c.isupper() for c in t[1:]) or (len(t) == 1 and t.isupper())


def _strip_symbols(name: str) -> str:
    return _EDGE_SYMBOLS.sub("", name).strip() or name.strip()


def _grammar(doc):
    """(tokens kept, still a clause) — the object of a heading verb, without function words at the ends."""
    toks = list(doc)
    root = next((t for t in toks if t.head == t), None)
    if root is not None and root.pos_ in _CLAUSE_POS and not _protected(root):
        child = next((c for d in _OBJECT_DEPS for c in root.children if c.dep_ == d), None)
        if child is not None:
            toks = toks[child.left_edge.i: child.right_edge.i + 1]
    while toks and toks[0].pos_ in _LEAD_DROP and not _protected(toks[0]):
        toks = toks[1:]
    while toks and toks[-1].pos_ in _TRAIL_DROP and not _protected(toks[-1]):
        toks = toks[:-1]
    ids = {t.i for t in toks}
    heads = [t for t in toks if t.head.i not in ids or t.head == t]          # the head of what is left
    clause = bool(heads) and heads[0].pos_ in _CLAUSE_POS and not _protected(heads[0])
    return toks, clause                                # a noun with a qualifier clause is a name: kept


def _text(toks) -> str:
    return "".join(t.text_with_ws for t in toks).strip()


def _llm_pick(span: str, sentence: str) -> str:
    """The entity's name as words copied from the span, or '' (never a new name)."""
    from src.llm_client import call_llm, parse_json
    prompt = (
        "A biomedical entity was extracted with extra words around it.\n"
        f"Span: {span}\nSentence: {sentence[:600]}\n\n"
        "Return the noun phrase the span names, copied exactly from the span, with its qualifiers "
        "(the gene, protein, chemical, cell, disease, process...). Drop only the verbs, articles and "
        "clause words around it.\n"
        'Return JSON: {"name": "<name>"}')
    try:
        data = parse_json(call_llm([{"role": "user", "content": prompt}], temperature=0.0, max_tokens=40))
        out = str((data or {}).get("name", "") if isinstance(data, dict) else "").strip().strip("\"'`.").strip()
    except Exception as e:
        logger.warning("name_trim LLM failed for %r: %s", span, e)
        return ""
    return out if out and out.lower() in span.lower() and len(out) < len(span) else ""


@functools.lru_cache(maxsize=8192)
def _clean(name: str, sentence: str) -> str:
    text = _strip_symbols(name)
    if len(text.split()) < 2:
        return text
    try:
        toks, clause = _grammar(_nlp()(text))
    except Exception as e:
        logger.warning("name_trim parse failed for %r: %s", text, e)
        return text
    out = _text(toks) or text
    if clause and _LLM:
        out = _llm_pick(out, sentence) or out
    return out


def clean_name(name: str, sentence: str = "") -> str:
    """The entity's name from its span; unchanged when trimming is off or nothing is extra."""
    if not ENABLED or not name or not name.strip():
        return name
    return _clean(name.strip(), sentence or "")
