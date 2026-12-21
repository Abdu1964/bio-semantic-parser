"""Batch API: many papers in one call, one job each; jobs a restart interrupted are queued again."""
import io
import json
import queue

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routes import extract_api as X


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(X, "_JOBS_DIR", tmp_path / "jobs")
    monkeypatch.setattr(X, "_ROOT", tmp_path)
    monkeypatch.setattr(X, "_jobs", {})
    monkeypatch.setattr(X, "_pending", queue.Queue())
    monkeypatch.setattr(X, "_ensure_worker", lambda: None)          # no pipeline runs in these tests
    monkeypatch.setattr(X, "_authorized", lambda key: True)
    app = FastAPI()
    app.include_router(X.router)
    return TestClient(app)


def test_batch_queues_one_job_per_paper(api):
    r = api.post("/api/v1/batch", data={"papers": "PMC123\n35711023, PMC123\n10.1000/xyz"},
                 files=[("pdfs", ("paper.pdf", io.BytesIO(b"%PDF-1.4"), "application/pdf"))])
    assert r.status_code == 202
    body = r.json()
    assert body["papers"] == 4                                          # the repeated PMC123 counts once
    assert X._pending.qsize() == 4
    s = api.get(body["status_url"]).json()
    assert s["counts"] == {"queued": 4} and not s["finished"]
    assert [j["queue_position"] for j in s["jobs"]] == [1, 2, 3, 4]


def test_batch_needs_papers_and_respects_the_limit(api, monkeypatch):
    assert api.post("/api/v1/batch", data={"papers": " \n "}).status_code == 400
    monkeypatch.setattr(X, "_MAX_BATCH", 2)
    assert api.post("/api/v1/batch", data={"papers": "PMC1,PMC2,PMC3"}).status_code == 400


def test_unknown_batch_is_404(api):
    assert api.get("/api/v1/batch/bnothere").status_code == 404


def test_interrupted_jobs_are_queued_again_in_order(api, tmp_path):
    d = tmp_path / "jobs"
    d.mkdir(parents=True, exist_ok=True)
    for jid, status, t in (("j2", "queued", 2), ("j1", "running", 1), ("j3", "done", 3)):
        (d / f"{jid}.json").write_text(json.dumps({"job_id": jid, "status": status, "submitted_at": t}))
    assert X.resume_jobs() == 2
    assert list(X._pending.queue) == ["j1", "j2"]
    assert X._jobs["j1"]["status"] == "queued" and X._jobs["j1"]["restarts"] == 1


def test_workers_match_the_concurrent_run_limit(monkeypatch):
    import threading
    stop = threading.Event()
    monkeypatch.setattr(X, "_work", stop.wait)
    monkeypatch.setattr(X, "_workers", [])
    monkeypatch.setattr(X, "_MAX_RUNS", 3)
    X._ensure_worker()
    X._ensure_worker()                                                  # a second call starts no more
    assert sum(w.is_alive() for w in X._workers) == 3
    stop.set()


def test_ui_batch_routes_need_no_key(api, monkeypatch):
    monkeypatch.setattr(X, "_authorized", lambda key: False)
    assert api.post("/api/v1/batch", data={"papers": "PMC1"}).status_code == 401
    r = api.post("/api/batch", data={"papers": "PMC1\nPMC2"})
    assert r.status_code == 202 and r.json()["status_url"].startswith("/api/batch/")
    assert api.get(r.json()["status_url"]).json()["papers"] == 2
