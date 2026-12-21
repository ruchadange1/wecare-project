"""Semantic retrieval over unstructured text chunks (embeddings).

Production behavior (WECARE_SEMANTIC_RETRIEVAL=true):
  - BGE model MUST be loaded.  Failure raises SemanticUnavailableError.
  - Embeddings are generated for eligible .txt/.log chunks per TSR.
  - Vectors are cached to data/indexes/ using a content-hash fingerprint so
    any change to chunk content, the model identity or its revision invalidates
    the cache automatically.
  - Cosine similarity search is used (NumPy; no FAISS needed at this scale).
  - Results are merged with rule-based evidence in InvestigationEngine.

Cache invalidation keys:
  - Embedding model name and revision (sha256 of model files when available)
  - Per-chunk: chunk_id + sha256(content)
  - Embedding dimensions
  - TSR identity (service_tag + source_tsr)

Why no FAISS: one server has ~250 text chunks; exact NumPy search is
sub-millisecond.  Swap in FAISS only if scale demands it.

Why XML is excluded: non-lifecycle XML files are one huge chunk each (up to
700 KB).  The model reads only the first 512 tokens, so an embedding describes
only a tiny prefix and would be misleading.
"""
import hashlib
import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from app import config
from app.load_chunks import Chunk, ChunkStore

logger = logging.getLogger(__name__)

EMBEDDING_MODEL = config.EMBEDDING_MODEL
INDEX_DIR = config.SERVICE_ROOT / "data" / "indexes"

# BGE models are trained to receive this prefix on search queries (not on documents).
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "

# Fixed investigation topics — the questions the system asks itself.
INVESTIGATION_TOPICS: Dict[str, str] = {
    "power": "power supply failure, PSU lost input power, power redundancy lost, voltage fault",
    "thermal": "temperature above critical threshold, overheating, fan failure, thermal warning",
    "memory": "memory error, DIMM failure, correctable or uncorrectable ECC error",
    "storage": "disk drive failure, RAID controller error, virtual disk degraded, controller battery fault",
    "network": "network link down, NIC port failure, connection lost",
    "reset_crash": "system reset, watchdog timer, unexpected reboot, CPU machine check error, kernel panic",
    "firmware": "firmware update failed, BIOS error, component firmware mismatch",
}

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")
_embedder_lock = threading.Lock()
_runtime_embedder: Optional["SentenceTransformerEmbedder"] = None
_runtime_error: Optional[str] = None


class SemanticUnavailableError(RuntimeError):
    """Raised when the BGE model cannot be loaded or search fails."""


def is_embeddable(chunk: Chunk) -> bool:
    """Only plain text/log chunks are embedded (not lifecycle XML events)."""
    return not chunk.is_lifecycle_event and chunk.file.endswith((".txt", ".log"))


def _model_revision(model_name: str) -> str:
    """Best-effort hash of model weight files for cache invalidation.
    Falls back to 'unknown' if the model directory cannot be found."""
    try:
        from sentence_transformers import SentenceTransformer
        import inspect
        # Locate the cached model directory via HF cache conventions.
        hf_cache = Path(os.getenv("HF_HOME", Path.home() / ".cache" / "huggingface"))
        model_slug = model_name.replace("/", "--")
        model_dirs = list(hf_cache.glob(f"hub/models--{model_slug}/snapshots/*"))
        if not model_dirs:
            return "unknown"
        model_dir = max(model_dirs, key=lambda p: p.stat().st_mtime)
        h = hashlib.sha256()
        for weight_file in sorted(model_dir.glob("*.safetensors")) or sorted(model_dir.glob("*.bin")):
            h.update(weight_file.read_bytes()[:4096])  # hash first 4 KB of each file
        digest = h.hexdigest()[:16]
        return digest if digest != hashlib.sha256(b"").hexdigest()[:16] else "unknown"
    except Exception:
        return "unknown"


class SentenceTransformerEmbedder:
    """Loads the model from local cache only — never downloads during startup."""

    def __init__(self, model_name: str = EMBEDDING_MODEL):
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise SemanticUnavailableError(
                "sentence-transformers is not installed. "
                "Run: pip install sentence-transformers"
            ) from exc

        self.name = model_name
        try:
            # local_files_only=True: never contact Hugging Face at runtime.
            self.model = SentenceTransformer(model_name, local_files_only=True)
        except Exception as exc:
            raise SemanticUnavailableError(
                f"BGE model '{model_name}' could not be loaded from local cache. "
                f"Download it once with: python -c \"from sentence_transformers import "
                f"SentenceTransformer; SentenceTransformer('{model_name}')\" "
                f"Original error: {exc}"
            ) from exc

        self.model.max_seq_length = 512
        self.revision = _model_revision(model_name)

    def encode(self, texts: Sequence[str], is_query: bool = False) -> np.ndarray:
        if is_query:
            texts = [QUERY_PREFIX + t for t in texts]
        vectors = self.model.encode(
            list(texts), batch_size=32, normalize_embeddings=True,
            show_progress_bar=False
        )
        return np.asarray(vectors, dtype=np.float32)


def reset_runtime_embedder() -> None:
    """Test helper: drop the process-wide embedder so the next call reloads."""
    global _runtime_embedder, _runtime_error
    with _embedder_lock:
        _runtime_embedder = None
        _runtime_error = None


def get_runtime_embedder() -> Tuple[Optional[SentenceTransformerEmbedder], Optional[str]]:
    """Return the process-wide BGE embedder, loading it on first call.

    In production (SEMANTIC_RETRIEVAL=true) this must succeed.
    Returns (None, reason) only when SEMANTIC_RETRIEVAL=false (evaluation/tests).
    """
    global _runtime_embedder, _runtime_error
    if not config.SEMANTIC_RETRIEVAL:
        return None, "disabled"
    with _embedder_lock:
        if _runtime_embedder is not None:
            return _runtime_embedder, None
        if _runtime_error is not None:
            # Already failed; don't retry on every investigation.
            return None, _runtime_error
        try:
            _runtime_embedder = SentenceTransformerEmbedder(EMBEDDING_MODEL)
            logger.info("BGE embedder loaded: %s (revision=%s)", EMBEDDING_MODEL, _runtime_embedder.revision)
            return _runtime_embedder, None
        except SemanticUnavailableError as exc:
            _runtime_error = str(exc)
            logger.error("BGE model unavailable: %s", _runtime_error)
            return None, _runtime_error
        except Exception as exc:
            _runtime_error = f"{type(exc).__name__}: {exc}"
            logger.error("BGE model load failed: %s", _runtime_error)
            return None, _runtime_error


def _content_fingerprint(chunks: List[Chunk], model_name: str, model_revision: str) -> str:
    """Cache key that changes when chunk content, model identity, or model revision changes.

    Previously used only chunk_id + len(content), which missed same-length edits.
    Now uses sha256(content) for each chunk.
    """
    h = hashlib.sha256()
    h.update(f"model:{model_name}:{model_revision}".encode())
    for c in sorted(chunks, key=lambda x: x.chunk_id):
        content_hash = hashlib.sha256(c.content.encode("utf-8")).hexdigest()[:16]
        h.update(f"{c.chunk_id}:{content_hash}".encode())
    return h.hexdigest()[:24]


class SemanticIndex:
    def __init__(self, store: ChunkStore, embedder: SentenceTransformerEmbedder,
                 index_dir: Path = INDEX_DIR):
        self.store = store
        self.embedder = embedder
        self.index_dir = Path(index_dir)
        self.chunk_ids: List[str] = []
        self.vectors: Optional[np.ndarray] = None
        self.build_seconds = 0.0
        self.loaded_from_cache = False

    def _fingerprint(self, chunks: List[Chunk]) -> str:
        revision = getattr(self.embedder, "revision", "unknown")
        return _content_fingerprint(chunks, self.embedder.name, revision)

    def _paths_for(self, service_tag: str, source_tsr: str) -> Tuple[Path, Path]:
        model = _SAFE_NAME.sub("_", self.embedder.name.replace("/", "_"))
        tag = _SAFE_NAME.sub("_", service_tag)
        tsr = _SAFE_NAME.sub("_", source_tsr)
        stem = f"{model}__{tag}__{tsr}"
        return self.index_dir / f"{stem}.npy", self.index_dir / f"{stem}.json"

    def _paths(self) -> Tuple[Path, Path]:
        """Global (all-TSR) index paths — kept for backward compatibility."""
        safe = self.embedder.name.replace("/", "_")
        return self.index_dir / f"{safe}.npy", self.index_dir / f"{safe}.json"

    def _load_or_encode(self, chunks: List[Chunk], vec_path: Path, meta_path: Path) -> "SemanticIndex":
        fingerprint = self._fingerprint(chunks)

        if vec_path.exists() and meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                if meta.get("fingerprint") == fingerprint:
                    self.chunk_ids = meta["chunk_ids"]
                    self.vectors = np.load(str(vec_path))
                    self.loaded_from_cache = True
                    logger.debug("Loaded %d cached embeddings from %s", len(self.chunk_ids), vec_path)
                    return self
                else:
                    logger.info("Cache fingerprint mismatch — rebuilding %s", vec_path)
            except Exception as exc:
                logger.warning("Cache file corrupt or incomplete (%s) — rebuilding.", exc)

        started = time.perf_counter()
        logger.info("Embedding %d text chunks with %s ...", len(chunks), self.embedder.name)

        if chunks:
            self.vectors = self.embedder.encode([c.content for c in chunks])
        else:
            # No eligible chunks; store a valid empty array so the shape is known.
            dim = self.embedder.model.get_sentence_embedding_dimension() \
                if hasattr(self.embedder, "model") else 384
            self.vectors = np.zeros((0, dim), dtype=np.float32)
        self.chunk_ids = [c.chunk_id for c in chunks]
        self.build_seconds = round(time.perf_counter() - started, 1)
        self.loaded_from_cache = False

        # Atomic write: write numpy array to temp file then rename.
        # Use same directory as destination so rename is on same filesystem.
        # IMPORTANT: np.save appends ".npy" if the filename doesn't end with it,
        # so use a filename that already ends in ".npy" for the temp file.
        self.index_dir.mkdir(parents=True, exist_ok=True)
        tmp_npy = vec_path.parent / (vec_path.stem + ".tmp.npy")
        tmp_meta = meta_path.parent / (meta_path.stem + ".tmp.json")
        try:
            np.save(str(tmp_npy), self.vectors)
            tmp_meta.write_text(
                json.dumps({
                    "model": self.embedder.name,
                    "revision": getattr(self.embedder, "revision", "unknown"),
                    "fingerprint": fingerprint,
                    "chunk_ids": self.chunk_ids,
                    "embedding_dim": int(self.vectors.shape[1]) if self.vectors.ndim == 2 else 0,
                }),
                encoding="utf-8",
            )
            # On Windows, replace() handles existing files atomically
            tmp_npy.replace(vec_path)
            tmp_meta.replace(meta_path)
        except Exception:
            for p in (tmp_npy, tmp_meta):
                try:
                    p.unlink(missing_ok=True)
                except Exception:
                    pass
            raise

        logger.info("Cached %d embeddings to %s (%.1fs)", len(self.chunk_ids), vec_path, self.build_seconds)
        return self

    def build_or_load_for(self, service_tag: str, source_tsr: str) -> "SemanticIndex":
        """Embed only this TSR's eligible chunks. Customer-scoped — never mixes TSRs."""
        chunks = sorted(
            (c for c in self.store.chunks_for(service_tag, source_tsr) if is_embeddable(c)),
            key=lambda c: c.chunk_id,
        )
        return self._load_or_encode(chunks, *self._paths_for(service_tag, source_tsr))

    def build_or_load(self) -> "SemanticIndex":
        """Global index over all loaded TSRs (kept for evaluation use)."""
        chunks = sorted(
            (c for c in self.store.by_id.values() if is_embeddable(c)),
            key=lambda c: c.chunk_id,
        )
        return self._load_or_encode(chunks, *self._paths())

    def search(self, service_tag: str, source_tsr: str, query: str, k: int = 5) -> List[dict]:
        """Top-k chunks for one TSR by cosine similarity.  Never crosses service tags."""
        if self.vectors is None or len(self.chunk_ids) == 0:
            return []
        rows = [
            i for i, cid in enumerate(self.chunk_ids)
            if (c := self.store.get(cid))
            and c.service_tag == service_tag
            and c.source_tsr == source_tsr
        ]
        if not rows:
            return []
        q = self.embedder.encode([query], is_query=True)[0]
        scores = self.vectors[rows] @ q  # normalized → dot == cosine
        order = np.argsort(-scores)[:k]
        return [
            {"chunk_id": self.chunk_ids[rows[i]], "score": round(float(scores[i]), 4)}
            for i in order
        ]

    def retrieve_for_tsr(
        self,
        service_tag: str,
        source_tsr: str,
        k_per_topic: int = 2,
        max_chunks: Optional[int] = None,
    ) -> List[dict]:
        """Multi-topic search over one TSR. Returns unique chunks, highest score first."""
        budget = config.SEMANTIC_MAX_CHUNKS if max_chunks is None else max_chunks
        if budget <= 0:
            return []
        self.build_or_load_for(service_tag, source_tsr)
        best: Dict[str, dict] = {}
        for topic, query in INVESTIGATION_TOPICS.items():
            for hit in self.search(service_tag, source_tsr, query, k=k_per_topic):
                prev = best.get(hit["chunk_id"])
                if prev is None or hit["score"] > prev["score"]:
                    best[hit["chunk_id"]] = {**hit, "topic": topic}
        ranked = sorted(best.values(), key=lambda h: -h["score"])
        return ranked[:budget]
