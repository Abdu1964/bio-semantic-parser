"""Read a paper's figures again and update its results without rerunning the paper.

The figures are read with the current figure reader; only the figure facts go through Layer 7 (IDs,
validation, text check against the paper's text), the paper's text facts are taken from its Layer 7
checkpoint, and Layer 8 publishes the paper again (a new run folder, outputs and results page).
Nothing is changed unless every figure was read and the paper's staging database exists.

Usage: python -m tools.refresh_figures <checkpoint id> [--format both] [--dry-run]
"""
import argparse
import json
import sqlite3
import sys
from pathlib import Path


def _staging_db(safe_id: str, output_format: str) -> Path:
    """The staging database the paper was run with: the given format's, else the only one there is."""
    db = Path(f"data/staging/{safe_id}_{output_format}.db")
    if db.exists():
        return db
    found = sorted(Path("data/staging").glob(f"{safe_id}_*.db"))
    if len(found) != 1:
        raise RuntimeError(f"no single staging database for {safe_id} "
                           f"({', '.join(f.name for f in found) or 'none found'}); pass --format")
    return found[0]


def refresh(safe_id: str, output_format: str = "both", dry_run: bool = False) -> dict:
    from src.figures.vision.relations import figure_results

    ck = Path("data/checkpoints") / safe_id
    tagged = json.loads((ck / "layer4_annotated.json").read_text(encoding="utf-8"))
    results = json.loads((ck / "layer6_results.json").read_text(encoding="utf-8"))
    old_fig_chunks = json.loads((ck / "layer6_figure_chunks.json").read_text(encoding="utf-8")) \
        if (ck / "layer6_figure_chunks.json").exists() else []
    processed = json.loads((ck / "layer7_processed.json").read_text(encoding="utf-8"))
    text_results = results[:len(results) - len(old_fig_chunks)]
    doc_id = tagged[0].get("document_id") or safe_id
    staging_db = _staging_db(safe_id, output_format)
    output_format = staging_db.stem.rsplit("_", 1)[-1]

    # 1. read the figures again; a figure the model could not read leaves the old facts in place
    text_chunks = [c for c in tagged if c.get("section") != "figure"]
    paper_text = " ".join(str(c.get("text", "")) for c in text_chunks)
    failed: list = []
    fig_results, fig_chunks = figure_results(doc_id, tagged[0], len(tagged), log=print, paper_text=paper_text,
                                             failed=failed)
    new_rels = [(r.subject_name, r.relation.value, r.object_name) for res in fig_results for r in res.relations]
    old_fig = [r for r in processed if r.get("section") == "figure"]
    summary = {"paper": safe_id, "old_figure_facts": len(old_fig), "new_figure_relations": len(new_rels),
               "not_read": failed, "new": new_rels}
    if failed:
        raise RuntimeError(f"{len(failed)} figure(s) could not be read ({', '.join(failed)}); nothing changed")
    if dry_run:
        return summary

    # the staging DB and checkpoints change only if the refresh succeeds: copies are restored on any failure
    import shutil
    backup = {p: p.with_name(p.name + ".refresh-bak") for p in
              [staging_db] + [ck / n for n in ("layer6_results.json", "layer6_figure_chunks.json", "layer7_processed.json")]
              if p.exists()}
    for p, b in backup.items():
        shutil.copy2(p, b)
    try:
        return _replace(ck, safe_id, doc_id, tagged, text_chunks, text_results, processed, old_fig,
                        fig_results, fig_chunks, staging_db, output_format, summary)
    except Exception:
        for p, b in backup.items():
            shutil.copy2(b, p)
        raise
    finally:
        for b in backup.values():
            b.unlink(missing_ok=True)


def _replace(ck, safe_id, doc_id, tagged, text_chunks, text_results, processed, old_fig,
             fig_results, fig_chunks, staging_db, output_format, summary) -> dict:
    from src.postextraction import staging
    from src.postextraction.postextractor import process as postprocess
    from src.postextraction.cross_chunk_linking import link_within_paper
    from src.pipeline_checkpoint import clear_substeps_from
    from src.schema.pydantic_model import ExtractionResult

    # 2. the old figure facts leave the staging DB, except rows a text fact states (matched by triple, since
    #    Layer 8 may have merged a text fact into a figure row after the checkpoint saved its ID)
    key = lambda s, rel, o, neg: (s or "", rel or "", o or "", bool(neg))
    text_keys = {key(r.get("subject_id"), r.get("relation"), r.get("object_id"), r.get("negated"))
                 for r in processed if r.get("section") != "figure"}
    with sqlite3.connect(staging_db) as c:
        for r in old_fig:
            row = r.get("triple_id") and c.execute(
                "SELECT subject_id, relation, object_id, negated FROM triples WHERE id = ?", (r["triple_id"],)).fetchone()
            if row and key(*row) not in text_keys:
                c.execute("DELETE FROM triples WHERE id = ?", (r["triple_id"],))

    # 3. Layer 7 for the figure facts, with the paper's text chunks present so the text check sees the paper;
    #    then within-paper linking over text and figure facts together (a figure stating a text fact is one fact)
    staging.use(staging_db)
    pairs = [(ExtractionResult(relations=[]), c) for c in text_chunks] + list(zip(fig_results, fig_chunks))
    fig_processed = postprocess(pairs) if fig_results else []
    processed = link_within_paper([r for r in processed if r.get("section") != "figure"] + list(fig_processed))

    # 4. checkpoints, so a later resume uses the new figure facts too; Layer 7 sub-steps hold the old ones
    (ck / "layer6_results.json").write_text(json.dumps(
        text_results + [r.model_dump() for r in fig_results], default=str), encoding="utf-8")
    (ck / "layer6_figure_chunks.json").write_text(json.dumps(fig_chunks, default=str), encoding="utf-8")
    (ck / "layer7_processed.json").write_text(json.dumps(processed, default=str), encoding="utf-8")
    clear_substeps_from(safe_id, 7, 1)

    # 5. Layer 8 publishes the paper again; an error it reports fails the refresh
    from api.layers.layer8_publish import run_layer8
    errors = []

    def emit(msg: dict):
        if msg.get("message"):
            print(f"[L{msg.get('layer', '?')}] {msg['message']}", flush=True)
        if msg.get("status") == "error":
            errors.append(msg.get("message") or "Layer 8 error")

    meta = json.loads((ck / "meta.json").read_text(encoding="utf-8")) if (ck / "meta.json").exists() else {}
    run_layer8(emit, doc_id, safe_id, processed, tagged + fig_chunks, staging_db, output_format,
               meta.get("title") or safe_id)
    if errors:
        raise RuntimeError(f"Layer 8 failed: {errors[0]}")
    summary["figure_facts_after_layer7"] = len(fig_processed)
    return summary


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("safe_id")
    ap.add_argument("--format", default="both")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    try:
        out = refresh(a.safe_id, a.format, a.dry_run)
    except RuntimeError as e:
        print(f"refresh failed: {e}", file=sys.stderr)
        sys.exit(1)
    print(json.dumps({k: v for k, v in out.items() if k != "new"}, indent=1))
    for t in out.get("new", []):
        print("  ", " | ".join(t))
    sys.exit(0)
