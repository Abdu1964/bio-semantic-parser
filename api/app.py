"""Bio Semantic Parser — FastAPI backend server (REST API + WebSocket)."""
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
load_dotenv()

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from api.routes.query        import router as _query_router
from api.routes.sources      import router as _sources_router
from api.routes.pipeline     import router as _pipeline_router
from api.routes.human_review import router as _hr_router
from api.routes.kg               import router as _kg_router
from api.routes.kg_editor        import router as _kg_editor_router
from api.routes.source_grounding import router as _sg_router
from api.routes.misc             import router as _misc_router
from api.routes.export           import router as _export_router
from api.routes.extract_api      import router as _extract_router

_pln_router = None
if os.getenv("ENABLE_PLN", "false").lower() == "true":     # PLN routes only when enabled
    try:
        from pln.integration.api_routes import router as _pln_router
    except Exception:
        pass


@asynccontextmanager
async def _lifespan(application):
    import threading
    from api.pipeline_runner import warm_models
    threading.Thread(target=warm_models, daemon=True).start()
    from api.routes.extract_api import resume_jobs
    resume_jobs()                                  # API and batch jobs a restart interrupted run again
    yield


app = FastAPI(title="Bio Semantic Parser", lifespan=_lifespan)
app.add_middleware(GZipMiddleware, minimum_size=1000)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

app.include_router(_query_router)
app.include_router(_sources_router)
app.include_router(_pipeline_router)
app.include_router(_hr_router)
app.include_router(_kg_router)
app.include_router(_kg_editor_router)
app.include_router(_sg_router)
app.include_router(_misc_router)
app.include_router(_export_router)
app.include_router(_extract_router)
if _pln_router:
    app.include_router(_pln_router)

_STATIC = _ROOT / "frontend" / "static"
if _STATIC.exists():
    app.mount("/static", StaticFiles(directory=_STATIC), name="static")

    @app.get("/{full_path:path}", include_in_schema=False)
    async def _serve_spa(full_path: str):
        return FileResponse(_STATIC / "index.html")
