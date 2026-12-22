"""An entity's name without the extra words of its text span ('gene a is' → 'gene'; 'reversibly inhibiting
TACE/ ADAM17' → 'TACE/ ADAM17'; 'CLEC7A ≥' → 'CLEC7A'), before ID lookup and node naming.
1. symbols at the ends; 2. grammar (spaCy): articles, prepositions, 'is/was' and the like at the ends go;
brackets and tokens with capitals or digits stay; 3. when the parse is headed by a verb ('reversibly inhibiting
TACE/ ADAM17', but also names spaCy misreads, like 'accelerated aging'), the LLM decides by meaning: the name
unchanged, or the entity's words from the span. Without the LLM such names are left as they are. Tokens with capitals or digits (symbols, 'vitamin A') are never removed."""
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


_PAIRS = {")": "(", "]": "[", "}": "{", "”": "“", "’": "‘", "»": "«", '"': '"'}


def _closes(t: str, before: str) -> bool:
    """A closing bracket or quote whose opener is earlier in the name."""
    return t in _PAIRS and _PAIRS[t] in before


def _keep(tok) -> bool:
    """Never trimmed: symbol-like tokens, capitalised words after the first ('KRAS Signaling Up'),
    brackets, a quote closing one opened in the name."""
    return (_protected(tok) or (tok.i > 0 and tok.text[:1].isupper()) or tok.text in "()[]{}"
            or _closes(tok.text, tok.doc.text[:tok.idx]))


def _drop(tok, pos) -> bool:
    """A function word at an edge: also a stop word or punctuation, so a mistagged noun stays."""
    return tok.pos_ in pos and (tok.is_stop or tok.is_punct) and not _keep(tok)


def _strip_symbols(name: str) -> str:
    out = _EDGE_SYMBOLS.sub("", name).strip() or name.strip()
    rest = name.strip()[len(out):] if name.strip().startswith(out) else ""
    if rest[:1] and _closes(rest[0], out):              # 'of “longevity genes”' keeps its ”
        out += rest[0]
    return out


def _grammar(doc):
    """(tokens kept, still a clause) — the object of a heading verb, without function words at the ends."""
    toks = list(doc)
    while toks and _drop(toks[0], _LEAD_DROP):
        toks = toks[1:]
    while toks and _drop(toks[-1], _TRAIL_DROP):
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
        "A biomedical entity name was extracted from a text span; the span may carry extra words.\n"
        f"Span: {span}\nSentence: {sentence[:600]}\n\n"
        "If the span is already the entity's name (e.g. 'amyotrophic lateral sclerosis', 'accelerated aging'), "
        "return it unchanged. Otherwise return the noun phrase the span names, copied exactly from the span, "
        "with its qualifiers (the gene, protein, chemical, cell, disease, process...); drop only verbs, "
        "adverbs and clause words around it (e.g. 'reversibly inhibiting TACE/ ADAM17' -> 'TACE/ ADAM17'). "
        "Keep words that name its state or kind ('altered intercellular communication', 'disabled macroautophagy').\n"
        'Return JSON: {"name": "<name>"}')
    try:
        data = parse_json(call_llm([{"role": "user", "content": prompt}], temperature=0.0, max_tokens=40))
        out = str((data or {}).get("name", "") if isinstance(data, dict) else "").strip().strip("\"'`.").strip()
    except Exception as e:
        logger.warning("name_trim LLM failed for %r: %s", span, e)
        return ""
    return out if shorter_name(span, out) else ""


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


def shorter_name(old: str, new: str) -> bool:
    """`new` is `old` without extra words: whole words of it, not only a case change, still holding a noun."""
    if not new or len(new) < 2 or new.lower() == old.lower():
        return False
    if not re.search(r"(?<![^\W\d_])%s(?![^\W\d_])" % re.escape(new.lower()), old.lower()):   # not inside a word
        return False
    try:
        return any(t.pos_ in ("NOUN", "PROPN", "NUM", "X") or _protected(t) for t in _nlp()(new))
    except Exception:
        return True


def clean_name(name: str, sentence: str = "") -> str:
    """The entity's name from its span; unchanged when trimming is off or nothing is extra."""
    if not ENABLED or not name or not name.strip():
        return name
    return _clean(name.strip(), sentence or "")
