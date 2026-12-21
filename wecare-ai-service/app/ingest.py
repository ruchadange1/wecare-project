"""TSR ingestion: a newly uploaded TSR -> normalized chunks -> investigation.

Apurva's parser is run UNCHANGED as a subprocess (it is a script that parses
every *.pl.zip in ./data and writes ./normalized_chunks.jsonl). For one TSR we
give it a private temporary folder containing only that file.

Safety checks happen BEFORE her code runs:
  * file name must look like a TSR (TSR<14 digits>_<SERVICETAG>.pl.zip) - this is
    also what her parser needs to read the service tag
  * size limit, valid zip, entry-count limit, total uncompressed size limit
    (zip-bomb guard: her parser reads each member fully into memory)
  * no shell: subprocess gets a fixed argument list and a timeout
Her chunk_ids restart at chunk_000001 on every run, so they are prefixed with
the TSR name to stay unique and stable for that TSR.
"""
import json
import logging
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from app import config
from app.load_chunks import ValidationReport, parse_lines

# Deferred import avoids a circular dependency at module load time.
def _get_investigation_error_class():
    from app.investigation import InvestigationError
    return InvestigationError

logger = logging.getLogger(__name__)

TSR_NAME_RE = re.compile(r"^TSR\d{14}_[A-Za-z0-9]+\.pl\.zip$", re.IGNORECASE)
SUPPORTED_SUFFIXES = (".log", ".txt", ".xml")  # same list as the parser


class IngestError(Exception):
    """A TSR that cannot be ingested. `code` is stable for the API/dashboard."""

    def __init__(self, code: str, message: str, status_code: int = 422):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


@dataclass
class ParsedTSR:
    service_tag: str
    source_tsr: str
    lines: List[str]          # normalized JSON lines with remapped chunk_ids
    parser_report: dict


def validate_file_name(file_name: str) -> str:
    name = Path(file_name or "").name  # strip any path a client might send
    if not TSR_NAME_RE.match(name):
        raise IngestError("invalid_file_name",
                          "Expected a TSR bundle named like TSR20260731160128_4PK5MP2.pl.zip")
    return name


def validate_zip(path: Path) -> Dict[str, int]:
    size = path.stat().st_size
    if size == 0:
        raise IngestError("empty_file", "The uploaded file is empty.")
    if size > config.MAX_TSR_MB * 1024 * 1024:
        raise IngestError("too_large", f"TSR exceeds the {config.MAX_TSR_MB} MB limit.", 413)
    try:
        with zipfile.ZipFile(path) as zf:
            infos = zf.infolist()
    except zipfile.BadZipFile:
        raise IngestError("invalid_zip", "The file is not a valid ZIP archive.") from None
    if len(infos) > config.MAX_ZIP_ENTRIES:
        raise IngestError("too_many_entries", f"TSR has more than {config.MAX_ZIP_ENTRIES} entries.")
    total = sum(i.file_size for i in infos)
    if total > config.MAX_UNCOMPRESSED_MB * 1024 * 1024:
        raise IngestError("too_large_uncompressed",
                          f"TSR expands beyond {config.MAX_UNCOMPRESSED_MB} MB (possible zip bomb).", 413)
    supported = sum(1 for i in infos if not i.is_dir() and i.filename.lower().endswith(SUPPORTED_SUFFIXES))
    if supported == 0:
        raise IngestError("no_supported_files", "The TSR contains no .txt, .log or .xml files.")
    return {"entries": len(infos), "supported_files": supported, "uncompressed_bytes": total}


def run_parser(zip_path: Path, file_name: str) -> ParsedTSR:
    parser = Path(config.PARSER_PATH)
    if not parser.exists():
        raise IngestError("parser_missing", f"Parser not found at {parser}", 500)
    workdir = Path(tempfile.mkdtemp(prefix="wecare_tsr_"))
    try:
        (workdir / "data").mkdir()
        shutil.copyfile(zip_path, workdir / "data" / file_name)
        try:
            result = subprocess.run([sys.executable, str(parser)], cwd=workdir,
                                    capture_output=True, text=True,
                                    timeout=config.PARSER_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            raise IngestError("parser_timeout",
                              f"Parser did not finish within {config.PARSER_TIMEOUT_SECONDS} s.", 500) from None
        out_file, report_file = workdir / "normalized_chunks.jsonl", workdir / "parser_report.json"
        if result.returncode != 0 or not out_file.exists():
            # Log only the last line of stderr: it names the error, not file contents.
            last = (result.stderr or "").strip().splitlines()[-1:] or ["no output"]
            logger.error("Parser failed for %s: %s", file_name, last[0][:200])
            raise IngestError("parser_failed", "The parser could not process this TSR.", 500)
        report = json.loads(report_file.read_text(encoding="utf-8")) if report_file.exists() else {}
        raw_lines = out_file.read_text(encoding="utf-8").splitlines()
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    if not raw_lines:
        reasons = report.get("skipped_files") or report.get("xml_errors") or []
        raise IngestError("empty_extraction", f"No content could be extracted ({len(reasons)} file errors).")

    stem = file_name[: -len(".pl.zip")]
    lines, tags = [], set()
    for line in raw_lines:
        record = json.loads(line)
        record["chunk_id"] = f"{stem}__{record['chunk_id']}"  # unique + stable per TSR
        tags.add(record.get("service_tag"))
        lines.append(json.dumps(record, ensure_ascii=False))
    return ParsedTSR(service_tag=sorted(t for t in tags if t)[0], source_tsr=file_name,
                     lines=lines, parser_report=report)


class JobStore:
    """Ingestion job status, persisted to a small JSON file (no database needed)."""

    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path or config.JOBS_FILE)
        self._lock = threading.Lock()
        self._jobs: Dict[str, dict] = {}
        if self.path.exists():
            try:
                self._jobs = json.loads(self.path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                logger.warning("Could not read %s; starting with no job history", self.path)

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._jobs, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def create(self, job_id: Optional[str], file_name: str, **meta) -> dict:
        job_id = job_id or str(uuid.uuid4())
        with self._lock:
            job = {"job_id": job_id, "status": "queued", "file_name": file_name,
                   "created_at": _now(), "updated_at": _now(), "error": None,
                   "warnings": [], "service_tag": None, "source_tsr": None, **meta}
            self._jobs[job_id] = job
            self._save()
            return dict(job)

    def update(self, job_id: str, **changes) -> dict:
        with self._lock:
            job = self._jobs[job_id]
            job.update(changes, updated_at=_now())
            self._save()
            return dict(job)

    def get(self, job_id: str) -> Optional[dict]:
        with self._lock:
            job = self._jobs.get(job_id)
            return dict(job) if job else None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def download_tsr(url: str, dest: Path) -> None:
    """Download from a presigned URL. Only https and allow-listed hosts (SSRF guard)."""
    parsed = urllib.parse.urlparse(url or "")
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not any(host.endswith(s) for s in config.ALLOWED_DOWNLOAD_HOST_SUFFIXES):
        raise IngestError("download_not_allowed", "Download URL must be https on an allowed host.", 400)
    limit = config.MAX_TSR_MB * 1024 * 1024
    try:
        with urllib.request.urlopen(url, timeout=120) as resp, open(dest, "wb") as out:
            read = 0
            while True:
                block = resp.read(1024 * 1024)
                if not block:
                    break
                read += len(block)
                if read > limit:
                    raise IngestError("too_large", f"TSR exceeds the {config.MAX_TSR_MB} MB limit.", 413)
                out.write(block)
    except urllib.error.URLError as exc:
        # Never log the URL: a presigned URL is a temporary credential.
        logger.error("TSR download failed: %s", type(exc).__name__)
        raise IngestError("download_failed", "Could not download the TSR.", 502) from None


def ingest(engine, jobs: JobStore, job_id: str, zip_path: Path, file_name: str,
           expected_service_tag: Optional[str] = None, ticket_number: Optional[str] = None,
           upload_id: Optional[str] = None, force: bool = False) -> dict:
    """Full pipeline for one TSR. Always leaves the job 'completed' or 'failed'."""
    started = time.perf_counter()
    try:
        jobs.update(job_id, status="validating")
        name = validate_file_name(file_name)
        stats = validate_zip(zip_path)
        warnings = []

        if engine.store.has_tsr(name) and not force:
            warnings.append("This TSR was already ingested; the existing data was re-investigated.")
            service_tag = next(d["service_tag"] for d in engine.store.datasets() if d["source_tsr"] == name)
            parser_report = {}

            # Issue 6: validate device identity even for duplicate uploads.
            # The previously-stored tag is the authoritative identity.
            if expected_service_tag and expected_service_tag.strip().upper() != service_tag.upper():
                raise IngestError(
                    "device_mismatch",
                    f"Upload was registered for device {expected_service_tag}, "
                    f"but the TSR belongs to {service_tag}. Ingestion rejected.",
                    422,
                )
        else:
            jobs.update(job_id, status="parsing")
            parsed = run_parser(zip_path, name)
            service_tag = parsed.service_tag

            # ── Device identity check BEFORE persisting ──────────────────────
            # Reject the TSR if it belongs to a different device than expected.
            # This check runs before engine.add_tsr() so a mismatch never
            # writes any data to the store.
            if expected_service_tag and expected_service_tag.strip().upper() != service_tag.upper():
                raise IngestError(
                    "device_mismatch",
                    f"Upload was registered for device {expected_service_tag}, "
                    f"but the TSR belongs to {service_tag}. Ingestion rejected.",
                    422,
                )

            report = ValidationReport()
            chunks = parse_lines(parsed.lines, report, set())
            if not chunks:
                raise IngestError("empty_extraction", "No valid records were extracted from this TSR.")
            if report.problems:
                warnings.append(f"{len(report.problems)} extracted records were invalid and skipped.")
            skipped = (parsed.parser_report.get("skipped_files") or []) + (parsed.parser_report.get("xml_errors") or [])
            if skipped:
                warnings.append(f"{len(skipped)} files inside the TSR could not be parsed (partial extraction).")
            engine.add_tsr(chunks, parsed.lines, replace=force)
            parser_report = parsed.parser_report

        jobs.update(job_id, status="investigating", service_tag=service_tag, source_tsr=name)
        try:
            result = engine.investigate(service_tag, source_tsr=name, ticket_number=ticket_number,
                                        upload_id=upload_id)
        except _get_investigation_error_class() as inv_exc:
            # Issue 4: InvestigationError from mandatory semantic failure must produce
            # a clear job error rather than an opaque "internal_error".
            code = "semantic_unavailable" if "mandatory" in str(inv_exc).lower() else "investigation_failed"
            return jobs.update(job_id, status="failed",
                               error={"code": code, "message": str(inv_exc)})
        # Requirement: a completed AI job must not be labelled as LLM-generated
        # when mandatory semantic search failed.
        method = result.get("method", {})
        if (method.get("semantic_retrieval") == "unavailable"
                and method.get("report_source") == "llm"):
            # The LLM ran but semantic evidence was missing — flag this explicitly.
            warnings.append(
                "Semantic retrieval was unavailable; the LLM report may be incomplete."
            )
        return jobs.update(job_id, status="completed", warnings=warnings, zip_stats=stats,
                           parser_skipped=len((parser_report or {}).get("skipped_files") or []),
                           investigation_id=result["investigation_id"],
                           seconds=round(time.perf_counter() - started, 1))
    except IngestError as exc:
        logger.warning("Ingestion %s failed: %s", job_id, exc.code)
        return jobs.update(job_id, status="failed", error={"code": exc.code, "message": str(exc)})
    except Exception:  # never leave a job stuck in a running state
        logger.exception("Ingestion %s crashed", job_id)
        return jobs.update(job_id, status="failed",
                           error={"code": "internal_error", "message": "Unexpected error; see AI service logs."})
