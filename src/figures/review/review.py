"""Whether a figure fact needs a human: compared with the facts from the paper's text (Layer 8 gate)."""
import os


def review_required(record: dict, text_facts: list = ()) -> bool:
    """Whether a figure fact needs a human, beyond the checks every fact passes (FIGURE_FACTS_REVIEW):
    'conflicting' (default) — only when it contradicts the paper's text; 'uncorroborated' — unless the text
    states the same fact; 'all'; 'none'."""
    if record.get("section") != "figure":
        return False
    mode = os.getenv("FIGURE_FACTS_REVIEW", "conflicting").lower()
    if mode in ("none", "false"):
        return False
    if mode in ("all", "true"):
        return True
    if mode == "uncorroborated":
        return corroborating_fact(record, text_facts) is None
    return conflicting_fact(record, text_facts) is not None


def conflicting_fact(record: dict, text_facts: list):
    """A fact from the paper's text about the same entities with the opposite direction, or the same
    relation with the opposite negation — e.g. a figure misread as 'downregulates' where the text says 'activates'."""
    event = _event_type(record.get("relation"))
    for t in text_facts:
        if t.get("section") == "figure" or not (_same_entity(record, t, "subject") and _same_entity(record, t, "object")):
            continue
        t_event = _event_type(t.get("relation"))
        same_negation = bool(t.get("negated")) == bool(record.get("negated"))
        if (same_negation and (t_event, event) in _opposite_events()) or (not same_negation and t_event == event):
            return t
    return None


def _opposite_events() -> set:
    """(event, event) pairs with opposite meaning, from the taxonomy's OPPOSING_RELATIONS:
    activates/inhibits makes every Positive_regulation relation oppose every Negative_regulation one."""
    from src.schema.taxonomy import OPPOSING_RELATIONS
    return {(_event_type(a), _event_type(b)) for a, b in OPPOSING_RELATIONS.items()}


def _event_type(relation) -> str:
    """The relation's standard BioNLP event type from the taxonomy, else the relation itself."""
    from src.schema.taxonomy import CROSS_SCHEMA_MAP, RelationType
    value = str(getattr(relation, "value", relation))
    try:
        return CROSS_SCHEMA_MAP.get(RelationType(value), {}).get("bionlp") or value
    except ValueError:
        return value


def _verified(cid) -> bool:
    return bool(cid) and not str(cid).startswith("TEXT:") and cid != "NEEDS_REVIEW"


def _names(record: dict, side: str) -> set:
    """The entity's name, its database name and the database's synonyms, as comparable keys."""
    from src.postextraction.name_matching import term_key
    syns = record.get(f"{side}_synonyms") or ""
    syns = syns.split(";") if isinstance(syns, str) else list(syns)
    names = [record.get(f"{side}_name"), record.get(f"{side}_canonical_name"), *syns]
    return {k for k in (term_key(str(n or "")) for n in names) if len(k) >= 2}


def _genus(species: str) -> str:
    """Genus of a species name, common names included ('human' → 'homo')."""
    from src.postextraction.entity_normalization import _genus as genus
    return genus(species)


def _same_entity(a: dict, b: dict, side: str) -> bool:
    """Same ID; or, in the same known species, one molecule under two ID systems (gene vs protein),
    recognised by the databases' own names and synonyms."""
    if not (_verified(a.get(f"{side}_id")) and _verified(b.get(f"{side}_id"))):
        return False
    if a.get(f"{side}_id") == b.get(f"{side}_id"):
        return True
    from src.postextraction.entity_normalization import normalize_species
    sa, sb = (normalize_species(x.get("species") or "").lower() for x in (a, b))
    same = sa == sb if " " in sa and " " in sb else _genus(sa) == _genus(sb)    # species when both name one
    if not (sa and sb and same):
        return False
    from src.postextraction.entity_normalization import _symbol_key
    sa, sb = _symbol_key(a.get(f"{side}_name") or ""), _symbol_key(b.get(f"{side}_name") or "")
    return bool(_names(a, side) & _names(b, side)) or (bool(sa) and sa == sb)     # same symbol: 'RARA' / 'Rara'


def corroborating_fact(record: dict, text_facts: list):
    """A fact from the paper's text with the same entities, the same event type
    and the same negation as this figure fact, or None."""
    if not (_verified(record.get("subject_id")) and _verified(record.get("object_id"))):
        return None
    event = _event_type(record.get("relation"))
    for t in text_facts:
        if (t.get("section") != "figure" and _same_entity(record, t, "subject") and _same_entity(record, t, "object")
                and bool(t.get("negated")) == bool(record.get("negated"))
                and _event_type(t.get("relation")) == event):
            return t
    return None
