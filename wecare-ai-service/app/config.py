"""Central configuration.

Every setting comes from an environment variable (or the .env file), so
nothing is hard-coded and no secret ever lives in source code.
"""
import os
from pathlib import Path

try:  # python-dotenv is optional; the core logic works without it
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

SERVICE_ROOT = Path(__file__).resolve().parent.parent


def _path(name: str, default: Path) -> Path:
    value = os.getenv(name)
    return Path(value) if value else default


CHUNKS_FILE = _path("WECARE_CHUNKS_FILE", SERVICE_ROOT / "data" / "normalized_chunks.jsonl")
SUMMARIES_DIR = _path("WECARE_SUMMARIES_DIR", SERVICE_ROOT / "data" / "summaries")

# extractive = no LLM (deterministic baseline, works fully offline)
# anthropic  = hosted Claude API (needs ANTHROPIC_API_KEY and mentor approval)
# ollama     = local model served by Ollama
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "extractive").strip().lower()
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "")
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "")
LLM_TIMEOUT_SECONDS = int(os.getenv("LLM_TIMEOUT_SECONDS", "120"))

# Redaction is ON by default. Only turn it off for a local model.
REDACT_BEFORE_LLM = os.getenv("REDACT_BEFORE_LLM", "true").strip().lower() != "false"

# Maximum evidence items handed to the LLM per investigation.
MAX_EVIDENCE_ITEMS = int(os.getenv("MAX_EVIDENCE_ITEMS", "30"))

# ---- Runtime ingestion of new TSRs -------------------------------------------
INGESTED_DIR = _path("WECARE_INGESTED_DIR", SERVICE_ROOT / "data" / "ingested")
JOBS_FILE = _path("WECARE_JOBS_FILE", SERVICE_ROOT / "data" / "jobs.json")
# Apurva's parser, run unchanged as a subprocess (see vendor/apurva_parser/README.md)
PARSER_PATH = _path("WECARE_PARSER_PATH", SERVICE_ROOT / "vendor" / "apurva_parser" / "parser.py")
PARSER_TIMEOUT_SECONDS = int(os.getenv("PARSER_TIMEOUT_SECONDS", "600"))
MAX_TSR_MB = int(os.getenv("MAX_TSR_MB", "200"))                 # compressed upload size
MAX_UNCOMPRESSED_MB = int(os.getenv("MAX_UNCOMPRESSED_MB", "2048"))  # zip-bomb guard
MAX_ZIP_ENTRIES = int(os.getenv("MAX_ZIP_ENTRIES", "50000"))
# Only download TSRs from these host suffixes (presigned S3 URLs) - SSRF guard
ALLOWED_DOWNLOAD_HOST_SUFFIXES = tuple(
    h.strip().lower() for h in os.getenv("ALLOWED_DOWNLOAD_HOST_SUFFIXES", ".amazonaws.com").split(",") if h.strip())

# ---- Service-to-service authentication -----------------------------------------
# Shared secret the Node backend sends in the X-API-Key header. If empty, the
# API is UNAUTHENTICATED (local development only - /health reports this).
API_KEY = os.getenv("AI_SERVICE_API_KEY", "").strip()

# ---- Generic OpenAI-compatible endpoint (vLLM, LM Studio, private gateways) ---
OPENAI_COMPAT_BASE_URL = os.getenv("OPENAI_COMPAT_BASE_URL", "")
OPENAI_COMPAT_API_KEY = os.getenv("OPENAI_COMPAT_API_KEY", "")
OPENAI_COMPAT_MODEL = os.getenv("OPENAI_COMPAT_MODEL", "")

# ---- Local model tuning (Ollama on a CPU-only laptop) ---------------------------
OLLAMA_NUM_CTX = int(os.getenv("OLLAMA_NUM_CTX", "8192"))       # prompt (~3-5k tokens) + answer
OLLAMA_NUM_PREDICT = int(os.getenv("OLLAMA_NUM_PREDICT", "1500"))  # cap answer length (= time)
OLLAMA_KEEP_ALIVE = os.getenv("OLLAMA_KEEP_ALIVE", "15m")         # keep the model loaded between runs
LLM_MAX_ATTEMPTS = max(1, int(os.getenv("LLM_MAX_ATTEMPTS", "2")))  # 1 = no retry

# ---- What the LLM is allowed to do ------------------------------------------------
# report (default): findings stay rule-based for traceability; Qwen writes the
#   four-section investigation narrative from retrieved evidence. Coverage-check
#   prose is NOT appended to a successful LLM report.
# suggestions: findings from rules; the LLM only adds labelled, guarded
#   "AI suggestions - not verified" (possible causes + what to check).
# full: earlier hybrid (LLM writes findings + rule coverage check). Kept for the record.
LLM_ROLE = os.getenv("LLM_ROLE", "report").strip().lower()

# Local embedding retrieval over text/log chunks for the ticket under investigation.
# Default on. Tests force this off so they never load a Hugging Face model.
# The model is loaded from the local cache only (no download, no external API).
SEMANTIC_RETRIEVAL = os.getenv("WECARE_SEMANTIC_RETRIEVAL", "true").strip().lower() != "false"
SEMANTIC_MAX_CHUNKS = max(0, int(os.getenv("WECARE_SEMANTIC_MAX_CHUNKS", "5")))
