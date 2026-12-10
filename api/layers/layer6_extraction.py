"""Layer 6 — LLM relation extraction with leaky-bucket concurrency."""
import os
from pathlib import Path
from api.pipeline_utils import _emit, _log, _pre, _post, _ckpt


def _save_results(path, results):
    import json
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([{"relations": [r.model_dump() for r in er.relations], "rejected": er.rejected,
                                 "rejection_reason": er.rejection_reason} for er in results], default=str),
                    encoding="utf-8")


def _retry_rejected(emit, doc_id, chunks, results, completed_layers, path) -> int:
    """Chunks the checkpoint holds as rejected are extracted again; when any now succeeds, the checkpoint is
    updated and Layers 7-8 run again, else their checkpoints are used. Returns how many succeeded."""
    from src.extraction.extractor import extract_batch
    from src.pipeline_checkpoint import completed_layers as saved_layers, reopen_from
    redo = [i for i, r in enumerate(results[:len(chunks)]) if r.rejected]
    if redo:
        _log(emit, 6, f"Extracting {len(redo)} chunk(s) the last run rejected again…")
    fixed = 0
    for i in redo:
        r = extract_batch([chunks[i]])[0]
        if not r.rejected:
            results[i] = r
            fixed += 1
    if redo:
        _log(emit, 6, f"{fixed} of {len(redo)} rejected chunk(s) extracted now")
    if fixed:
        _save_results(path, results)
        reopen_from(doc_id, 7)
        completed_layers[:] = [l for l in completed_layers if l < 6]   # Layer 7 starts from a fresh staging DB
    else:
        completed_layers[:] = saved_layers(doc_id)                     # Layer 1 held back 7-8 for this retry
    return fixed


def run_layer6(emit, doc_id, _safe_id, tagged_chunks, _completed_layers):
    """Extract biological relations with the LLM and return results list, or None on error.

    Loads from checkpoint if Layer 6 is already complete and results are saved.
    """
    def _skip(layer): return layer in _completed_layers

    results           = []
    _l6_results_path  = Path(f"data/checkpoints/{_safe_id}/layer6_results.json")
    _l6_figures_path  = Path(f"data/checkpoints/{_safe_id}/layer6_figure_chunks.json")

    _pre(emit, 6)

    if _skip(6) and _l6_results_path.exists():
        try:
            import json as _jj6
            from src.schema.pydantic_model import BiologicalRelation as _BR, ExtractionResult as _ER
            _saved = _jj6.loads(_l6_results_path.read_text(encoding="utf-8"))
            if _saved and isinstance(_saved, list):
                _loaded = []
                for rec in _saved:
                    try:
                        _rels = []
                        for r in rec.get("relations", []):
                            try:
                                _rels.append(_BR(**r))
                            except Exception:
                                pass
                        _loaded.append(_ER(relations=_rels,
                                          rejected=rec.get("rejected", False),
                                          rejection_reason=rec.get("rejection_reason")))
                    except Exception:
                        pass
                if _loaded:
                    results = _loaded
                    _retry_rejected(emit, doc_id, tagged_chunks, results, _completed_layers, _l6_results_path)
                    if _l6_figures_path.exists():          # figure results pair with these chunks
                        tagged_chunks.extend(_jj6.loads(_l6_figures_path.read_text(encoding="utf-8")))
                    _emit(emit, 6, "done", f"Checkpoint — {len(results)} extraction results loaded ✓", {})
                    return results
        except Exception:
            pass  # fall through to re-run if load fails

    try:
        from src.extraction.extractor import extract_batch
        import concurrent.futures as _cf
        import threading as _th
        import time as _time
        total      = len(tagged_chunks)
        workers    = int(os.getenv("LLM_CHUNK_CONCURRENCY", "4"))
        _emit(emit, 6, "running", "Extracting biological relations with LLM…")
        _l6_figures_path.unlink(missing_ok=True)            # never pair new results with old figure chunks
        try:                                                # figures are read while the text is extracted
            from src.figures.vision import start_figure_relations
            _finish_figures = start_figure_relations(doc_id, tagged_chunks, log=lambda m: _log(emit, 6, m))
        except Exception as e:
            _finish_figures = lambda results, save_path=None: 0
            _log(emit, 6, f"Figure relations skipped: {e}")
        _log(emit, 6, f"Processing {total} chunks with LLM — up to {min(workers, total)} in parallel…")

        _buf        = [None] * total
        _done_lock  = _th.Lock()
        _done_count = [0]

        def _extract_one(args):
            i, chunk = args
            batch = extract_batch([chunk])
            with _done_lock:
                _done_count[0] += 1
                done = _done_count[0]
            _emit(emit, 6, "progress", f"Chunk {done}/{total}", {"done": done, "total": total})
            res = batch[0] if batch else None
            if res:
                viable_rels = [r for r in res.relations if r.extraction_viable]
                if res.rejected:
                    _log(emit, 6, f"  Chunk {i+1} [{chunk.get('section', '?')}]: REJECTED after 3 retries")
                elif viable_rels:
                    for rel in viable_rels:
                        _log(emit, 6, f"  Chunk {i+1} [{chunk.get('section', '?')}]: {rel.subject_name} →{getattr(rel.relation, 'value', rel.relation)}→ {rel.object_name} (conf: {rel.confidence:.2f})")
                else:
                    _log(emit, 6, f"  Chunk {i+1} [{chunk.get('section', '?')}]: no viable relation")
            return i, batch

        import concurrent.futures as _cff
        _submit_delay = float(os.getenv("CHUNK_SUBMIT_DELAY", "1.5"))
        # Leaky-bucket: stagger submissions so vLLM never hits Running:0, Waiting:N.
        with _cf.ThreadPoolExecutor(max_workers=workers) as pool:
            pending = {}
            items   = list(enumerate(tagged_chunks))
            idx     = 0
            while idx < min(workers, total):
                fut = pool.submit(_extract_one, items[idx])
                pending[fut] = idx
                idx += 1
                if idx < min(workers, total):
                    _time.sleep(_submit_delay)
            while pending:
                done_fut = next(_cff.as_completed(pending))
                i, batch = done_fut.result()
                _buf[i]  = batch
                del pending[done_fut]
                if idx < total:
                    _time.sleep(_submit_delay)
                    fut = pool.submit(_extract_one, items[idx])
                    pending[fut] = idx
                    idx += 1

        for b in _buf:
            if b:
                results.extend(b)

        n_figure = _finish_figures(results, _l6_figures_path)

        viable   = sum(1 for r in results for rel in r.relations if rel.extraction_viable)
        rejected = sum(1 for r in results if r.rejected)
        model    = os.getenv("LLM_MODEL", "gemma4")
        _emit(emit, 6, "done", f"{viable} relations extracted", {
            "viable": viable, "chunks": total, "rejected": rejected, "figure_relations": n_figure,
        })
        _post(emit, 6, [
            f"{viable} relation(s) extracted from {total} chunk(s)"
            + (f" — {n_figure} of them read from figures" if n_figure else ""),
            f"LLM: {model} — local, no data leaves, no API cost",
            "Every relation has a mandatory reasoning trace explaining why that type was chosen",
            f"{rejected} chunk(s) rejected after 3 Pydantic retries → human review queue",
            "Negated relations correctly propagated from Layer 4 flag",
        ])
        try:
            _save_results(_l6_results_path, results)
        except Exception:
            pass
        _ckpt(doc_id, 6)
        return results
    except Exception as e:
        _emit(emit, 6, "error", str(e))
        return None
