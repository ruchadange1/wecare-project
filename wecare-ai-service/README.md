# WeCare AI Service — Automatic TSR Investigation

Automatically investigates Dell PowerEdge TSR diagnostic bundles and produces
structured, evidence-cited investigation reports. No chatbot. No user question.
An upload triggers the investigation.

| Document | Contents |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | End-to-end flow, components, design decisions |
| [docs/METHODOLOGY.md](docs/METHODOLOGY.md) | Evidence selection, hybrid retrieval, citation validation |
| [docs/API.md](docs/API.md) | Endpoints, authentication, job states, error codes |
| [docs/LOCAL_LLM.md](docs/LOCAL_LLM.md) | Ollama setup, model selection, evaluation |
| [docs/EVALUATION.md](docs/EVALUATION.md) | Gold set, metrics, how to run evaluation |
| [SECURITY.md](SECURITY.md) | Controls implemented and remaining provisioning work |

---

## Tech stack

| Component | Technology |
|---|---|
| AI service | Python 3.10, FastAPI, Uvicorn |
| LLM (production only) | Ollama — `qwen2.5:3b` |
| Embeddings | BAAI/bge-small-en-v1.5 via SentenceTransformers |
| Retrieval | Hybrid: rule-based evidence + cosine semantic search (NumPy) |
| Node backend | Node.js 22, Express, SQLite |
| Storage | Local filesystem (dev) / AWS S3 (prod) |

---

## Setup (Windows, PowerShell, inside `wecare-ai-service`)

```powershell
# 1. Create and activate the virtual environment
python -m venv venv
.\venv\Scripts\Activate.ps1

# 2. Install dependencies
# sentence-transformers pulls in PyTorch (~1–2 GB); allow extra time.
python -m pip install -r requirements.txt

# 3. Download the BGE embedding model (once; cached locally after this)
python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('BAAI/bge-small-en-v1.5')"

# 4. Configure
copy .env.example .env
# Edit .env: set AI_SERVICE_API_KEY (required for any shared environment)
# Default LLM_PROVIDER=ollama — make sure Ollama is running.

# 5. Install and start Ollama  (https://ollama.com)
ollama pull qwen2.5:3b
```

---

## Run

```powershell
# From inside wecare-ai-service, with the venv activated:

# Run tests (fast, no model download)
python -m pytest tests/test_loader.py tests/test_redaction.py tests/test_citations.py ^
    tests/test_evidence_selection.py tests/test_semantic.py tests/test_ingest.py ^
    tests/test_new_behaviors.py -q

# Start the AI service
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000

# Check readiness (BGE + Ollama + model)
# GET http://localhost:8000/ready
```

**Without activating the venv:**

```powershell
.\venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

API docs (Swagger UI): **http://localhost:8000/docs**  
Readiness check: **http://localhost:8000/ready**

---

## Full local stack (all three services)

From `wecare-project-main/wecare-upload-system`:

```powershell
.\run-local.ps1
```

This starts:
- AI service on `http://127.0.0.1:8000`
- Node backend on `http://localhost:4000`
- Dashboard at `http://localhost:4000/dashboard.html`

---

## Configuration (`.env` key settings)

```env
# LLM — Ollama only (no Anthropic / OpenAI in production)
LLM_PROVIDER=ollama
OLLAMA_URL=http://127.0.0.1:11434
OLLAMA_MODEL=qwen2.5:3b
LLM_ROLE=report
REDACT_BEFORE_LLM=true

# Semantic retrieval — mandatory in production
WECARE_SEMANTIC_RETRIEVAL=true
WECARE_SEMANTIC_MAX_CHUNKS=5
EMBEDDING_MODEL=BAAI/bge-small-en-v1.5

# Auth — required for any shared environment
AI_SERVICE_API_KEY=<your-long-random-key>
```

Set `WECARE_SEMANTIC_RETRIEVAL=false` only for evaluation/tests.

---

## Evaluation

```powershell
# Rules-only baseline
python -m eval.run_eval --provider extractive

# Hybrid (rules + semantic) — requires Ollama running
python -m eval.run_eval
```

Results are written to `eval/results/`.  
**Note:** The gold set (`eval/gold_set.json`) currently has 5 cases with 0 labeled facts.
Populate `cases[n].facts` with verified findings before running a meaningful evaluation.
See [docs/EVALUATION.md](docs/EVALUATION.md) for the fact schema.

---

## Layout

```
app/          config, loader, evidence, selection, semantic, summarizer,
              citations, redaction, investigation, ingest, main (API)
vendor/       Apurva's parser (unchanged — run as subprocess)
eval/         gold set, evaluation runner, embedding experiment
tests/        unit tests (synthetic data, no model download required)
docs/         architecture, methodology, API, security, evaluation docs
data/         chunks, ingested TSRs, summaries, jobs (git-ignored: customer data)
```

---

## Mandatory requirements status

| Requirement | Status |
|---|---|
| Ollama only (no Anthropic/OpenAI) | ✅ Implemented; chat route disabled |
| BGE semantic search mandatory | ✅ Required; failure recorded explicitly |
| Hybrid retrieval (rules + semantic) | ✅ Implemented |
| Citation validation | ✅ 5 checks; fabricated/cross-TSR citations removed |
| PII redaction before LLM | ✅ IP, email, user, token, password, key |
| Device identity validated before persist | ✅ Mismatch fails job, not just warns |
| Fresh install (no base dataset) | ✅ Empty store starts cleanly |
| Atomic cache writes | ✅ Temp-file-then-rename |
| Content-hash cache invalidation | ✅ sha256(content) per chunk |
| Node.js external LLM calls removed | ✅ Chat route disabled |
| API key auth on AI service | ✅ Required; `/health` and `/ready` exempt |
| Real malware scan integration | ⚠ Infrastructure work — see SECURITY.md |
| Customer-level authorization | ⚠ Infrastructure work — requires identity system |
| Gold-set evaluation with labeled facts | ⚠ Gold set needs human fact labels |
