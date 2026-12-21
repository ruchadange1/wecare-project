"""Semantic index mechanics, tested with a tiny stand-in embedder (no model download).
The real model's QUALITY is measured by eval/embedding_experiment.py, not here."""
import re
import tempfile
import unittest

import numpy as np

from app.load_chunks import load_chunks
from app.semantic import SemanticIndex, is_embeddable
from tests.helpers import STATE, faulty_server, text_chunk, write_jsonl


class WordHashEmbedder:
    """Bag-of-words vectors: similar wording -> similar vectors. Deterministic."""
    name = "test/word-hash"

    def __init__(self):
        self.calls = 0

    def encode(self, texts, is_query=False):
        self.calls += 1
        out = np.zeros((len(texts), 64), dtype=np.float32)
        for row, text in enumerate(texts):
            for word in re.findall(r"[a-z]+", text.lower()):
                out[row, sum(map(ord, word)) % 64] += 1
            norm = np.linalg.norm(out[row])
            if norm:
                out[row] /= norm
        return out


def store_with_two_servers():
    records = faulty_server("AAA1111") + faulty_server("CCC3333") + [
        text_chunk(300, "AAA1111", STATE, "fan speed normal\nthermal sensor reading high temperature"),
    ]
    return load_chunks(write_jsonl(records))[0]


class SemanticIndexTests(unittest.TestCase):
    def setUp(self):
        self.store = store_with_two_servers()
        self.dir = tempfile.mkdtemp()

    def test_only_text_chunks_are_embedded(self):
        index = SemanticIndex(self.store, WordHashEmbedder(), self.dir).build_or_load()
        for cid in index.chunk_ids:
            self.assertTrue(is_embeddable(self.store.get(cid)))
        self.assertFalse(any(self.store.get(c).is_lifecycle_event for c in index.chunk_ids))

    def test_cache_is_reused_not_recomputed(self):
        SemanticIndex(self.store, WordHashEmbedder(), self.dir).build_or_load()
        embedder = WordHashEmbedder()
        second = SemanticIndex(self.store, embedder, self.dir).build_or_load()
        self.assertTrue(second.loaded_from_cache)
        self.assertEqual(embedder.calls, 0)

    def test_search_never_crosses_servers(self):
        index = SemanticIndex(self.store, WordHashEmbedder(), self.dir).build_or_load()
        hits = index.search("AAA1111", "TSR20260731160128_AAA1111.pl.zip", "temperature thermal", k=10)
        self.assertTrue(hits)
        for h in hits:
            self.assertEqual(self.store.get(h["chunk_id"]).service_tag, "AAA1111")

    def test_most_similar_chunk_ranks_first(self):
        index = SemanticIndex(self.store, WordHashEmbedder(), self.dir).build_or_load()
        hits = index.search("AAA1111", "TSR20260731160128_AAA1111.pl.zip", "thermal high temperature", k=3)
        self.assertEqual(hits[0]["chunk_id"], "AAA1111_t0300")

    def test_unknown_server_returns_nothing(self):
        index = SemanticIndex(self.store, WordHashEmbedder(), self.dir).build_or_load()
        self.assertEqual(index.search("NOPE999", "x", "power"), [])

    def test_per_tsr_index_does_not_include_other_tickets(self):
        tsr = "TSR20260731160128_AAA1111.pl.zip"
        index = SemanticIndex(self.store, WordHashEmbedder(), self.dir).build_or_load_for("AAA1111", tsr)
        for cid in index.chunk_ids:
            chunk = self.store.get(cid)
            self.assertEqual(chunk.service_tag, "AAA1111")
            self.assertEqual(chunk.source_tsr, tsr)

    def test_retrieve_for_tsr_never_crosses_tickets(self):
        tsr = "TSR20260731160128_AAA1111.pl.zip"
        index = SemanticIndex(self.store, WordHashEmbedder(), self.dir)
        hits = index.retrieve_for_tsr("AAA1111", tsr)
        self.assertTrue(hits)
        for h in hits:
            chunk = self.store.get(h["chunk_id"])
            self.assertEqual(chunk.service_tag, "AAA1111")
            self.assertEqual(chunk.source_tsr, tsr)
            self.assertTrue(is_embeddable(chunk))

    def test_per_tsr_cache_is_reused(self):
        tsr = "TSR20260731160128_AAA1111.pl.zip"
        SemanticIndex(self.store, WordHashEmbedder(), self.dir).build_or_load_for("AAA1111", tsr)
        embedder = WordHashEmbedder()
        second = SemanticIndex(self.store, embedder, self.dir).build_or_load_for("AAA1111", tsr)
        self.assertTrue(second.loaded_from_cache)
        self.assertEqual(embedder.calls, 0)
