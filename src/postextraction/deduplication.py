"""Layer 7 step 2 — SQLite triple store deduplication with PLN confidence revision."""
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from src.postextraction import staging


# Legacy / staging path (used by Layer 7 during paper processing)
_DB_PATH      = Path("data/triple_store.db")

# Format-specific permanent stores
_DB_NEO4J     = Path("data/triple_store_neo4j.db")
_DB_METTA     = Path("data/triple_store_metta.db")


def db_path_for_format(fmt: str) -> Path:
    """Return the permanent DB path for the given format ('neo4j' or 'metta')."""
    if fmt == "neo4j":
        return _DB_NEO4J
    if fmt == "metta":
        return _DB_METTA
    return _DB_PATH   # fallback / legacy


def _get_conn() -> sqlite3.Connection:
    import os as _os
    path = Path(staging.path(str(_DB_PATH)))
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS triples (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            subject_id       TEXT    NOT NULL,
            subject_name     TEXT    NOT NULL,
            subject_type     TEXT    NOT NULL,
            relation         TEXT    NOT NULL,
            object_id        TEXT    NOT NULL,
            object_name      TEXT    NOT NULL,
            object_type      TEXT    NOT NULL,
            negated          INTEGER NOT NULL DEFAULT 0,
            confidence       REAL    NOT NULL,
            source_papers    TEXT    NOT NULL,
            species          TEXT,
            tissue           TEXT,
            condition        TEXT,
            effect_size      TEXT,
            reasoning        TEXT,
            is_contradiction INTEGER DEFAULT 0,
            flagged_for_review INTEGER DEFAULT 0,
            review_reason    TEXT,
            created_at       TEXT    NOT NULL,
            updated_at       TEXT    NOT NULL,
            UNIQUE(subject_id, relation, object_id, negated)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_triple_key
        ON triples(subject_id, relation, object_id)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_subject ON triples(subject_id)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_object  ON triples(object_id)
    """)
    # Migrate DBs created before canonical-name/source-url/synonyms/id-source columns existed.
    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(triples)").fetchall()}
    for col in ("subject_canonical_name", "object_canonical_name",
                "subject_source_url", "object_source_url",
                "subject_synonyms", "object_synonyms",
                "subject_id_source", "object_id_source",
                "subject_evidence", "object_evidence",
                "provenance",                       # JSON: e.g. the figure a fact was read from
                "source", "evidence"):              # study or cited; measured or predicted
        if col not in existing_cols:
            conn.execute(f"ALTER TABLE triples ADD COLUMN {col} TEXT")
    # subject/object_needs_review: persisted so re-exports don't lose the resolver's uncertainty flag.
    for col in ("subject_needs_review", "object_needs_review"):
        if col not in existing_cols:
            conn.execute(f"ALTER TABLE triples ADD COLUMN {col} INTEGER DEFAULT 0")
    # Evidence per triple: N sources that state it and N/(N+1). 'confidence' stays the 5-channel score.
    if "evidence_count" not in existing_cols:
        conn.execute("ALTER TABLE triples ADD COLUMN evidence_count INTEGER DEFAULT 1")
        conn.execute("ALTER TABLE triples ADD COLUMN evidence_confidence REAL DEFAULT 0.5")
        conn.execute("UPDATE triples SET evidence_count = MAX(1, json_array_length(source_papers))")
        conn.execute("UPDATE triples SET evidence_confidence = ROUND(evidence_count * 1.0 / (evidence_count + 1), 4)")
    conn.commit()


def evidence_confidence(n: int) -> float:
    """Confidence from N independent sources: N/(N+1) (PLN's count-to-confidence with k = 1)."""
    return round(n / (n + 1), 4)


def revise_strength(old: float, old_n: int, new: float, new_sources: int) -> float:
    """Strength after a triple arrives again. New sources add evidence: the count-weighted mean of the
    scores (PLN revision). The same source again: with only that source, its better-supported score; with
    several, the mean stays, since one source's score must not replace what all of them give."""
    if new_sources <= 0:
        return max(old, new) if old_n <= 1 else old
    return round((old * old_n + new * new_sources) / (old_n + new_sources), 4)


def deduplicate(record: dict) -> dict:
    """
    Check and insert/update one normalised relation record.

    Returns record with added fields:
        is_duplicate   bool  — True if triple already existed
        triple_id      int   — SQLite row ID (existing or new)
    """
    now  = datetime.now(timezone.utc).isoformat()
    conn = _get_conn()
    _ensure_schema(conn)

    subject_id = record.get("subject_id", "")
    relation   = record.get("relation",   "")
    object_id  = record.get("object_id",  "")
    negated    = 1 if record.get("negated") else 0
    doc_id     = record.get("document_id", "unknown")
    confidence = float(record.get("confidence", 0.0))

    # ── Normalize doc_id to canonical paper ID ────────────────────────────────
    # The DOI extractor may replace the PDF hash with a DOI during Layer 7.
    # Multiple runs of the same paper then produce different doc_ids
    # (hash, DOI, dataset DOI) which would inflate N in PLN confidence.
    # Fix: for PDF papers, always use the SHA256 hash as the canonical source ID.
    # The hash is recoverable from the staging DB filename (set in TRIPLE_STORE_PATH).
    import os as _os, re as _re
    _staging = staging.path()
    if _staging:
        _m = _re.search(r'([0-9a-f]{64})', Path(_staging).name)
        if _m:
            _canonical_hash = _m.group(1)
            # If the incoming doc_id is a DOI (not a hash), use the canonical hash.
            # This ensures all runs of the same PDF paper use the same source ID.
            if doc_id != _canonical_hash and not _re.match(r'^[0-9a-f]{64}$', doc_id):
                doc_id = _canonical_hash

    existing = conn.execute(
        "SELECT id, confidence, source_papers FROM triples "
        "WHERE subject_id=? AND relation=? AND object_id=? AND negated=?",
        (subject_id, relation, object_id, negated),
    ).fetchone()

    if existing:
        # The triple again: a new source adds evidence (N, N/(N+1)) and revises the score; the same
        # source (doc_id is normalized above) never raises N.
        sources = json.loads(existing["source_papers"])
        new_source = doc_id not in sources
        if new_source:
            sources.append(doc_id)
        n_total  = len(sources)
        strength = revise_strength(existing["confidence"], n_total - new_source, confidence, int(new_source))
        # Refresh entity metadata so a resolver fix on re-run replaces stale IDs/names.
        conn.execute("""
            UPDATE triples SET
                confidence=?, evidence_count=?, evidence_confidence=?, source_papers=?, updated_at=?,
                subject_canonical_name=?, subject_source_url=?, subject_synonyms=?, subject_id_source=?, subject_evidence=?, subject_needs_review=?,
                object_canonical_name=?,  object_source_url=?,  object_synonyms=?,  object_id_source=?,  object_evidence=?,  object_needs_review=?
            WHERE id=?
        """, (
            strength, n_total, evidence_confidence(n_total), json.dumps(sources), now,
            record.get("subject_canonical_name",""), record.get("subject_source_url",""),
            record.get("subject_synonyms",""), record.get("subject_id_source",""), record.get("subject_evidence",""),
            1 if record.get("subject_needs_review") else 0,
            record.get("object_canonical_name",""),  record.get("object_source_url",""),
            record.get("object_synonyms",""),  record.get("object_id_source",""), record.get("object_evidence",""),
            1 if record.get("object_needs_review") else 0,
            existing["id"],
        ))
        conn.commit()
        conn.close()
        # the paper's exports carry the evidence the store now holds; 'confidence' stays this paper's score
        return {**record, "is_duplicate": True, "triple_id": existing["id"],
                "evidence_count": n_total, "evidence_confidence": evidence_confidence(n_total)}

    cursor = conn.execute("""
        INSERT INTO triples
            (subject_id, subject_name, subject_canonical_name, subject_source_url, subject_synonyms, subject_id_source, subject_evidence, subject_needs_review, subject_type,
             relation,
             object_id, object_name, object_canonical_name, object_source_url, object_synonyms, object_id_source, object_evidence, object_needs_review, object_type,
             negated, confidence, evidence_count, evidence_confidence, source_papers,
             species, tissue, condition, effect_size, reasoning, source, evidence,
             is_contradiction, flagged_for_review, review_reason,
             created_at, updated_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, (
        subject_id, record.get("subject_name",""), record.get("subject_canonical_name",""),
        record.get("subject_source_url",""), record.get("subject_synonyms",""), record.get("subject_id_source",""),
        record.get("subject_evidence",""),
        1 if record.get("subject_needs_review") else 0,
        record.get("subject_type",""),
        relation,
        object_id,  record.get("object_name",""),  record.get("object_canonical_name",""),
        record.get("object_source_url",""), record.get("object_synonyms",""), record.get("object_id_source",""),
        record.get("object_evidence",""),
        1 if record.get("object_needs_review") else 0,
        record.get("object_type",""),
        negated, confidence, 1, evidence_confidence(1), json.dumps([doc_id]),
        record.get("species",""), record.get("tissue",""),
        record.get("condition",""), record.get("effect_size",""),
        record.get("reasoning",""), record.get("source") or "study", record.get("evidence") or "measured",
        1 if record.get("is_contradiction") else 0,
        1 if record.get("flagged_for_review") else 0,
        record.get("review_reason",""),
        now, now,
    ))
    conn.commit()
    triple_id = cursor.lastrowid
    conn.close()
    return {**record, "is_duplicate": False, "triple_id": triple_id}


def get_all_triples() -> list:
    """Return all triples from the store (for export to CSV / MeTTa)."""
    conn = _get_conn()
    _ensure_schema(conn)
    rows = conn.execute("SELECT * FROM triples").fetchall()
    conn.close()
    return [dict(row) for row in rows]


def commit_staging_to_main(staging_path: str, formats: str = "both") -> dict:
    """
    Merge all triples from a staging DB into the main triple_store.db.
    Used by the demo after the user approves a paper.
    Returns {"new": int, "updated": int, "total": int}.
    """
    import os as _os
    main_path = Path(staging.path(str(_DB_PATH)))
    stg = Path(staging_path)
    if not stg.exists() or stg.resolve() == main_path.resolve():
        return {"new": 0, "updated": 0, "total": 0}

    main_path.parent.mkdir(parents=True, exist_ok=True)
    main_conn = sqlite3.connect(str(main_path))
    main_conn.row_factory = sqlite3.Row
    _ensure_schema(main_conn)

    stg_conn = sqlite3.connect(str(stg))
    stg_conn.row_factory = sqlite3.Row
    _ensure_schema(stg_conn)

    rows = stg_conn.execute(
        "SELECT * FROM triples WHERE flagged_for_review = 0"
    ).fetchall()
    stg_conn.close()

    target_fmts = []
    if formats in ("neo4j", "both"): target_fmts.append("neo4j")
    if formats in ("metta", "both"): target_fmts.append("metta")

    new_keys: set = set()                      # a fact counts once, however many stores it went into
    for fmt in target_fmts:
        tgt_path = db_path_for_format(fmt)
        tgt_path.parent.mkdir(parents=True, exist_ok=True)
        tgt = sqlite3.connect(str(tgt_path))
        tgt.row_factory = sqlite3.Row
        _ensure_schema(tgt)
        for row in rows:
            r = dict(row)
            existing = tgt.execute(
                "SELECT id, confidence, source_papers FROM triples "
                "WHERE subject_id=? AND relation=? AND object_id=? AND negated=?",
                (r["subject_id"], r["relation"], r["object_id"], r["negated"]),
            ).fetchone()
            if existing:
                import re as _re2
                def _ckey(s):
                    k = s.strip().lower().replace("pmc","").replace("pmid:","").strip(": /")
                    return k if _re2.match(r'^[0-9a-f]{60,}$', k) else k
                old_srcs = json.loads(existing["source_papers"] or "[]")
                new_srcs = json.loads(r.get("source_papers") or "[]")
                merged   = list(dict.fromkeys(old_srcs + new_srcs))
                seen_keys = set(); deduped = []
                for s in merged:
                    k = _ckey(s)
                    if k not in seen_keys:
                        seen_keys.add(k); deduped.append(s)
                merged   = deduped
                n_total  = len(merged)
                n_old    = len({_ckey(s) for s in old_srcs})
                strength = revise_strength(existing["confidence"], n_old, float(r.get("confidence") or 0.0), n_total - n_old)
                # Refresh entity metadata alongside the evidence (same fix as deduplicate's duplicate path).
                tgt.execute("""
                    UPDATE triples SET
                        confidence=?, evidence_count=?, evidence_confidence=?, source_papers=?, updated_at=?,
                        subject_canonical_name=?, subject_source_url=?, subject_synonyms=?, subject_id_source=?, subject_evidence=?, subject_needs_review=?,
                        object_canonical_name=?,  object_source_url=?,  object_synonyms=?,  object_id_source=?,  object_evidence=?,  object_needs_review=?
                    WHERE id=?
                """, (
                    strength, n_total, evidence_confidence(n_total), json.dumps(merged), r.get("updated_at", ""),
                    r.get("subject_canonical_name",""), r.get("subject_source_url",""),
                    r.get("subject_synonyms",""), r.get("subject_id_source",""), r.get("subject_evidence",""),
                    1 if r.get("subject_needs_review") else 0,
                    r.get("object_canonical_name",""),  r.get("object_source_url",""),
                    r.get("object_synonyms",""),  r.get("object_id_source",""),  r.get("object_evidence",""),
                    1 if r.get("object_needs_review") else 0,
                    existing["id"],
                ))
            else:
                n = max(1, len(json.loads(r.get("source_papers") or "[]")))
                r["evidence_count"], r["evidence_confidence"] = n, evidence_confidence(n)
                cols = [k for k in r if k != "id"]
                tgt.execute(
                    "INSERT INTO triples (" + ",".join(cols) + ") VALUES ("
                    + ",".join("?" * len(cols)) + ")",
                    [r[c] for c in cols],
                )
                new_keys.add((r["subject_id"], r["relation"], r["object_id"], r["negated"]))
        tgt.commit()
        tgt.close()

    import os as _os
    legacy = Path(staging.path(str(_DB_PATH)))
    if legacy != _DB_NEO4J and legacy != _DB_METTA and str(legacy) != str(stg):
        legacy.parent.mkdir(parents=True, exist_ok=True)
        lc = sqlite3.connect(str(legacy))
        lc.row_factory = sqlite3.Row
        _ensure_schema(lc)
        for row in rows:
            r = dict(row)
            if not lc.execute(
                "SELECT 1 FROM triples WHERE subject_id=? AND relation=? AND object_id=?",
                (r["subject_id"], r["relation"], r["object_id"])
            ).fetchone():
                cols = [k for k in r if k != "id"]
                lc.execute(
                    "INSERT OR IGNORE INTO triples (" + ",".join(cols) + ") VALUES ("
                    + ",".join("?" * len(cols)) + ")",
                    [r[c] for c in cols],
                )
        lc.commit()
        lc.close()

    return {"new": len(new_keys), "updated": len(rows) - len(new_keys), "total": len(rows)}


def rollback_paper(doc_id: str, formats: str = "both") -> int:
    """
    Remove all triples whose source_papers contains doc_id from the
    format-specific permanent DBs (and the legacy DB if present).
    """
    removed = 0
    targets = []
    if formats in ("neo4j", "both"): targets.append(_DB_NEO4J)
    if formats in ("metta", "both"): targets.append(_DB_METTA)
    targets.append(_DB_PATH)

    for db in targets:
        if not db.exists():
            continue
        conn = sqlite3.connect(str(db))
        conn.row_factory = sqlite3.Row
        _ensure_schema(conn)
        before = conn.execute("SELECT COUNT(*) FROM triples").fetchone()[0]
        conn.execute("DELETE FROM triples WHERE source_papers LIKE ?", (f'%{doc_id}%',))
        conn.commit()
        after = conn.execute("SELECT COUNT(*) FROM triples").fetchone()[0]
        removed += before - after
        conn.close()
    return removed


def count_triples_for_paper(doc_id: str) -> int:
    """Return how many triples in the store reference this doc_id."""
    conn = _get_conn()
    _ensure_schema(conn)
    n = conn.execute(
        "SELECT COUNT(*) FROM triples WHERE source_papers LIKE ?",
        (f'%{doc_id}%',)
    ).fetchone()[0]
    conn.close()
    return n



_SYNC_FIELDS = ("subject_id", "subject_name", "subject_type", "relation", "object_id", "object_name",
                "object_type", "species", "subject_canonical_name", "subject_source_url", "subject_synonyms",
                "subject_id_source", "object_canonical_name", "object_source_url", "object_synonyms",
                "object_id_source", "source", "evidence")


def _plain(v):
    v = getattr(v, "value", v)
    return "; ".join(map(str, v)) if isinstance(v, (list, tuple, set)) else v


def sync_record(conn: sqlite3.Connection, record: dict):
    """Write a record's final values (after repairs, re-resolution, species backfill) to its staged row.
    If the row now duplicates another fact, merge into that row. Returns the row id that holds the fact."""
    tid = record.get("triple_id")
    if not tid:
        return None
    cols = {r[1] for r in conn.execute("PRAGMA table_info(triples)")}
    values = {f: _plain(record.get(f)) for f in _SYNC_FIELDS if f in cols and record.get(f) is not None}
    values["negated"] = 1 if record.get("negated") else 0
    for side in ("subject", "object"):
        if f"{side}_needs_review" in cols:
            values[f"{side}_needs_review"] = 1 if record.get(f"{side}_needs_review") else 0
    other = conn.execute(
        "SELECT id, source_papers FROM triples WHERE subject_id=? AND relation=? AND object_id=? AND negated=? AND id!=?",
        (values.get("subject_id"), values.get("relation"), values.get("object_id"), values["negated"], tid),
    ).fetchone()
    if other:                                               # the repaired fact already exists: merge
        mine = conn.execute("SELECT source_papers FROM triples WHERE id=?", (tid,)).fetchone()
        papers = list(dict.fromkeys(json.loads(other[1] or "[]") + json.loads((mine[0] if mine else None) or "[]")))
        conn.execute("UPDATE triples SET source_papers=? WHERE id=?", (json.dumps(papers), other[0]))
        conn.execute("DELETE FROM triples WHERE id=?", (tid,))
        return other[0]
    sets = ", ".join(f"{k}=?" for k in values)
    conn.execute(f"UPDATE triples SET {sets}, updated_at=? WHERE id=?",
                 (*values.values(), datetime.now(timezone.utc).isoformat(), tid))
    return tid
