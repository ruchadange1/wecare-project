"""TEST 1, 2, 15 - loading, schema validation, missing metadata."""
import json
import unittest

from app.load_chunks import load_chunks
from tests.helpers import event, faulty_server, write_jsonl


class LoaderTests(unittest.TestCase):
    def test_loads_valid_records(self):
        store, report = load_chunks(write_jsonl(faulty_server()))
        self.assertTrue(report.ok)
        self.assertEqual(len(store), 8)
        self.assertEqual(len(store.datasets()), 1)

    def test_rejects_missing_required_field(self):
        bad = event(1, "AAA1111", "NIC100", "x")
        del bad["chunk_id"]
        store, report = load_chunks(write_jsonl([bad]))
        self.assertEqual(len(store), 0)
        self.assertIn("missing required", report.problems[0])

    def test_rejects_bad_line_range_invalid_json_and_duplicates(self):
        a = event(1, "AAA1111", "NIC100", "x")
        b = dict(a)  # duplicate chunk_id
        c = event(2, "AAA1111", "NIC100", "y")
        c["line_range"] = "abc"
        store, report = load_chunks(write_jsonl([a, b, c], lines_extra=["{not json"]))
        self.assertEqual(len(store), 1)
        joined = " ".join(report.problems)
        for text in ("duplicate chunk_id", "bad line_range", "invalid JSON"):
            self.assertIn(text, joined)

    def test_event_missing_optional_fields_is_warning_not_rejection(self):
        e = event(1, "AAA1111", "NIC100", "x")
        e["severity"] = None
        store, report = load_chunks(write_jsonl([e]))
        self.assertEqual(len(store), 1)
        self.assertTrue(report.warnings)
        self.assertIsNone(store.get(e["chunk_id"]).severity)

    def test_missing_file_returns_empty_store(self):
        """A missing base chunks file is a fresh install, not an error."""
        store, report = load_chunks("does/not/exist.jsonl")
        self.assertEqual(len(store), 0)
        self.assertEqual(store.datasets(), [])
