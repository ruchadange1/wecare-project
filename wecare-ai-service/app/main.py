"""WeCare AI Service - automatic investigation API (no chatbot, no user question).

Run:  python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
Docs: http://localhost:8000/docs

Every endpoint except /health requires the X-API-Key header when
AI_SERVICE_API_KEY is set (it must be set for any shared or demo environment).
"""
import hmac
import json
import logging
import shutil
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app import config
from app.ingest import IngestError, JobStore, download_tsr, ingest, validate_file_name
from app.investigation import InvestigationEngine, InvestigationError
from app.load_chunks import load_chunks

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("wecare-ai-service")


class InvestigationRequest(BaseModel):
    service_tag: str = Field(..., min_length=1, max_length=32, pattern=r"^[A-Za-z0-9]+$", examples=["4PK5MP2"])
    source_tsr: Optional[str] = Field(None, max_length=200)
    ticket_number: Optional[str] = Field(None, max_length=100)
    upload_id: Optional[str] = Field(None, max_length=100)


class IngestUrlRequest(BaseModel):
    download_url: str = Field(..., max_length=4096)
    file_name: str = Field(..., max_length=200)
    upload_id: Optional[str] = Field(None, max_length=100, pattern=r"^[A-Za-z0-9-]+$")
    ticket_number: Optional[str] = Field(None, max_length=100)
    expected_service_tag: Optional[str] = Field(None, max_length=32)
    force: bool = False


@asynccontextmanager
async def lifespan(app: FastAPI):
    store, report = load_chunks(config.CHUNKS_FILE, extra_dir=config.INGESTED_DIR)
    if not report.ok:
        logger.warning("Chunk validation problems: %d", len(report.problems))
    app.state.engine = InvestigationEngine(store)
    app.state.jobs = JobStore()
    app.state.validation = report
    if not config.API_KEY:
        logger.warning("AI_SERVICE_API_KEY is not set: the API is UNAUTHENTICATED (local development only)")
    if config.LLM_PROVIDER not in ("ollama", "extractive"):
        logger.error("Unsupported LLM_PROVIDER '%s'. Set LLM_PROVIDER=ollama in .env.", config.LLM_PROVIDER)
    logger.info("Ready: %d chunks, %d TSRs, LLM provider=%s, semantic=%s",
                len(store), len(store.datasets()), config.LLM_PROVIDER,
                "enabled" if config.SEMANTIC_RETRIEVAL else "disabled")
    yield


app = FastAPI(title="WeCare AI Service", version="1.1", lifespan=lifespan)
# Called server-to-server by the Node backend; browsers never call it directly.
app.add_middleware(CORSMiddleware, allow_origins=[], allow_methods=["GET", "POST"])


def require_api_key(x_api_key: Optional[str] = Header(None)) -> None:
    if not config.API_KEY:
        return
    if not x_api_key or not hmac.compare_digest(x_api_key.encode(), config.API_KEY.encode()):
        raise HTTPException(status_code=401, detail="Missing or invalid X-API-Key")


AUTH = [Depends(require_api_key)]


@app.exception_handler(InvestigationError)
async def investigation_error_handler(request: Request, exc: InvestigationError):
    return JSONResponse(status_code=exc.status_code, content={"error": str(exc)})


@app.exception_handler(IngestError)
async def ingest_error_handler(request: Request, exc: IngestError):
    return JSONResponse(status_code=exc.status_code, content={"error": str(exc), "code": exc.code})


def _engine(request: Request) -> InvestigationEngine:
    return request.app.state.engine


def _jobs(request: Request) -> JobStore:
    return request.app.state.jobs


@app.get("/health")
def health(request: Request):
    engine = _engine(request)
    return {
        "status": "ok",
        "service": "wecare-ai-service",
        "chunks_loaded": len(engine.store),
        "tsr_datasets": len(engine.store.datasets()),
        "validation_problems": len(request.app.state.validation.problems),
        "llm_provider": config.LLM_PROVIDER,
        "llm_role": config.LLM_ROLE,
        "auth": "enabled" if config.API_KEY else "DISABLED",
    }


@app.get("/ready")
def ready(request: Request):
    """Readiness check: returns 200 only when ALL mandatory production components are
    correctly configured and reachable.

    Mandatory in production:
      - BGE embedding model loaded (when WECARE_SEMANTIC_RETRIEVAL=true)
      - Ollama reachable (when LLM_PROVIDER=ollama)
      - Configured Ollama model available
      - API key set

    Returns 200 {"ready": true} when all mandatory checks pass.
    Returns 503 {"ready": false, "details": {...}} listing every failing check.
    """
    import urllib.request as _req
    import urllib.error as _err

    issues: dict = {}
    not_ready: list = []

    # 1. BGE embedding model — mandatory when SEMANTIC_RETRIEVAL=true
    if config.SEMANTIC_RETRIEVAL:
        # 1a. Budget must be > 0; zero means no search would ever run.
        if config.SEMANTIC_MAX_CHUNKS <= 0:
            issues["semantic_budget"] = (
                f"WECARE_SEMANTIC_MAX_CHUNKS={config.SEMANTIC_MAX_CHUNKS} — "
                "must be > 0 when WECARE_SEMANTIC_RETRIEVAL=true"
            )
            not_ready.append("semantic_budget")
        else:
            issues["semantic_budget"] = "ok"

        # 1b. BGE embedding model must be loadable.
        from app.semantic import get_runtime_embedder
        embedder, err = get_runtime_embedder()
        if embedder is None:
            issues["bge_model"] = err or "unavailable"
            not_ready.append("bge_model")
        else:
            issues["bge_model"] = "ok"
    else:
        # SEMANTIC_RETRIEVAL=false is only allowed for evaluation/tests.
        # Flag it as not production-ready.
        issues["bge_model"] = "DISABLED — set WECARE_SEMANTIC_RETRIEVAL=true for production"
        issues["semantic_budget"] = "not checked (retrieval disabled)"
        not_ready.append("bge_model")

    # 2. Ollama connectivity — mandatory when LLM_PROVIDER=ollama
    if config.LLM_PROVIDER == "ollama":
        try:
            with _req.urlopen(f"{config.OLLAMA_URL}/api/tags", timeout=5) as resp:
                data = json.loads(resp.read().decode())
                available = [m.get("name", "") for m in data.get("models", [])]
                model_ok = any(
                    config.OLLAMA_MODEL == m or config.OLLAMA_MODEL == m.split(":")[0]
                    for m in available
                )
                issues["ollama"] = "ok"
                if model_ok:
                    issues["ollama_model"] = "ok"
                else:
                    issues["ollama_model"] = (
                        f"model '{config.OLLAMA_MODEL}' not found; "
                        f"available: {available}. "
                        f"Run: ollama pull {config.OLLAMA_MODEL}"
                    )
                    not_ready.append("ollama_model")
        except _err.URLError as exc:
            issues["ollama"] = f"unreachable: {exc}"
            issues["ollama_model"] = "unknown (Ollama unreachable)"
            not_ready.extend(["ollama", "ollama_model"])
        except Exception as exc:
            issues["ollama"] = f"error: {exc}"
            issues["ollama_model"] = "unknown"
            not_ready.extend(["ollama", "ollama_model"])
    else:
        # extractive is only for evaluation — not a production LLM provider.
        issues["ollama"] = f"LLM_PROVIDER={config.LLM_PROVIDER!r} — set LLM_PROVIDER=ollama for production"
        issues["ollama_model"] = "not applicable"
        if config.LLM_PROVIDER != "extractive":
            not_ready.append("ollama")
        # extractive is explicitly flagged as not production-ready
        elif config.LLM_PROVIDER == "extractive":
            issues["ollama"] = "LLM_PROVIDER=extractive (evaluation/test mode only — not production)"
            not_ready.append("ollama")

    # 3. API key — mandatory in any shared/production deployment
    if config.API_KEY:
        issues["auth"] = "ok"
    else:
        issues["auth"] = "MISSING — set AI_SERVICE_API_KEY in .env"
        not_ready.append("auth")

    if not_ready:
        return JSONResponse(
            status_code=503,
            content={"ready": False, "not_ready": not_ready, "details": issues},
        )
    return {"ready": True, "details": issues}


@app.get("/datasets", dependencies=AUTH)
def datasets(request: Request):
    return _engine(request).store.datasets()


@app.post("/investigations", dependencies=AUTH)
def create_investigation(body: InvestigationRequest, request: Request):
    """Run the automatic investigation for a TSR already loaded, and save it."""
    try:
        return _engine(request).investigate(
            service_tag=body.service_tag, source_tsr=body.source_tsr,
            ticket_number=body.ticket_number, upload_id=body.upload_id)
    except InvestigationError:
        raise
    except Exception:
        logger.exception("Investigation failed for %s", body.service_tag)
        raise HTTPException(status_code=500, detail="Investigation failed; see AI service logs.")


@app.get("/investigations/{service_tag}", dependencies=AUTH)
def get_investigation(service_tag: str, request: Request, source_tsr: Optional[str] = None):
    result = _engine(request).load_saved(service_tag, source_tsr)
    if result is None:
        raise HTTPException(status_code=404, detail="No investigation has been generated yet for this TSR.")
    return result


@app.get("/evidence/{chunk_id}", dependencies=AUTH)
def get_evidence(chunk_id: str, request: Request):
    """Full source record behind a citation (for "view source"). Returns raw
    diagnostic content, which is why the endpoint requires the API key."""
    chunk = _engine(request).store.get(chunk_id)
    if chunk is None:
        raise HTTPException(status_code=404, detail="Unknown chunk_id")
    return {
        "chunk_id": chunk.chunk_id,
        "stable_ref": f"{chunk.source_tsr}::{chunk.file}::{chunk.line_range}",
        "service_tag": chunk.service_tag, "source_tsr": chunk.source_tsr,
        "file": chunk.file, "line_range": chunk.line_range, "timestamp": chunk.timestamp,
        "severity": chunk.severity, "message_id": chunk.message_id, "content": chunk.content,
    }


# ------------------------------------------------------------------ ingestion
def _run_and_cleanup(engine, jobs, job_id, tmp_dir: Path, zip_path: Path, **kwargs):
    try:
        ingest(engine, jobs, job_id, zip_path, **kwargs)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _download_and_ingest(engine, jobs, job_id, tmp_dir: Path, url: str, **kwargs):
    zip_path = tmp_dir / "upload.zip"
    try:
        jobs.update(job_id, status="downloading")
        download_tsr(url, zip_path)
    except IngestError as exc:
        jobs.update(job_id, status="failed", error={"code": exc.code, "message": str(exc)})
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return
    _run_and_cleanup(engine, jobs, job_id, tmp_dir, zip_path, **kwargs)


@app.post("/ingest/upload", status_code=202, dependencies=AUTH)
async def ingest_upload(request: Request, background: BackgroundTasks,
                        file: UploadFile = File(...),
                        upload_id: Optional[str] = Form(None),
                        ticket_number: Optional[str] = Form(None),
                        expected_service_tag: Optional[str] = Form(None),
                        force: bool = Form(False)):
    """Local/demo path: send the TSR file directly. Processing runs in the background;
    poll GET /jobs/{job_id}."""
    name = validate_file_name(file.filename or "")
    tmp_dir = Path(tempfile.mkdtemp(prefix="wecare_upload_"))
    zip_path, limit, written = tmp_dir / "upload.zip", config.MAX_TSR_MB * 1024 * 1024, 0
    with open(zip_path, "wb") as out:
        while True:
            block = await file.read(1024 * 1024)
            if not block:
                break
            written += len(block)
            if written > limit:
                out.close()
                shutil.rmtree(tmp_dir, ignore_errors=True)
                raise IngestError("too_large", f"TSR exceeds the {config.MAX_TSR_MB} MB limit.", 413)
            out.write(block)
    job = _jobs(request).create(upload_id, name, upload_id=upload_id, ticket_number=ticket_number)
    background.add_task(_run_and_cleanup, _engine(request), _jobs(request), job["job_id"], tmp_dir, zip_path,
                        file_name=name, expected_service_tag=expected_service_tag,
                        ticket_number=ticket_number, upload_id=upload_id, force=force)
    return job


@app.post("/ingest/url", status_code=202, dependencies=AUTH)
def ingest_url(body: IngestUrlRequest, request: Request, background: BackgroundTasks):
    """Backend path: the Node server sends a short-lived presigned S3 download URL,
    so AWS credentials stay in Node only."""
    name = validate_file_name(body.file_name)
    tmp_dir = Path(tempfile.mkdtemp(prefix="wecare_url_"))
    job = _jobs(request).create(body.upload_id, name, upload_id=body.upload_id,
                                ticket_number=body.ticket_number)
    background.add_task(_download_and_ingest, _engine(request), _jobs(request), job["job_id"], tmp_dir,
                        body.download_url, file_name=name, expected_service_tag=body.expected_service_tag,
                        ticket_number=body.ticket_number, upload_id=body.upload_id, force=body.force)
    return job


@app.get("/jobs/{job_id}", dependencies=AUTH)
def get_job(job_id: str, request: Request):
    """Ingestion status; includes the investigation once completed."""
    job = _jobs(request).get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Unknown job")
    if job["status"] == "completed":
        job["investigation"] = _engine(request).load_saved(job["service_tag"], job["source_tsr"])
    return job
