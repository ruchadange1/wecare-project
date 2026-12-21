"""Semantic retrieval over unstructured text chunks (embeddings).

Runtime: InvestigationEngine uses this as a ticket-scoped supplement to
rule-based select_evidence(). If the local embedding model cannot be loaded,
the engine keeps the rule selection and labels the fallback.

What it does
  1. Embeds text/log chunks for one TSR (not the whole fleet) and caches the
     vectors in data/indexes/, so they are not recomputed per investigation.
  2. Compares fixed investigation topics against that TSR's chunks only,
     using cosine similarity.

Why no FAISS: one server has ~250 text chunks; exact NumPy search over that is
sub-millisecond. FAISS is for millions of vectors. Swap it in if scale demands.

Why XML is excluded: non-lifecycle XML files are one huge chunk each (up to
700k characters). The model reads only the first 512 tokens, so an embedding
would describe a tiny prefix of the file and be misleading.
"""
import hashlib
import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from app import config
from app.load_chunks import Chunk, ChunkStore

logger = logging.getLogger(__name__)

EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5")
INDEX_DIR = config.SERVICE_ROOT / "data" / "indexes"
# bge models are trained to receive this prefix on search queries (not on documents).
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "

# Fixed investigation topics: these are the "questions" the system asks itself.
INVESTIGATION_TOPICS: Dict[str, str] = {
    "power": "power supply failure, PSU lost input power, power redundancy lost, voltage fault",
    "thermal": "temperature above critical threshold, overheating, fan failure, thermal warning",
    "memory": "memory error, DIMM failure, correctable or uncorrectable ECC error",
    "storage": "disk drive failure, RAID controller error, virtual disk degraded, controller battery fault",
    "network": "network link down, NIC port failure, connection lost",
    "reset_crash": "system reset, watchdog timer, unexpected reboot, CPU machine check error, kernel panic",
    "firmware": "firmware update failed, BIOS error, component firmware mismatch",
}


def is_embeddable(chunk: Chunk) -> bool:
    return not chunk.is_lifecycle_event and chunk.file.endswith((".txt", ".log"))


_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")
_embedder_lock = threading.Lock()
_runtime_embedder = None
_runtime_error: Optional[str] = None


class SentenceTransformerEmbedder:
    """Loads the model lazily so importing this module never downloads anything."""

    def __init__(self, model_name: str = EMBEDDING_MODEL):
        from sentence_transformers import SentenceTransformer  # heavy import, on demand

        self.name = model_name
        # local_files_only: use the already-cached weights; never hit Hugging Face.
        self.model = SentenceTransformer(model_name, local_files_only=True)
        self.model.max_seq_length = 512

    def encode(self, texts: Sequence[str], is_query: bool = False) -> np.ndarray:
        if is_query:
            texts = [QUERY_PREFIX + t for t in texts]
        vectors = self.model.encode(list(texts), batch_size=16, normalize_embeddings=True,
                                    show_progress_bar=not is_query)
        return np.asarray(vectors, dtype=np.float32)


def reset_runtime_embedder() -> None:
    """Test helper: drop the process-wide embedder so the next call reloads."""
    global _runtime_embedder, _runtime_error
    with _embedder_lock:
        _runtime_embedder = None
        _runtime_error = None


def get_runtime_embedder() -> Tuple[Optional[SentenceTransformerEmbedder], Optional[str]]:
    """Load the local embedding model once. Never downloads; never calls an API."""
    global _runtime_embedder, _runtime_error
    if not config.SEMANTIC_RETRIEVAL:
        return None, "disabled"
    with _embedder_lock:
        if _runtime_embedder is not None:
            return _runtime_embedder, None
        if _runtime_error is not None:
            return None, _runtime_error
        try:
            _runtime_embedder = SentenceTransformerEmbedder()
            return _runtime_embedder, None
        except Exception as exc:
            _runtime_error = f"{type(exc).__name__}: {exc}"
            logger.warning("Embedding model unavailable (%s); using rule-based selection only.",
                           _runtime_error)
            return None, _runtime_error


class SemanticIndex:
    def __init__(self, store: ChunkStore, embedder, index_dir: Path = INDEX_DIR):
        self.store = store
        self.embedder = embedder
        self.index_dir = Path(index_dir)
        self.chunk_ids: List[str] = []
        self.vectors: Optional[np.ndarray] = None
        self.build_seconds = 0.0
        self.loaded_from_cache = False

    def _fingerprint(self, chunks: List[Chunk]) -> str:
        """Changes whenever the chunks or the model change -> cache is rebuilt."""
        h = hashlib.sha256(self.embedder.name.encode())
        for c in chunks:
            h.update(f"{c.chunk_id}:{len(c.content)}".encode())
        return h.hexdigest()[:16]

    def _paths(self):
        safe = self.embedder.name.replace("/", "_")
        return self.index_dir / f"{safe}.npy", self.index_dir / f"{safe}.json"

    def _paths_for(self, service_tag: str, source_tsr: str):
        model = _SAFE_NAME.sub("_", self.embedder.name.replace("/", "_"))
        tag = _SAFE_NAME.sub("_", service_tag)
        tsr = _SAFE_NAME.sub("_", source_tsr)
        stem = f"{model}__{tag}__{tsr}"
        return self.index_dir / f"{stem}.npy", self.index_dir / f"{stem}.json"

    def _load_or_encode(self, chunks: List[Chunk], vec_path: Path, meta_path: Path) -> "SemanticIndex":
        fingerprint = self._fingerprint(chunks)
        if vec_path.exists() and meta_path.exists():
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if meta.get("fingerprint") == fingerprint:
                self.chunk_ids = meta["chunk_ids"]
                self.vectors = np.load(vec_path)
                self.loaded_from_cache = True
                logger.info("Loaded %d cached embeddings from %s", len(self.chunk_ids), vec_path)
                return self

        started = time.perf_counter()
        logger.info("Embedding %d text chunks with %s (one-time)...", len(chunks), self.embedder.name)
        if chunks:
            self.vectors = self.embedder.encode([c.content for c in chunks])
        else:
            self.vectors = np.zeros((0, 1), dtype=np.float32)
        self.chunk_ids = [c.chunk_id for c in chunks]
        self.build_seconds = round(time.perf_counter() - started, 1)
        self.loaded_from_cache = False

        self.index_dir.mkdir(parents=True, exist_ok=True)
        np.save(vec_path, self.vectors)
        meta_path.write_text(json.dumps({"model": self.embedder.name, "fingerprint": fingerprint,
                                         "chunk_ids": self.chunk_ids}), encoding="utf-8")
        return self

    def build_or_load(self) -> "SemanticIndex":
        chunks = sorted((c for c in self.store.by_id.values() if is_embeddable(c)),
                        key=lambda c: c.chunk_id)
        return self._load_or_encode(chunks, *self._paths())

    def build_or_load_for(self, service_tag: str, source_tsr: str) -> "SemanticIndex":
        """Embed only this ticket's TSR. Avoids re-encoding the whole fleet."""
        chunks = sorted(
            (c for c in self.store.chunks_for(service_tag, source_tsr) if is_embeddable(c)),
            key=lambda c: c.chunk_id)
        return self._load_or_encode(chunks, *self._paths_for(service_tag, source_tsr))

    def search(self, service_tag: str, source_tsr: str, query: str, k: int = 5) -> List[dict]:
        """Top-k chunks for one server by cosine similarity. Never crosses servers."""
        if self.vectors is None or len(self.chunk_ids) == 0:
            return []
        rows = [i for i, cid in enumerate(self.chunk_ids)
                if (c := self.store.get(cid)) and c.service_tag == service_tag and c.source_tsr == source_tsr]
        if not rows:
            return []
        q = self.embedder.encode([query], is_query=True)[0]
        scores = self.vectors[rows] @ q  # vectors are normalized, so dot product = cosine
        order = np.argsort(-scores)[:k]
        return [{"chunk_id": self.chunk_ids[rows[i]], "score": round(float(scores[i]), 3)} for i in order]

    def retrieve_for_tsr(self, service_tag: str, source_tsr: str,
                         k_per_topic: int = 2, max_chunks: Optional[int] = None) -> List[dict]:
        """Topic search over one TSR. Returns unique chunk hits, highest score first."""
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
