"""Routes: /api/file, /api/discard-paper, /api/checkpoint-status, /api/config, /api/resume-from-layer, /api/results, /api/status."""
import os
import shutil
import sys
from pathlib import Path

from fastapi import APIRouter, Form
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from api.run_state import _connections

_ROOT = Path(__file__).resolve().parents[2]

if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

router = APIRouter()


@router.get("/api/file")
async def serve_file(path: str):
    path = path.split("?")[0]  # strip cache-busting ?t= query string
    if Path(path).is_absolute():
        import re as _re
        m = _re.search(r'/(data|frontend|config|src|tools|lib|tests|docs)/', path)
        if m:
            path = path[m.start() + 1:]
    p = Path(path)
    if not p.is_absolute():
        p = _ROOT / p
    p = p.resolve()
    if not p.exists() or not p.is_file():
        return JSONResponse({"error": f"File not found: {path}"}, status_code=404)
    try:
        p.relative_to(_ROOT.resolve())
    except ValueError:
        return JSONResponse({"error": "Access denied"}, status_code=403)

    if p.suffix.lower() == ".html":
        import re as _re
        content = p.read_text(encoding="utf-8", errors="replace")

        def _to_api(fpath: str) -> str:
            return "/api/file?path=" + fpath.replace("file://", "")

        content = _re.sub(
            r'(src|href|value)=(["\'])file://([^"\']+)\2',
            lambda m: f'{m.group(1)}={m.group(2)}{_to_api("file://" + m.group(3))}{m.group(2)}',
            content,
        )
        content = _re.sub(
            r"'(file:///[^']*)'",
            lambda m: f"'{_to_api(m.group(1))}'",
            content,
        )
        content = _re.sub(
            r'"(file:///[^"]*)"',
            lambda m: f'"{_to_api(m.group(1))}"',
            content,
        )
        def _strip_machine_prefix(m):
            prefix, abs_path = m.group(1), m.group(2)
            match = _re.search(r'/(data|frontend|config|src|tools|lib|tests|docs)/', abs_path)
            if match:
                return prefix + abs_path[match.start() + 1:]
            return m.group(0)
        content = _re.sub(
            r'(/api/file\?path=)((?:/[A-Za-z][^"\'&\s]*)?/(?:Users|home|root|mnt)/[^"\'&\s]+)',
            _strip_machine_prefix,
            content,
        )
        return HTMLResponse(content)

    return FileResponse(str(p))


@router.post("/api/discard-paper")
async def discard_paper(doc_id: str = Form(...)):
    """Delete all outputs for a paper so it can be reprocessed from scratch."""
    try:
        import sqlite3 as _sq
        kg_root = _ROOT / "data" / "kg_output"
        safe_id = doc_id.replace("/", "_").replace(":", "_")

        deleted_dirs = []
        from src.publish.output_layer import run_dirs_for
        for d in run_dirs_for(doc_id, kg_root):
            shutil.rmtree(d, ignore_errors=True)
            deleted_dirs.append(d.name)

        for fmt in ("both", "neo4j", "metta"):
            staging = _ROOT / "data" / "staging" / f"{safe_id}_{fmt}.db"
            if staging.exists(): staging.unlink()

        proc_db = _ROOT / "data" / "processed_ids.db"
        if proc_db.exists():
            try:
                con = _sq.connect(str(proc_db))
                con.execute("DELETE FROM processed_ids WHERE doc_id=?", (doc_id,))
                con.commit(); con.close()
            except Exception: pass

        for db_name in ["triple_store.db", "triple_store_neo4j.db", "triple_store_metta.db"]:
            db_path = _ROOT / "data" / db_name
            if db_path.exists():
                try:
                    con = _sq.connect(str(db_path))
                    con.execute("DELETE FROM triples WHERE source_papers LIKE ?", (f"%{doc_id}%",))
                    con.commit(); con.close()
                except Exception: pass

        ckpt_root = _ROOT / "data" / "checkpoints"
        for ck in ckpt_root.glob(f"{safe_id[:12]}*"):
            shutil.rmtree(ck, ignore_errors=True) if ck.is_dir() else ck.unlink()

        return {"ok": True, "deleted_dirs": deleted_dirs, "doc_id": doc_id}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@router.get("/api/checkpoint-status")
async def checkpoint_status(doc_id: str = "", filename: str = ""):
    """Return checkpoint state so the frontend can show the layer selector before running."""
    try:
        import json as _j
        ckpt_root = _ROOT / "data" / "checkpoints"

        if doc_id:
            from src.pipeline_checkpoint import checkpoint_name
            ckpt  = ckpt_root / checkpoint_name(doc_id) / "meta.json"
            if ckpt.exists():
                meta       = _j.loads(ckpt.read_text())
                completed  = meta.get("completed_layers", [])
                next_layer = None if 8 in completed else next((l for l in range(3, 9) if l not in completed), None)
                substeps   = meta.get("substeps", {})
                return {"has_checkpoint": True, "completed_layers": completed,
                        "next_layer": next_layer, "doc_id": doc_id,
                        "substeps": substeps}

        if filename and ckpt_root.exists():
            fname_stem = filename.lower().replace(".pdf", "").replace(".txt", "")
            for meta_path in ckpt_root.glob("*/meta.json"):
                folder_name = meta_path.parent.name.lower()
                try:
                    meta       = _j.loads(meta_path.read_text())
                    stored_url = (meta.get("url") or "").lower()
                    if fname_stem in folder_name or folder_name in fname_stem or fname_stem in stored_url:
                        completed  = meta.get("completed_layers", [])
                        next_layer = None if 8 in completed else next((l for l in range(3, 9) if l not in completed), None)
                        found_id   = meta_path.parent.name
                        return {"has_checkpoint": True, "completed_layers": completed,
                                "next_layer": next_layer, "doc_id": found_id}
                except Exception:
                    continue

        return {"has_checkpoint": False}
    except Exception as exc:
        return {"has_checkpoint": False, "error": str(exc)}


def _pln_on() -> bool:
    """ENABLE_PLN: off hides every PLN feature, in the UI and in what the API returns."""
    return os.getenv("ENABLE_PLN", "false").lower() == "true"


@router.get("/api/config")
async def get_config():
    return {"enable_pln": _pln_on()}


@router.post("/api/resume-from-layer")
async def resume_from_layer(
    doc_id: str = Form(...),
    from_layer: int = Form(...),
    from_substep: int = Form(0),
):
    """Reset checkpoint so pipeline resumes from from_layer (optionally from_substep) on next run."""
    try:
        import json as _j
        from src.pipeline_checkpoint import checkpoint_name
        ckpt_meta = _ROOT / "data" / "checkpoints" / checkpoint_name(doc_id) / "meta.json"
        if not ckpt_meta.exists():
            return {"ok": True, "msg": "No checkpoint — pipeline will run from scratch"}

        meta           = _j.loads(ckpt_meta.read_text())
        old_layers     = meta.get("completed_layers", [])
        effective_from = max(from_layer, 3)
        ckpt_dir       = ckpt_meta.parent
        _layer_files   = {
            3: "layer3_chunks.json",
            4: "layer4_annotated.json",
            6: "layer6_results.json",
            7: "layer7_processed.json",
        }
        deleted_files = []

        def _drop(name: str) -> None:
            f = ckpt_dir / name
            if f.exists():
                f.unlink()
                deleted_files.append(name)

        def _substep_files(layer: int):
            for f in ckpt_dir.glob(f"layer{layer}_substep*.json"):
                step = f.stem.rsplit("substep", 1)[-1]
                if step.isdigit():
                    yield int(step), f.name

        substeps = meta.get("substeps", {})
        # Reset this layer and every later one — completed or interrupted.
        first = from_layer if from_substep > 0 else effective_from
        for layer in range(first, 9):
            keep_before = from_substep if (from_substep > 0 and layer == from_layer) else 0
            if layer in _layer_files:
                _drop(_layer_files[layer])
            for step, name in _substep_files(layer):
                if step >= keep_before:
                    _drop(name)
            kept = [s for s in substeps.get(str(layer), []) if s < keep_before]
            if kept:
                substeps[str(layer)] = kept
            else:
                substeps.pop(str(layer), None)
        meta["substeps"] = substeps
        meta["completed_layers"] = [l for l in old_layers if l < first]

        ckpt_meta.write_text(_j.dumps(meta, indent=2))
        return {
            "ok":            True,
            "from_layer":    from_layer,
            "from_substep":  from_substep,
            "kept_layers":   meta["completed_layers"],
            "deleted_files": deleted_files,
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@router.get("/api/results")
async def get_results(doc_id: str = ""):
    """Return output file paths and metrics for the most recent completed run of a paper."""
    if not doc_id:
        return JSONResponse({"error": "doc_id required"}, status_code=400)
    try:
        res = results_for(doc_id)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)
    if res is None:
        return JSONResponse({"error": "No output found for this paper"}, status_code=404)
    return res


def results_for(doc_id: str, all_facts: bool = False) -> dict | None:
    """Output paths and metrics of a paper's newest run, None if it has none. all_facts: every
    verified fact, not only the first 35 the UI shows."""
    import json as _j
    _safe = doc_id.replace("/", "_").replace(":", "_")
    from src.publish.output_layer import run_dirs_for
    candidates = run_dirs_for(doc_id, _ROOT / "data" / "kg_output")   # newest first, nested runs too
    if not candidates:
        return None

    run_dir = candidates[0]

    eval_report = {}
    eval_path = run_dir / "eval_report.json"
    if eval_path.exists():
        try:
            eval_report = _j.loads(eval_path.read_text())
        except Exception:
            pass

    all_results = []
    ver_json = run_dir / "verification_report.json"
    if ver_json.exists():
        try:
            raw = _j.loads(ver_json.read_text())
            if isinstance(raw, list):
                all_results = raw
        except Exception:
            pass

    n_verified  = sum(1 for r in all_results if r.get("overall_status") == "CONFIRMED")
    n_total     = len(all_results)
    ver_results = all_results if all_facts else all_results[:35]

    graph_html = run_dir / "graph.html"
    ver_html   = run_dir / "verification_report.html"
    pln_html   = run_dir / "pln_graph.html"                               # the paper's PLN page

    from api.pipeline_utils import _count_run_edges, _count_run_nodes
    neo4j_edges = _count_run_edges(run_dir, "neo4j")
    metta_edges = _count_run_edges(run_dir, "metta")
    neo4j_nodes = _count_run_nodes(run_dir)

    staging_db = next((p for fmt in ("both", "neo4j", "metta")
                       if (p := _ROOT / "data" / "staging" / f"{_safe}_{fmt}.db").exists()), None)

    return {
        "run_dir":        str(run_dir),
        "graph_html":     str(graph_html)  if graph_html.exists()  else "",
        "pln_html":       str(pln_html)    if pln_html.exists() and _pln_on() else "",
        "ver_html":       str(ver_html)    if ver_html.exists()    else "",
        "staging_db":     str(staging_db)  if staging_db else "",
        "neo4j_edges":    neo4j_edges,
        "neo4j_nodes":    neo4j_nodes,
        "metta_edges":    metta_edges,
        "metta_nodes":    0,
        "verified":       n_verified,
        "total":          n_total,
        "ver_results":    ver_results,
        "paper_precision": eval_report.get("precision", 0.0),
        "paper_recall":    eval_report.get("recall",    0.0),
        "paper_f1":        eval_report.get("f1",        0.0),
        "paper_tp":        eval_report.get("tp",        0),
        "paper_fp":        eval_report.get("fp",        0),
        "paper_fn":        eval_report.get("fn",        0),
        "auto_insert":     n_verified,
        "human_review":    0,
    }


@router.get("/api/status")
async def status():
    from api.routes.extract_api import active_jobs
    return {"status": "running", "active_runs": len(_connections) + active_jobs()}
