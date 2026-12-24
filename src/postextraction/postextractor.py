"""Layer 7 — post-extraction orchestrator; runs all 7 steps on Layer 6 output."""
import os
from src.schema.pydantic_model import BiologicalRelation, ExtractionResult
from src.postextraction import (
    entity_normalization,
    deduplication,
    contradiction_detection,
    cross_chunk_linking,
    two_pass_resolution,
    semantic_validation,
    atomspace_alignment,
    concept_alignment,
    fact_alignment,
)


from src.postextraction.confidence_scorer import score as _score_confidence

from src.schema.taxonomy import CROSS_SCHEMA_MAP, TAXONOMY, EntityType, RelationType
from src.postextraction import staging

# What each relation's object may be (taxonomy ranges), and each relation's direction (BioNLP event type)
_RANGE = {rel.value: {t.value for t in entry["range"]} for rel, entry in TAXONOMY.items() if entry.get("range")}
_EVENT = {rel.value: (m or {}).get("bionlp") for rel, m in CROSS_SCHEMA_MAP.items()}


def _swap_sides(r: dict) -> None:
    for k in [k for k in r if k.startswith("subject_")]:
        o = "object_" + k[len("subject_"):]
        r[k], r[o] = r.get(o), r.get(k)


def fit_relation_targets(records: list) -> tuple:
    """A target outside its relation's range (taxonomy): swap the sides if the subject fits, else take the
    relation with the same direction whose range fits most narrowly; with none, the fact is discarded. Returns (moved, discarded)."""
    moved = discarded = 0
    for r in records:
        rel = r.get("relation")
        rel_val = rel.value if hasattr(rel, "value") else rel
        obj_type = r.get("object_type", "")
        allowed = _RANGE.get(rel_val)
        if not allowed or obj_type in allowed or obj_type in ("OTHER", ""):
            continue
        if r.get("subject_type") in allowed:                 # written backwards: the subject is the target
            _swap_sides(r)
            moved += 1
            continue
        fit = min((x for x, rng in _RANGE.items()                # same direction; the narrowest range that fits
                   if obj_type in rng and _EVENT.get(x) and _EVENT.get(x) == _EVENT.get(rel_val)),
                  key=lambda x: len(_RANGE[x]), default=None)
        if fit:
            r["relation"] = fit
            moved += 1
        else:
            r["invalid_reason"] = f"'{rel_val}' does not take a {obj_type.lower()} as its target (taxonomy range)"
            r["invalid_for"] = [rel_val, obj_type]          # a later correction of either clears it
            discarded += 1
    return moved, discarded

def _one_entity(a: str, a_id: str, b: str, b_id: str) -> bool:
    """Two different names for one entity: the same ontology ID, or one is the other's abbreviation
    (Schwartz & Hearst: 'RTD-1' ↔ 'rhesus theta-defensin-1'). The same name twice is not this case:
    'TP53 regulates TP53' is self-regulation."""
    import re
    from src.postextraction.entity_normalization import _long_form
    from src.postextraction.fact_alignment import _resolved
    key = lambda s: re.sub(r"[^a-z0-9]", "", s.lower())
    if not a or not b or key(a) == key(b):
        return False
    if _resolved(a_id) and a_id == b_id:
        return True
    short, long = sorted((a.strip(), b.strip()), key=len)
    found = _long_form(short, long)
    if not found or key(found) != key(long):
        return False
    head = long.rsplit(maxsplit=1)[0] if " " in long else ""
    return not (head and _long_form(short, head))      # 'IL6' fits 'interleukin 6' alone: not 'interleukin 6 receptor'


def drop_self_relations(records: list) -> tuple:
    """Drop facts whose two sides are one entity under two names ('RTD-1 part_of rhesus theta-defensin-1'):
    they state nothing. Returns (kept records, number dropped)."""
    kept = [r for r in records if not _one_entity(str(r.get("subject_name") or ""), str(r.get("subject_id") or ""),
                                                  str(r.get("object_name") or ""), str(r.get("object_id") or ""))]
    return kept, len(records) - len(kept)


def _biolink_kind(*classes: str) -> set:
    """Entity types whose Biolink class descends from any of these Biolink classes."""
    from src.schema.biolink_generated import ANCESTORS, ENTITY_CLASS
    return {t for t, c in ENTITY_CLASS.items() if set(ANCESTORS.get(c, [c])) & set(classes)}


_ORGANISMS = _biolink_kind("organism taxon", "population of individual organisms", "individual organism")
_CONDITIONS = _biolink_kind("disease", "pathological process", "clinical finding")
_EFFECT_RELATIONS = {r.value for r in RelationType if _EVENT.get(r.value) in ("Positive_regulation", "Negative_regulation",
                                                                               "Regulation")} | {"causes", "participates_in"}


def organism_traits(records: list) -> int:
    """An organism or population as the agent of its own trait ('guppy promotes mortality') has that trait."""
    n = 0
    for r in records:
        rel = getattr(r.get("relation"), "value", r.get("relation"))
        if (r.get("subject_type") in _ORGANISMS and rel in _EFFECT_RELATIONS
                and r.get("object_type") not in _CONDITIONS | _ORGANISMS):
            r["relation"] = RelationType.HAS_PHENOTYPE.value
            n += 1
    return n


def _compute_confidence(relation, chunk: dict,
                        all_chunks = None) -> tuple:
    """
    Return (score, channels_dict).

    Low C5 = inferred from weak textual evidence, which is honest and correct.
    """
    from src.postextraction.confidence_scorer import explain as _explain

    result = _explain(
        subject_name   = relation.subject_name,
        object_name    = relation.object_name,
        negated        = relation.negated,
        llm_confidence = relation.confidence,
        section        = chunk.get("section", "unknown"),
        text           = chunk.get("text", ""),
        relation       = getattr(relation.relation, "value", str(relation.relation)),
        reasoning      = relation.reasoning or "",
    )
    return result["final_score"], result["channels"]


def _relation_to_record(
    relation: "BiologicalRelation",
    chunk: dict,
    all_chunks = None,
) -> dict:
    """Flatten a BiologicalRelation + chunk metadata into one flat record dict."""
    return {
        "subject_name":  relation.subject_name,
        "subject_type":  relation.subject_type,
        "relation":      relation.relation,
        "object_name":   relation.object_name,
        "object_type":   relation.object_type,
        "negated":       relation.negated,
        "confidence":    (_conf_score := _compute_confidence(relation, chunk, all_chunks))[0],
        "confidence_channels": _conf_score[1],                  # C1-C5 breakdown for display
        "llm_confidence": relation.confidence,                  # preserve LLM value for audit
        "reasoning":     relation.reasoning,
        "species":       relation.species,
        "tissue":        relation.tissue,
        "condition":     relation.condition,
        "effect_size":   relation.effect_size,
        "source":        getattr(relation, "source", "study"),
        "evidence":      getattr(relation, "evidence", "measured"),
        "document_id":   chunk.get("document_id", ""),
        "source_name":   chunk.get("source_name", ""),
        "source_url":    chunk.get("source_url",  ""),
        "section":       chunk.get("section",     "unknown"),
        "chunk_index":   chunk.get("chunk_index", 0),
        # Multi-chunk papers share the same document_id, so text_by_doc[doc_id]
        # would be overwritten by the LAST chunk — causing all earlier relations
        # to be validated against the wrong text and rejected as hallucinations.
        "_chunk_text":   chunk.get("text", ""),
        "figure":        chunk.get("figure"),                   # set when read from a figure
        "subject_id":          None,
        "subject_id_source":   None,
        "subject_needs_review":False,
        "object_id":           None,
        "object_id_source":    None,
        "object_needs_review": False,
        "is_duplicate":        False,
        "triple_id":           None,
        "is_contradiction":    False,
        "flagged_for_review":  False,
        "review_reason":       "",
        "is_semantically_valid": None,
        "validation_verdict":  "",
        "alignment_action":    "",
    }


def _renormalize_renamed(fixed: dict, original: dict, context: str) -> None:
    """Re-normalize entities renamed by a repair."""
    from src.postextraction.name_matching import term_key
    for side in ("subject", "object"):
        new_name = str(fixed.get(f"{side}_name") or "")
        if term_key(new_name) == term_key(str(original.get(f"{side}_name") or "")):
            continue
        etype = getattr(fixed.get(f"{side}_type"), "value", fixed.get(f"{side}_type")) or "OTHER"
        norm = entity_normalization.normalize_entity(new_name, etype, context=context)
        fixed[f"{side}_id"]             = norm["canonical_id"]
        fixed[f"{side}_canonical_name"] = norm.get("canonical_name", "")
        fixed[f"{side}_id_source"]      = norm.get("id_source", "")
        fixed[f"{side}_needs_review"]   = norm.get("needs_review", True)
        fixed[f"{side}_source_url"]     = norm.get("source_url", "")
        fixed[f"{side}_synonyms"]       = norm.get("synonyms", "")
        fixed[f"{side}_non_canonical"]  = entity_normalization._non_canonical_reason(
            new_name, norm["canonical_id"], norm.get("canonical_name", ""))


def process(
    extraction_pairs: list,
    verbose: bool = False,
    step_cb=None,
    batch_cb=None,
    resume_from_step: int = 1,
    preloaded_records: list = None,
    preloaded_validated: list = None,
    step_save_cb=None,
) -> list:
    """Run all 7 Layer 7 steps on the output of Layer 6.

    resume_from_step: skip steps below this number (1 = run all).
    preloaded_records: records saved after step 1 — used when resume_from_step >= 2.
    preloaded_validated: records saved after step 6 — used when resume_from_step >= 7.
    step_save_cb: callable(step, data) called after steps 1 and 6 so caller can checkpoint.
    """
    def log(msg: str):
        if verbose:
            print(f"  [Layer 7] {msg}")

    def detail(msg: str):
        """Show per-entity / per-record detail — indented under the step."""
        if verbose:
            print(f"  [Layer 7]   {msg}")

    # ── Flatten extraction results into flat records ───────────────
    raw_records = []
    text_by_doc = {}   # {document_id: chunk_text} — used by two-pass resolver

    # Collect all chunks for cross-chunk sentence search in confidence scoring
    all_chunks = [chunk for _, chunk in extraction_pairs]

    # Build (document_id, chunk_index) → chunk lookup to avoid O(N²) scan in Step 1
    _chunk_map: dict = {}
    for result, chunk in extraction_pairs:
        doc_id = chunk.get("document_id", "")
        if doc_id:
            text_by_doc[doc_id] = chunk.get("text", "")
            _chunk_map[(doc_id, chunk.get("chunk_index", 0))] = chunk

        for relation in result.relations:
            if relation.extraction_viable:
                raw_records.append(_relation_to_record(relation, chunk, all_chunks))

    log(f"{len(raw_records)} viable relations to process")

    if not raw_records and not preloaded_records and not preloaded_validated:
        return []

    # ── Step 1: Entity Normalization ──────────────────────────────
    if resume_from_step <= 1:
        if step_cb: step_cb(1, "Entity Normalization", f"{len(raw_records)} relations")
        log("Step 1 — Entity Normalization")
        entity_normalization.reset_document_cache()   # one ID per concept within this paper
        entity_normalization.remember_organism_mentions(all_chunks)
        _n_total = len(raw_records)

        def _progress(done, total):
            if done % 5 == 0 or done == total:
                if step_cb: step_cb(1, "Entity Normalization", f"{done}/{total} normalized")
                log(f"  Entity normalization: {done}/{total} records")

        records = entity_normalization.normalize_records_parallel(
            raw_records,
            lambda rec: _chunk_map.get((rec["document_id"], rec.get("chunk_index", 0)), {}),
            workers=int(os.getenv("NORMALIZATION_WORKERS", "8")),
            progress=_progress,
            notify=lambda msg: step_cb(1, "Entity Normalization", msg) if step_cb else log(msg),
        )
        for norm in records:
            s_id  = norm.get("subject_id", "?")
            s_src = norm.get("subject_id_source", "?")
            o_id  = norm.get("object_id", "?")
            o_src = norm.get("object_id_source", "?")
            s_flag = " ⚠ NEEDS REVIEW" if norm.get("subject_needs_review") else ""
            o_flag = " ⚠ NEEDS REVIEW" if norm.get("object_needs_review") else ""
            detail(f"Subject : [{norm['subject_name']}] ({norm['subject_type']})"
                   f" → {s_id}  [via {s_src}]{s_flag}")
            detail(f"Object  : [{norm['object_name']}] ({norm['object_type']})"
                   f" → {o_id}  [via {o_src}]{o_flag}")
            detail(f"Relation: {norm['relation']}")
            detail("")

        n_resolved = sum(1 for r in records if not (r.get("subject_needs_review") or r.get("object_needs_review")))
        n_review   = sum(1 for r in records if r.get('subject_needs_review') or r.get('object_needs_review'))
        log(f"  → {n_resolved} fully resolved | {n_review} need review")
        if step_save_cb:
            step_save_cb(1, records)
    else:
        records = list(preloaded_records or [])
        if step_cb: step_cb(1, "Entity Normalization", f"checkpoint loaded ({len(records)} records)")
        log(f"Step 1 — Entity Normalization: skipped (checkpoint, {len(records)} records)")

    # ── Step 1b: Meaning check — each ID must mean what the authors mean ──────
    if resume_from_step <= 2 and records:
        from src.postextraction import meaning_check
        if meaning_check.ENABLED:
            import time as _t1b
            _t0 = _t1b.time()
            if step_cb: step_cb(1, "Meaning check", "checking that each ID means what the paper means")
            _st = meaning_check.run(records, log)
            _msg = (f"Meaning check: {_st['checked']} concept(s) checked — {_st['kept']} kept, "
                    f"{_st['replaced']} replaced, {_st['unresolved']} left without an ID"
                    + (f", {_st['unverified']} not checked (ontology service unreachable)" if _st.get("unverified") else "")
                    + f" ({_t1b.time() - _t0:.0f}s)")
            if step_cb: step_cb(1, "Meaning check", _msg)
            log(_msg)

    # ── Step 1c: facts read from figures, checked against the paper's text by meaning ──
    if resume_from_step <= 2 and records:
        from src.figures.vision import text_check
        from src.figures.vision.reader import amount_if_holder_record
        for r in records:
            if r.get("section") == "figure":
                amount_if_holder_record(r)                 # subject types are final only now
        if text_check.ENABLED and any(r.get("section") == "figure" for r in records):
            _paper = " ".join(c.get("text", "") for c in all_chunks if c.get("section") != "figure")
            _fc = text_check.check(records, _paper)
            _msg = (f"Figure facts vs text: {_fc['checked']} checked — {_fc['supported']} supported, "
                    f"{_fc['contradicted']} contradicted (rejected), {_fc['unaddressed']} not addressed by the text")
            if step_cb: step_cb(1, "Figure facts vs text", _msg)
            log(_msg)

    # ── Step 1d: direction of reversed / restored findings ──
    if resume_from_step <= 2 and records:
        from src.postextraction import reversal_check
        _texts: dict = {}
        for c in all_chunks:                          # chunk numbers restart in each section
            k = f"{c.get('section')}|{c.get('chunk_index')}"
            _texts[k] = (_texts.get(k, "") + " " + c.get("text", "")).strip()
        _n_rev = reversal_check.check(records, _texts)
        if _n_rev:
            log(f"  → {_n_rev} reversed/restored finding(s) given the direction the paper states")

    # ── Relation / subject-type constraint check ──────────────────────────────
    # has_phenotype requires a molecular subject; has_symptom requires a disease/condition.
    # Correct mismatches deterministically — taxonomy states this outright.
    _MOLECULAR_SUBJECT_TYPES = {
        "GENE", "GENOMIC_VARIANT", "SEQUENCE_VARIANT", "STRUCTURAL_VARIANT",
        "TRANSCRIPT", "EXON", "NON_CODING_RNA", "PROTEIN", "HAPLOTYPE", "GENOTYPE",
        "MICRO_RNA", "SI_RNA", "SMALL_MOLECULE", "DRUG", "TREATMENT",
        "CLINICAL_INTERVENTION", "EXPERIMENTAL_FACTOR",
    }
    _CONDITION_SUBJECT_TYPES = {"DISEASE", "CANCER"}

    n_relation_fixed = 0
    for r in records:
        rel = r.get("relation")
        rel_val = rel.value if hasattr(rel, "value") else rel
        subj_type = r.get("subject_type", "")
        if rel_val == "has_phenotype" and subj_type in _CONDITION_SUBJECT_TYPES:
            r["relation"] = "has_symptom"
            n_relation_fixed += 1
        elif rel_val == "has_symptom" and subj_type in _MOLECULAR_SUBJECT_TYPES:
            r["relation"] = "has_phenotype"
            n_relation_fixed += 1
    if n_relation_fixed:
        log(f"  → {n_relation_fixed} relation(s) corrected: has_phenotype/has_symptom "
            f"didn't match subject's entity type")

    n_target_fixed, n_target_flagged = fit_relation_targets(records)
    n_traits = organism_traits(records)
    if n_traits:
        log(f"  → {n_traits} organism trait(s) stated as has_phenotype")
    if n_target_fixed or n_target_flagged:
        log(f"  → relation targets checked against the taxonomy: {n_target_fixed} moved to the relation of the same "
            f"direction that fits, {n_target_flagged} with no fitting relation discarded")

    # ── Entity ontology gate — flag non-biomedical triples ────────────────────
    # A triple is considered non-biomedical if BOTH subject and object fail to
    # resolve to any recognized ontology (both get TEXT: slugs or NEEDS_REVIEW).
    # This catches app-analytics relations like:
    #   "number of downloads → associates_with → rating score"
    # while keeping valid triples where at least one entity has an ontology ID.
    def _has_ontology_id(entity_id: str) -> bool:
        """True for a real ontology-prefixed ID (PREFIX:value); False for TEXT:/NEEDS_REVIEW/empty."""
        if not entity_id or entity_id == "NEEDS_REVIEW" or entity_id.startswith("TEXT:"):
            return False
        return ":" in entity_id

    from src.postextraction import local_concepts
    _n_local = local_concepts.mark(records, " ".join(c.get("text", "") for c in all_chunks),
                                   " ".join(c.get("text", "") for c in all_chunks if c.get("section") != "figure"))
    if _n_local:
        log(f"  → {_n_local} names without an ontology ID given a local ID")

    # ── Concept alignment ───────────────────────────────────────────
    # Merge same-concept entities that normalized to different IDs across sentences.
    if step_cb: step_cb(1, "Entity Normalization", "aligning near-duplicate concepts")
    log("  Concept alignment — merging same-concept entities across mentions")
    records = concept_alignment.align_concepts(records)
    records, _n_self = drop_self_relations(records)
    if _n_self:
        log(f"  → {_n_self} fact(s) dropped: both sides are one entity under two names")
    log("  KG alignment — reusing existing nodes for the same concepts")
    records = atomspace_alignment.align_with_kg(records)

    # Both sides still without an ID once alignment had its chance: not biomedical, or not groundable.
    n_flagged_non_bio = 0
    for r in records:
        if r.get("flagged_for_review"):
            continue   # already flagged — don't double-flag
        s_id = r.get("subject_id", "")
        o_id = r.get("object_id",  "")
        s_ok = _has_ontology_id(s_id) or bool(r.get("subject_local_id") and r.get("subject_alignment"))
        o_ok = _has_ontology_id(o_id) or bool(r.get("object_local_id") and r.get("object_alignment"))
        if not s_ok and not o_ok:                       # a local ID shared with the KG counts as grounded
            r["flagged_for_review"] = True
            r["review_reason"] = (
                f"Neither entity resolved to a recognized biomedical ontology ID "
                f"(subject_id={s_id!r}, object_id={o_id!r}). "
                f"Triple may involve non-biomedical entities (e.g. app metrics, "
                f"social features, download counts)."
            )
            n_flagged_non_bio += 1
            log(f"  ⚠ Non-biomedical entities — flagged for review: "
                f"[{r.get('subject_name','')}] → [{r.get('object_name','')}]")

    if n_flagged_non_bio:
        log(f"  → {n_flagged_non_bio} triple(s) flagged: both entities lack ontology IDs")

    log("  Fact alignment — one edge per claim")
    records = fact_alignment.align_facts(records)
    records = fact_alignment.align_facts_with_kg(records)

    # ── Step 2: Deduplication ─────────────────────────────────────
    if step_cb: step_cb(2, "Deduplication", "")
    log("Step 2 — Deduplication")
    deduped = []
    for r in records:
        result = deduplication.deduplicate(r)
        deduped.append(result)
        status = "DUPLICATE — confidence updated" if result.get("is_duplicate") else "NEW — inserted"
        detail(f"[{r['subject_name']}] -{r['relation']}→ [{r['object_name']}]  →  {status}"
               f"  (confidence={r.get('confidence',0):.2f})")
    records = deduped
    new_count  = sum(1 for r in records if not r.get("is_duplicate"))
    dupl_count = sum(1 for r in records if r.get("is_duplicate"))
    log(f"  → {new_count} new triples | {dupl_count} duplicates (confidence updated)")

    # ── Step 3: Contradiction Detection ──────────────────────────
    if step_cb: step_cb(3, "Contradiction Detection", "")
    log("Step 3 — Contradiction Detection")
    checked = []
    for r in records:
        result = contradiction_detection.check_contradiction(r)
        checked.append(result)
        if result.get("is_contradiction"):
            detail(f"CONTRADICTION: [{r['subject_name']}] -{r['relation']}→ [{r['object_name']}]")
            detail(f"  reason: {result.get('review_reason','')[:100]}")
        else:
            from src.schema.taxonomy import OPPOSING_RELATIONS, RelationType
            try:
                rel_enum = RelationType(r.get("relation",""))
                opposite = OPPOSING_RELATIONS.get(rel_enum)
                opp_str  = f"'{opposite.value}'" if opposite else "none defined"
            except ValueError:
                opp_str = "?"
            detail(f"[{r['subject_name']}] -{r['relation']}→ [{r['object_name']}]"
                   f"  — opposite={opp_str}  ✓ no conflict found")
    records = contradiction_detection.prefer_text_over_figures(checked, records)
    contra_count = sum(1 for r in records if r.get("is_contradiction"))
    log(f"  → {contra_count} contradictions flagged for human review")

    # ── Step 4: Cross-Chunk Linking ───────────────────────────────
    if step_cb: step_cb(4, "Cross-Chunk Linking", "")
    log("Step 4 — Cross-Chunk Linking")
    records = cross_chunk_linking.link_within_paper(records)
    for r in records:
        linked = r.get("linked_indices_in_paper", [])
        total  = r.get("paper_relation_count", 1)
        if linked:
            detail(f"[{r['subject_name']}] -{r['relation']}→ [{r['object_name']}]"
                   f"  — linked to {len(linked)} other relation(s) in same paper"
                   f"  ({total} total in paper)")
        else:
            detail(f"[{r['subject_name']}] -{r['relation']}→ [{r['object_name']}]"
                   f"  — no shared entities with other relations in this paper")
    log(f"  → {len(records)} records after within-paper dedup and linking")

    # ── Step 5: Two-Pass Resolution ───────────────────────────────
    unresolved = sum(1 for r in records
                     if r.get("subject_id") == "NEEDS_REVIEW"
                     or r.get("object_id")  == "NEEDS_REVIEW")
    if unresolved:
        log(f"Step 5 — Two-Pass Resolution ({unresolved} unresolved)")
        for r in records:
            if r.get("subject_id") == "NEEDS_REVIEW":
                detail(f"Unresolved SUBJECT: [{r['subject_name']}] ({r['subject_type']})"
                       f" — sending to LLM for resolution")
            if r.get("object_id") == "NEEDS_REVIEW":
                detail(f"Unresolved OBJECT : [{r['object_name']}] ({r['object_type']})"
                       f" — sending to LLM for resolution")
        records = two_pass_resolution.resolve(records, text_by_doc)
        for r in records:
            if r.get("subject_id") not in ("NEEDS_REVIEW", None):
                detail(f"  [{r['subject_name']}] → now resolved to: {r['subject_id']}")
            if r.get("object_id") not in ("NEEDS_REVIEW", None):
                detail(f"  [{r['object_name']}] → now resolved to: {r['object_id']}")
        still_unresolved = sum(1 for r in records
                               if r.get("subject_id") == "NEEDS_REVIEW"
                               or r.get("object_id")  == "NEEDS_REVIEW")
        log(f"  → {unresolved - still_unresolved} resolved | {still_unresolved} still unresolved")
    else:
        log("Step 5 — Two-Pass Resolution (skipped — all entities resolved)")

    # ── Step 6: Semantic Validation (batched + parallel) ─────────────────────
    if resume_from_step >= 7:
        records = list(preloaded_validated or [])
        if step_cb: step_cb(6, "Semantic Validation", f"checkpoint loaded ({len(records)} records)")
        log(f"Step 6 — Semantic Validation: skipped (checkpoint, {len(records)} records)")
    else:
        from src.postextraction.semantic_validation import _BATCH_SIZE, _BATCH_WORKERS, validate_batch as _vbatch
        log("Step 6 — Semantic Validation")
        log(f"  Batch size: {_BATCH_SIZE} relations/call  ·  Workers: {_BATCH_WORKERS} parallel calls")

        active = [r for r in records if not r.get("is_contradiction")]

        from collections import defaultdict
        by_chunk: dict = defaultdict(list)
        for r in active:
            chunk_text = r.get("_chunk_text") or text_by_doc.get(r.get("document_id", ""), "")
            by_chunk[chunk_text].append((r, chunk_text))

        batches = []
        for chunk_text, chunk_pairs in by_chunk.items():
            for i in range(0, len(chunk_pairs), _BATCH_SIZE):
                batches.append(chunk_pairs[i:i+_BATCH_SIZE])

        if step_cb: step_cb(6, "Semantic Validation (LLM)",
                            f"{len(active)} relations → {len(batches)} batch(es)")
        log(f"  {len(active)} relations → {len(batches)} batch(es) grouped by chunk")

        import concurrent.futures
        validated_map: dict = {}

        def _run_batch(idx_batch):
            idx, batch = idx_batch
            results = _vbatch(batch)
            return idx, batch, results

        done_batches = [0]
        with concurrent.futures.ThreadPoolExecutor(max_workers=_BATCH_WORKERS) as pool:
            futures = [pool.submit(_run_batch, (i, b)) for i, b in enumerate(batches)]
            for future in concurrent.futures.as_completed(futures):
                idx, batch, results = future.result()
                for (record, _), result in zip(batch, results):
                    validated_map[id(record)] = result
                done_batches[0] += 1
                n_valid_batch = sum(1 for r in results if r.get('validation_verdict') == 'VALID')
                if batch_cb:
                    batch_cb(done_batches[0], len(batches), n_valid_batch)
                log(f"  Batch {idx+1}/{len(batches)} complete — "
                    f"{n_valid_batch} VALID · "
                    f"{sum(1 for r in results if r.get('validation_verdict')=='REJECT')} REJECT")

        validated = []
        for record in records:
            if record.get("is_contradiction"):
                validated.append({**record, "validation_verdict": "SKIPPED",
                                  "validation_reasoning": "already contradiction-flagged"})
            else:
                validated.append(validated_map.get(id(record), {
                    **record, "validation_verdict": "SKIPPED",
                    "validation_reasoning": "not processed"
                }))

        for result in validated:
            verdict  = result.get("validation_verdict", "SKIPPED")
            name     = f"[{result.get('subject_name','')}] -{result.get('relation','')}→ [{result.get('object_name','')}]"
            issues_by_dim = {}
            for iss in result.get("validation_issues", []):
                if ": " in iss:
                    dim_name, desc = iss.split(": ", 1)
                    issues_by_dim[dim_name.lower()] = desc
            detail(name)
            dim_map = [
                ("val_subject_correct",  "subject  "),
                ("val_object_correct",   "object   "),
                ("val_relation_correct", "relation "),
                ("val_negation_correct", "negation "),
                ("val_support_strong",   "support  "),
            ]
            for key, label in dim_map:
                ok     = result.get(key, True)
                sym    = "✓" if ok else "✗"
                issue  = issues_by_dim.get(label.strip(), "")
                status = issue[:70] if issue else ("OK" if ok else "FAILED")
                detail(f"  {sym} {label}: {status}")
            reason = result.get("validation_reasoning", "")[:120]
            detail(f"  → verdict: {verdict}  —  {reason}")
            if result.get("suggested_correction"):
                detail(f"  → suggested: {result['suggested_correction'][:80]}")
            detail("")

        # ── REJECT retry ────────────────────────────────────────────
        _MAX_FIX_RETRIES = 2
        rejects = [(i, r) for i, r in enumerate(validated)
                   if r.get("validation_verdict") == "REJECT"
                   and r.get("suggested_correction")]

        if rejects:
            log(f"  Attempting LLM correction on {len(rejects)} REJECT(s)…")
            if step_cb: step_cb(6, "REJECT retry", f"{len(rejects)} record(s) — LLM re-validation")
            import sys as _sys
            _sys.stderr.write(f"[Layer 7] REJECT retry — {len(rejects)} record(s) to fix (up to {_MAX_FIX_RETRIES} LLM calls each)\n")
            _sys.stderr.flush()
            from src.extraction.extractor import _get_system_prompt, _parse_json, _client, _RELATION_VALUES, _ENTITY_VALUES
            from src.schema.pydantic_model import BiologicalRelation as _BR

            def _fix(list_idx, rec):
                chunk_text = rec.get("_chunk_text", "")
                if not chunk_text:
                    return
                current = rec
                for attempt in range(1, _MAX_FIX_RETRIES + 1):
                    reason     = current.get("validation_reasoning", "")[:300]
                    correction = current.get("suggested_correction", "")[:300]
                    fix_user = (
                        f"SECTION: {rec.get('section','unknown')}\n\n"
                        f"TEXT:\n{chunk_text}\n\n"
                        f"PREVIOUS EXTRACTION WAS REJECTED:\n"
                        f"  Subject : {rec.get('subject_name','')}\n"
                        f"  Relation: {rec.get('relation','')}\n"
                        f"  Object  : {rec.get('object_name','')}\n\n"
                        f"REJECTION REASON: {reason}\n"
                        f"SUGGESTED CORRECTION: {correction}\n\n"
                        f"Please provide the corrected extraction as JSON. "
                        f"Use ONLY valid relation values: {_RELATION_VALUES[:300]}…\n"
                        f"Return JSON only — same 13-field format as before."
                    )
                    try:
                        from src.llm_client import call_llm as _call_llm_post
                        raw  = _call_llm_post(
                            messages=[
                                {"role": "system", "content": _get_system_prompt()},
                                {"role": "user",   "content": fix_user},
                            ],
                            model=os.getenv("LLM_MODEL", "gemma4"),
                            temperature=0.0,
                            max_tokens=int(os.getenv("LLM_OUTPUT_TOKENS", "2048")),
                        )
                        data = _parse_json(raw)
                        rels = data.get("relations", [data])
                        fixed_rel = next(
                            (_BR(**r) for r in rels if r.get("extraction_viable", True)), None
                        )
                        if not fixed_rel:
                            break
                        fixed_record = dict(rec)
                        fixed_record["subject_name"] = fixed_rel.subject_name
                        fixed_record["subject_type"] = fixed_rel.subject_type
                        fixed_record["relation"]     = fixed_rel.relation
                        fixed_record["object_name"]  = fixed_rel.object_name
                        fixed_record["object_type"]  = fixed_rel.object_type
                        fixed_record["negated"]      = fixed_rel.negated
                        fixed_record["reasoning"]    = fixed_rel.reasoning
                        _renormalize_renamed(fixed_record, rec, chunk_text)
                        re_validated = semantic_validation.validate(fixed_record, chunk_text)
                        new_verdict  = re_validated.get("validation_verdict", "REJECT")
                        log(f"    Fix attempt {attempt}/{_MAX_FIX_RETRIES}: {new_verdict}")
                        if new_verdict in ("VALID", "REVIEW"):
                            re_validated["_fix_attempts"] = attempt
                            validated[list_idx] = re_validated
                            break
                        current = re_validated
                    except Exception as exc:
                        log(f"    Fix attempt {attempt} failed: {exc}")
                        break

            import concurrent.futures as _cf
            with _cf.ThreadPoolExecutor(max_workers=min(len(rejects), _BATCH_WORKERS)) as _pool:
                list(_pool.map(lambda x: _fix(*x), rejects))   # records are independent

        # ── Second opinion on REVIEW/SKIPPED ──
        n_second = sum(1 for r in validated if r.get("validation_verdict") in ("REVIEW", "SKIPPED")
                       and not r.get("is_contradiction"))
        if n_second:
            log(f"  Second opinion on {n_second} REVIEW/SKIPPED record(s)…")
            if step_cb: step_cb(6, "Second opinion", f"{n_second} record(s)")
            validated, n_changed = semantic_validation.second_opinions(
                validated,
                lambda r: r.get("_chunk_text") or text_by_doc.get(r.get("document_id", ""), ""),
                workers=_BATCH_WORKERS,
            )
            log(f"    → {n_changed} verdict(s) settled by the second opinion")

        records = validated
        valid_count  = sum(1 for r in records if r.get("validation_verdict") == "VALID")
        review_count = sum(1 for r in records if r.get("validation_verdict") == "REVIEW")
        reject_count = sum(1 for r in records if r.get("validation_verdict") == "REJECT")
        skip_count   = sum(1 for r in records if r.get("validation_verdict") == "SKIPPED")
        log(f"  → VALID={valid_count} | REVIEW={review_count} | REJECT={reject_count} | SKIPPED={skip_count}")
        if step_save_cb:
            step_save_cb(6, records)

    # ── Step 7: Atomspace Alignment ───────────────────────────────
    if step_cb: step_cb(7, "Atomspace Alignment", "")
    log("Step 7 — Atomspace Alignment")
    records = atomspace_alignment.align(records)
    for r in records:
        action   = r.get("alignment_action", "?")
        s_exists = r.get("subject_node_exists", False)
        o_exists = r.get("object_node_exists",  False)
        s_mark   = "EXISTS" if s_exists else "NEW"
        o_mark   = "EXISTS" if o_exists else "NEW"
        detail(f"[{r.get('subject_name','')}] ({r.get('subject_id','')})  →  {s_mark}")
        detail(f"[{r.get('object_name', '')}] ({r.get('object_id', '')})  →  {o_mark}")
        detail(f"  action: {action}")
        detail("")
    new_nodes = sum(1 for r in records if r.get("alignment_action") == "both_new")
    connect   = sum(1 for r in records if r.get("alignment_action") == "connect_existing")
    partial   = sum(1 for r in records if r.get("alignment_action") == "create_one_new")
    log(f"  → {connect} connect existing | {partial} one new node | {new_nodes} both new")

    log(f"Layer 7 complete — {len(records)} records ready for Layer 8")

    # Verdicts are assigned after dedup; backfill flagged_for_review so Layer 8 skips REJECT/REVIEW triples.
    import os as _os_sync, sqlite3 as _sq_sync
    _staging_path = staging.path()
    if _staging_path:
        try:
            with _sq_sync.connect(_staging_path) as _sc:
                for r in records:
                    tid = r.get("triple_id")
                    if not tid:
                        continue
                    verdict = r.get("validation_verdict", "")
                    if verdict in ("REJECT", "REVIEW") or r.get("is_contradiction"):
                        flagged = 1
                    else:
                        flagged = 1 if r.get("flagged_for_review") else 0
                    reason = r.get("review_reason") or (r.get("validation_reasoning") or "")[:500]
                    _sc.execute(
                        "UPDATE triples SET flagged_for_review=?, review_reason=? WHERE id=?",
                        (flagged, reason, tid)
                    )
        except Exception as exc:
            log(f"Failed to sync review flags to staging DB at {_staging_path}: {exc}")

    for r in records:
        doc_id = r.get("document_id", "")
        r["_source_text"] = text_by_doc.get(doc_id, "")

    # ── Auto-resolution — resolve flagged items before human review ───────────
    # Runs full normalization chain (Ensembl→UniProt→OLS4→...→LLM) with source
    # context, plus LLM relation correction for REVIEW/REJECT/SKIPPED verdicts.
    # Fixes clear the flag; relation fixes are re-validated first.
    try:
        import sys as _sys2
        from src.postextraction.auto_resolver import auto_resolve_flagged
        n_flagged_before = sum(1 for r in records if r.get("flagged_for_review"))
        if n_flagged_before:
            if step_cb: step_cb(7, "Auto-resolution", f"{n_flagged_before} flagged item(s) — LLM fixing")
            _sys2.stderr.write(f"[Layer 7] Auto-resolution — {n_flagged_before} flagged item(s) to fix\n")
            _sys2.stderr.flush()
            log(f"Auto-resolution — attempting to fix {n_flagged_before} flagged item(s) before human review")
            records, n_auto = auto_resolve_flagged(records, text_by_doc)
            n_flagged_after = sum(1 for r in records if r.get("flagged_for_review"))
            if step_cb: step_cb(7, "Auto-resolution", f"{n_auto} resolved — {n_flagged_after} remain for human review")
            _sys2.stderr.write(f"[Layer 7] Auto-resolution done — {n_auto} resolved, {n_flagged_after} remain for human review\n")
            _sys2.stderr.flush()
            log(f"  → {n_auto} auto-resolved | {n_flagged_after} remain for human review")
        else:
            _sys2.stderr.write(f"[Layer 7] Auto-resolution — no flagged items\n")
            _sys2.stderr.flush()
    except Exception as _exc:
        log(f"Auto-resolution step failed (non-fatal): {_exc}")

    return records


def process_batch(
    results: list,
    annotated_chunks: list,
    verbose: bool = False,
    step_cb=None,
    batch_cb=None,
) -> list:
    """Convenience wrapper: pair ExtractionResult list with annotated chunk list."""
    pairs = list(zip(results, annotated_chunks))
    return process(pairs, verbose=verbose, step_cb=step_cb, batch_cb=batch_cb)
