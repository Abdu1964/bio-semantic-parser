"""Routes: /api/v1/extract and /api/v1/batch — the whole pipeline (Layers 1–8) for other services.

POST a paper ID, URL or PDF; get a job id back (or, with wait=true, the result). GET the job for its
progress and, when done, the same result the UI shows plus every verified fact. POST /api/v1/batch takes
many papers at once and returns one job per paper; GET the batch for all of them. Jobs run in arrival
order, BSP_MAX_CONCURRENT_RUNS at a time (default 1); jobs saved as queued or running are queued again
when the server starts, and resume from their checkpoints. Keys in BSP_API_KEYS (comma-separated) or
data/api_keys.txt (one per line) make the X-API-Key header required."""
import asyncio
import json
import os
import queue
import re
import sys
import threading
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, File, Form, Header, UploadFile
from fastapi.responses import JSONResponse

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

router = APIRouter()

_JOBS_DIR = _ROOT / "data" / "api_jobs"
_KEYS_FILE = _ROOT / "data" / "api_keys.txt"
_jobs: dict[str, dict] = {}
_pending: "queue.Queue[str]" = queue.Queue()
_worker_lock = threading.Lock()
_workers: list[threading.Thread] = []
_MAX_RUNS = max(1, int(os.getenv("BSP_MAX_CONCURRENT_RUNS", "1")))     # papers run at the same time
_MAX_BATCH = int(os.getenv("BSP_MAX_BATCH", "200"))                     # papers per batch

# Same input detection as the UI (frontend/static/js/main/08-pipeline-run.js)
_INPUT_TYPES = [
    (r"^PMC\d+$", "pmc", re.I), (r"^\d{5,9}$", "pubmed", 0), (r"^10\.", "url", 0),
    (r"^https?://", "url", 0), (r"^GSE\d+", "geo", re.I), (r"^NCT\d+", "clinicaltrials", re.I),
    (r"^FBgn\d{7}$", "auto", 0), (r"^WBGene\d{8}$", "auto", 0), (r"^MGI:\d+$", "auto", 0),
    (r"^ZDB-GENE-\d{6}-\d+$", "auto", 0), (r"^S\d{9}$", "auto", 0), (r"^RGD:\d+$", "auto", 0),
]


def _input_type(value: str) -> str:
    return next((t for pat, t, fl in _INPUT_TYPES if re.match(pat, value, fl)), "pmc")


def _authorized(key: str) -> bool:
    keys = set(os.getenv("BSP_API_KEYS", "").split(","))
    if _KEYS_FILE.exists():                               # read per call: keys change without a restart
        keys |= set(_KEYS_FILE.read_text().split())
    keys = {k.strip() for k in keys if k.strip()}
    return not keys or key in keys


def _save(job: dict):
    _JOBS_DIR.mkdir(parents=True, exist_ok=True)
    (_JOBS_DIR / f"{job['job_id']}.json").write_text(json.dumps(job, default=str))


def _load(job_id: str) -> dict | None:
    if job_id in _jobs:
        return _jobs[job_id]
    path = _JOBS_DIR / f"{Path(job_id).name}.json"
    if not path.exists():
        return None
    job = json.loads(path.read_text())
    if job["status"] in ("queued", "running"):           # server restarted under it
        job.update(status="failed", error="interrupted by a server restart; submit again")
    return job


def _link(path: str) -> str:
    if not path:
        return ""
    try:
        path = str(Path(path).resolve().relative_to(_ROOT.resolve()))
    except ValueError:
        pass
    return f"/api/file?path={path}"


def _result(doc_id: str) -> dict | None:
    from api.routes.misc import results_for
    res = results_for(doc_id, all_facts=True)
    if res is None:
        return None
    run_dir = Path(res["run_dir"])
    res["links"] = {k: _link(res[k]) for k in ("graph_html", "ver_html", "pln_html") if res.get(k)}
    res["files"] = {str(p.relative_to(run_dir)): _link(str(p))
                    for p in sorted(run_dir.rglob("*")) if p.is_file()}
    return res


def _run_job(job: dict):
    from api.pipeline_runner import run_pipeline

    def emit(event: dict):
        status, layer, data = event.get("status"), event.get("layer"), event.get("data") or {}
        if status not in ("running", "done", "error", "fatal"):
            return
        job.update(layer=layer, message=event.get("message", ""))
        job["events"] = (job["events"] + [{"layer": layer, "status": status, "message": job["message"]}])[-100:]
        if layer == 1 and status == "done":
            job["doc_id"] = data.get("doc_id", "")
        if status in ("error", "fatal"):
            job["error"] = job["message"]
        _save(job)

    job.update(status="running", started_at=time.time())
    _save(job)
    run_pipeline(job["input_type"], job["input_value"], job["output_format"], emit, job["job_id"],
                 source_entity=job["source_entity"])
    result = _result(job["doc_id"]) if job.get("doc_id") and not job.get("error") else None
    job.update(status="done" if result else "failed", finished_at=time.time(), result=result)
    if not result and not job.get("error"):
        job["error"] = "pipeline finished without output"
    _save(job)


def _work():
    while True:
        job = _jobs[_pending.get()]
        try:
            _run_job(job)
        except Exception as exc:
            job.update(status="failed", error=str(exc), finished_at=time.time())
            _save(job)


def _ensure_worker():
    """Keep BSP_MAX_CONCURRENT_RUNS worker threads alive; each takes the next queued job."""
    with _worker_lock:
        _workers[:] = [w for w in _workers if w.is_alive()]
        while len(_workers) < _MAX_RUNS:
            w = threading.Thread(target=_work, daemon=True)
            w.start()
            _workers.append(w)


def _queue_job(input_type: str, input_value: str, label: str, output_format: str,
               source_entity: str, batch_id: str = "") -> dict:
    job_id = uuid.uuid4().hex[:12]
    job = {"job_id": job_id, "batch_id": batch_id, "status": "queued", "input": label,
           "input_type": input_type, "input_value": input_value, "output_format": output_format,
           "source_entity": source_entity, "submitted_at": time.time(), "layer": 0, "message": "",
           "events": [], "doc_id": "", "error": "", "result": None}
    _jobs[job_id] = job
    _save(job)
    _pending.put(job_id)
    return job


def resume_jobs() -> int:
    """At startup: queue again, in submission order, the jobs a restart interrupted (saved as queued or
    running). The pipeline resumes each from its checkpoints. Returns how many were queued."""
    if not _JOBS_DIR.is_dir():
        return 0
    saved = []
    for path in _JOBS_DIR.glob("*.json"):
        try:
            job = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(job, dict) and job.get("job_id") and job.get("status") in ("queued", "running"):
            saved.append(job)
    for job in sorted(saved, key=lambda j: j.get("submitted_at", 0)):
        job.update(status="queued", restarts=job.get("restarts", 0) + 1, message="queued again after a restart")
        _jobs[job["job_id"]] = job
        _save(job)
        _pending.put(job["job_id"])
    if saved:
        _ensure_worker()
    return len(saved)


def active_jobs() -> int:
    """API jobs queued or running, for /api/status."""
    return sum(1 for j in _jobs.values() if j["status"] in ("queued", "running"))


def _view(job: dict) -> dict:
    return {k: v for k, v in job.items() if k not in ("input_type", "input_value")} | {
        "queue_position": list(_pending.queue).index(job["job_id"]) + 1 if job["job_id"] in _pending.queue else 0}


@router.post("/api/v1/extract")
async def extract(
    paper:         str = Form("", description="PMC ID, PubMed ID, DOI, URL or gene ID; or send pdf"),
    pdf:           UploadFile = File(None),
    output_format: str = Form("both", description="neo4j, metta or both"),
    source_entity: str = Form("", description="optional entity tagged on the triples, e.g. FBgn0000022"),
    wait:          bool = Form(False, description="hold the request until the job finishes"),
    x_api_key:     str = Header(""),
):
    """Run one paper through all 8 layers, as the UI does."""
    if not _authorized(x_api_key):
        return JSONResponse({"error": "invalid or missing X-API-Key"}, status_code=401)
    paper = paper.strip()
    if not paper and not pdf:
        return JSONResponse({"error": "send paper or pdf"}, status_code=400)
    if output_format not in ("neo4j", "metta", "both"):
        return JSONResponse({"error": "output_format must be neo4j, metta or both"}, status_code=400)

    if pdf:
        from api.pipeline_utils import save_upload
        input_type, input_value = "pdf", str(save_upload(pdf.file, pdf.filename, _ROOT / "data" / "uploads"))
    else:
        input_type, input_value = _input_type(paper), paper
    job = _queue_job(input_type, input_value, paper or Path(pdf.filename).name, output_format, source_entity)
    _ensure_worker()

    if wait:
        while job["status"] in ("queued", "running"):
            await asyncio.sleep(2)
        return _view(job)
    return JSONResponse(_view(job) | {"status_url": f"/api/v1/extract/{job['job_id']}"}, status_code=202)


@router.post("/api/v1/batch")
async def batch(
    papers:        str = Form("", description="paper IDs, DOIs or URLs, one per line or comma-separated"),
    pdfs:          list[UploadFile] = File(None),
    output_format: str = Form("both", description="neo4j, metta or both"),
    source_entity: str = Form("", description="optional entity tagged on every paper's triples"),
    x_api_key:     str = Header(""),
):
    """Queue many papers at once; one job per paper, run unattended in arrival order."""
    if not _authorized(x_api_key):
        return JSONResponse({"error": "invalid or missing X-API-Key"}, status_code=401)
    return _submit_batch(papers, pdfs, output_format, source_entity, "/api/v1/batch")


@router.get("/api/v1/batch/{batch_id}")
async def batch_status(batch_id: str, x_api_key: str = Header("")):
    """Every paper of a batch: counts by status, then each job (as GET /api/v1/extract/{job_id})."""
    if not _authorized(x_api_key):
        return JSONResponse({"error": "invalid or missing X-API-Key"}, status_code=401)
    return _batch_view(batch_id)


# The UI's own batch routes: same queue, no key (as /api/run).
@router.post("/api/batch")
async def ui_batch(papers: str = Form(""), pdfs: list[UploadFile] = File(None),
                   output_format: str = Form("both"), source_entity: str = Form("")):
    return _submit_batch(papers, pdfs, output_format, source_entity, "/api/batch")


@router.get("/api/batch/{batch_id}")
async def ui_batch_status(batch_id: str):
    return _batch_view(batch_id)


def _submit_batch(papers: str, pdfs, output_format: str, source_entity: str, base: str):
    if output_format not in ("neo4j", "metta", "both"):
        return JSONResponse({"error": "output_format must be neo4j, metta or both"}, status_code=400)
    ids = list(dict.fromkeys(p.strip() for p in re.split(r"[\n,]", papers or "") if p.strip()))   # once each
    files = [f for f in (pdfs or []) if getattr(f, "filename", "")]
    if not ids and not files:
        return JSONResponse({"error": "send papers or pdfs"}, status_code=400)
    if len(ids) + len(files) > _MAX_BATCH:
        return JSONResponse({"error": f"at most {_MAX_BATCH} papers per batch"}, status_code=400)

    from api.pipeline_utils import save_upload
    batch_id = "b" + uuid.uuid4().hex[:11]
    jobs = [_queue_job(_input_type(p), p, p, output_format, source_entity, batch_id) for p in ids]
    jobs += [_queue_job("pdf", str(save_upload(f.file, f.filename, _ROOT / "data" / "uploads")), Path(f.filename).name,
                        output_format, source_entity, batch_id) for f in files]
    _JOBS_DIR.mkdir(parents=True, exist_ok=True)
    (_JOBS_DIR / f"{batch_id}.batch").write_text(json.dumps({"batch_id": batch_id, "submitted_at": time.time(),
                                                             "job_ids": [j["job_id"] for j in jobs]}))
    _ensure_worker()
    return JSONResponse({"batch_id": batch_id, "papers": len(jobs), "status_url": f"{base}/{batch_id}",
                         "jobs": [{"job_id": j["job_id"], "input": j["input"]} for j in jobs]}, status_code=202)


def _batch_view(batch_id: str):
    path = _JOBS_DIR / f"{Path(batch_id).name}.batch"
    if not path.exists():
        return JSONResponse({"error": "unknown batch"}, status_code=404)
    jobs = [j for j in (_load(i) for i in json.loads(path.read_text())["job_ids"]) if j]
    counts: dict = {}
    for j in jobs:
        counts[j["status"]] = counts.get(j["status"], 0) + 1
    return {"batch_id": batch_id, "papers": len(jobs), "counts": counts,
            "finished": all(j["status"] in ("done", "failed") for j in jobs),
            "jobs": [{k: v for k, v in _view(j).items() if k not in ("result", "events")} for j in jobs]}


@router.get("/api/v1/extract/{job_id}")
async def extract_status(job_id: str, x_api_key: str = Header("")):
    """Progress of a job; when status is done, result holds the outputs and every verified fact."""
    if not _authorized(x_api_key):
        return JSONResponse({"error": "invalid or missing X-API-Key"}, status_code=401)
    job = _load(job_id)
    if job is None:
        return JSONResponse({"error": "unknown job"}, status_code=404)
    return _view(job)
