"""Central configuration — Ollama-only production LLM.

Every setting comes from an environment variable (or the .env file).
No secret ever lives in source code.

LLM provider: Ollama is the only production provider.
  - anthropic and openai_compatible execution paths are removed from production.
  - extractive is kept for evaluation and testing only.

Semantic retrieval: mandatory in production (WECARE_SEMANTIC_RETRIEVAL=true).
"""
import os
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

SERVICE_ROOT = Path(__file__).resolve().parent.parent


def _path(name: str, default: Path) -> Path:
    value = os.getenv(name)
    return Path(value) if value else default


# ── Data locations ────────────────────────────────────────────────────────────
CHUNKS_FILE = _path("WECARE_CHUNKS_FILE", SERVICE_ROOT / "data" / "normalized_chunks.jsonl")
SUMMARIES_DIR = _path("WECARE_SUMMARIES_DIR", SERVICE_ROOT / "data" / "summaries")
INGESTED_DIR = _path("WECARE_INGESTED_DIR", SERVICE_ROOT / "data" / "ingested")
JOBS_FILE = _path("WECARE_JOBS_FILE", SERVICE_ROOT / "data" / "jobs.json")
PARSER_PATH = _path("WECARE_PARSER_PATH", SERVICE_ROOT / "vendor" / "apurva_parser" / "parser.py")

# ── LLM — Ollama only ─────────────────────────────────────────────────────────
# Production value must be "ollama".  "extractive" is for evaluation/tests only.
# Anthropic and openai_compatible are no longer supported execution paths.
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "ollama").strip().lower()
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:3b").strip()
OLLAMA_NUM_CTX = int(os.getenv("OLLAMA_NUM_CTX", "8192"))
OLLAMA_NUM_PREDICT = int(os.getenv("OLLAMA_NUM_PREDICT", "1500"))
OLLAMA_KEEP_ALIVE = os.getenv("OLLAMA_KEEP_ALIVE", "15m")
LLM_TIMEOUT_SECONDS = int(os.getenv("LLM_TIMEOUT_SECONDS", "900"))
LLM_MAX_ATTEMPTS = max(1, int(os.getenv("LLM_MAX_ATTEMPTS", "2")))

# Redaction is ON by default and must stay on when LLM_PROVIDER=ollama.
REDACT_BEFORE_LLM = os.getenv("REDACT_BEFORE_LLM", "true").strip().lower() != "false"

# Maximum evidence items handed to the LLM per investigation.
MAX_EVIDENCE_ITEMS = int(os.getenv("MAX_EVIDENCE_ITEMS", "15"))

# ── LLM role (only "report" is supported in production) ───────────────────────
# "suggestions" and "full" are retained for evaluation record only.
LLM_ROLE = os.getenv("LLM_ROLE", "report").strip().lower()

# ── Semantic retrieval (mandatory in production) ──────────────────────────────
# Set WECARE_SEMANTIC_RETRIEVAL=false only for evaluation or testing.
SEMANTIC_RETRIEVAL = os.getenv("WECARE_SEMANTIC_RETRIEVAL", "true").strip().lower() != "false"
SEMANTIC_MAX_CHUNKS = max(0, int(os.getenv("WECARE_SEMANTIC_MAX_CHUNKS", "5")))
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5").strip()

# ── Ingestion limits ──────────────────────────────────────────────────────────
PARSER_TIMEOUT_SECONDS = int(os.getenv("PARSER_TIMEOUT_SECONDS", "600"))
MAX_TSR_MB = int(os.getenv("MAX_TSR_MB", "200"))
MAX_UNCOMPRESSED_MB = int(os.getenv("MAX_UNCOMPRESSED_MB", "2048"))
MAX_ZIP_ENTRIES = int(os.getenv("MAX_ZIP_ENTRIES", "50000"))
ALLOWED_DOWNLOAD_HOST_SUFFIXES = tuple(
    h.strip().lower()
    for h in os.getenv("ALLOWED_DOWNLOAD_HOST_SUFFIXES", ".amazonaws.com").split(",")
    if h.strip()
)

# ── Service-to-service authentication ─────────────────────────────────────────
# Must be set in any shared or demo environment.
API_KEY = os.getenv("AI_SERVICE_API_KEY", "").strip()

# ── Deprecated / removed provider keys (kept as empty stubs so imports don't break) ─
# These are NOT used in production. Setting them has no effect.
ANTHROPIC_API_KEY = ""
ANTHROPIC_MODEL = ""
OPENAI_COMPAT_BASE_URL = ""
OPENAI_COMPAT_API_KEY = ""
OPENAI_COMPAT_MODEL = ""
