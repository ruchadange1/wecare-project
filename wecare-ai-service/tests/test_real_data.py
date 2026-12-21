"""TEST 1, 12 on Apurva's real v2 output (skipped if the file is absent)."""
import tempfile
import unittest

from app.investigation import InvestigationEngine
from app.load_chunks import load_chunks
from tests.helpers import REAL_DATA


@unittest.skipUnless(REAL_DATA.exists(), "data/normalized_chunks.jsonl not present")
class RealDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store, cls.report = load_chunks(REAL_DATA)
        # Rule-based mode: these tests verify evidence correctness, not BGE quality.
        # Semantic retrieval is disabled so tests never load a real model.
        from unittest import mock
        from app import config
        cls._sem_patcher = mock.patch.object(config, "SEMANTIC_RETRIEVAL", False)
        cls._sem_patcher.start()
        cls.engine = InvestigationEngine(cls.store, summaries_dir=tempfile.mkdtemp())

    @classmethod
    def tearDownClass(cls):
        cls._sem_patcher.stop()

    def test_v2_counts(self):
        self.assertTrue(self.report.ok, self.report.problems[:3])
        self.assertEqual(len(self.store), 46881)
        self.assertEqual(len(self.store.datasets()), 11)

    def test_all_tsrs_investigate_with_fully_valid_citations(self):
        for d in self.store.datasets():
            r = self.engine.investigate(d["service_tag"], save=False)
            for ev in r["evidence"]:
                for ref in ev["references"]:
                    chunk = self.store.get(ref["chunk_id"])
                    self.assertEqual(chunk.source_tsr, d["source_tsr"])
                    self.assertIn(ref["excerpt"], chunk.content)

    def test_known_facts_surface(self):
        """Facts verified by reading the raw records (see eval notes)."""
        expected = {"3CM7MP2": "Power supply redundancy is lost.",
                    "3YHVB33": "CPU 2 temperature is greater than the upper critical threshold.",
                    "4PK5MP2": "The watchdog timer reset the system."}
        for tag, message in expected.items():
            r = self.engine.investigate(tag, save=False)
            self.assertIn(message, [e["message"] for e in r["evidence"]], tag)

    def test_crash_dumps_surface(self):
        """Verified by reading the iDRACStateInfo listings (embedding experiment, Test B)."""
        r = self.engine.investigate("3CLDMP2", save=False)
        self.assertIn("raidpop", [e["component"] for e in r["evidence"]])

    def test_stable_refs_are_unique(self):
        refs = {f"{c.source_tsr}::{c.file}::{c.line_range}" for c in self.store.by_id.values()}
        self.assertEqual(len(refs), len(self.store))

    def test_old_power_events_reported_as_historical(self):
        """3CM7MP2 PSU events stopped in 2023 (verified gold facts 3CM7-1..3)."""
        r = self.engine.investigate("3CM7MP2", save=False)
        power = [f for f in r["findings"] if f["area"] == "power"]
        self.assertTrue(power)
        self.assertTrue(all(f["recency"] == "historical" for f in power))
        self.assertIn("Historical only", r["executive_summary"])

    def test_summary_separates_server_specific_from_background(self):
        r = self.engine.investigate("4PK5MP2", save=False)
        self.assertIn("Specific to this server: CRITICAL The watchdog timer reset the system.",
                      r["executive_summary"])
        wd = next(f for f in r["findings"] if "watchdog" in f["title"])
        self.assertEqual((wd["recency"], wd["scope"]), ("current", "this_server"))
        for f in r["findings"]:
            if f["scope"] == "fleet_wide":
                self.assertIn("nearly all servers", f["description"])

    def test_sel_reference_uses_record_time(self):
        r = self.engine.investigate("4PK5MP2", save=False)
        ref = next(e for e in r["evidence"] if "watchdog" in e["message"])["references"][0]
        self.assertEqual(ref["timestamp"], "2026-06-28T18:21:42")

    def test_overall_severity_ignores_historical_events(self):
        """3CM7MP2's critical PSU/chassis events are from 2020-2023 (gold facts 3CM7-1..4)."""
        r = self.engine.investigate("3CM7MP2", save=False)
        self.assertEqual(r["overall_severity"], "warning")
        self.assertEqual(r["historical_max_severity"], "critical")
        self.assertEqual(self.engine.investigate("4PK5MP2", save=False)["overall_severity"], "critical")
