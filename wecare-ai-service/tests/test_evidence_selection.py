"""TEST 3, 4 - evidence representation and structured selection."""
import unittest

from app.evidence import FleetBaseline, build_evidence
from app.load_chunks import load_chunks
from app.selection import select_evidence
from tests.helpers import faulty_server, quiet_server, write_jsonl


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.store, _ = load_chunks(write_jsonl(faulty_server() + quiet_server()))
        self.chunks = self.store.chunks_for("AAA1111", "TSR20260731160128_AAA1111.pl.zip")
        self.items = {i.signature: i for i in build_evidence(self.chunks)}

    def test_log007_repeats_fold_into_previous_event(self):
        nic = self.items["lc:NIC100:NIC.Integrated.1-3"]
        self.assertEqual(nic.occurrences, 1 + 5)
        self.assertNotIn("lc:LOG007:iDRAC.Embedded.1", self.items)

    def test_sel_records_are_parsed_individually(self):
        wd = self.items["sel:The watchdog timer reset the system."]
        self.assertEqual(wd.severity, "critical")
        self.assertEqual(wd.first_seen, "2026-06-28T18:21:42")

    def test_every_excerpt_is_an_exact_substring_of_its_chunk(self):
        for item in self.items.values():
            for chunk_id, excerpt in item.citations.items():
                self.assertIn(excerpt, self.store.get(chunk_id).content, item.signature)

    def test_log_line_keeps_context(self):
        i2c = [i for i in self.items.values() if i.kind == "log_line"][0]
        excerpt = next(iter(i2c.citations.values()))
        self.assertIn("other line", excerpt)
        self.assertIn("next line", excerpt)


class InlineSeverityTests(unittest.TestCase):
    def test_log_line_uses_stated_severity(self):
        from tests.helpers import text_chunk
        block = ("Date/Time:   06/01/2026 00:16:40\nSource:      system\nSeverity:    Critical\n"
                 "Description: CPU 2 temperature is greater than the upper critical threshold.")
        store, _ = load_chunks(write_jsonl([text_chunk(1, "AAA1111", "tsr/dbglog/iDRACDebug.txt", block)]))
        items = build_evidence(store.chunks_for("AAA1111", "TSR20260731160128_AAA1111.pl.zip"))
        self.assertEqual(items[0].severity, "critical")


class CrashDumpTests(unittest.TestCase):
    def items(self, *contents):
        from tests.helpers import text_chunk
        recs = [text_chunk(n * 100, "AAA1111", f"tsr/x/file{n}.txt", c) for n, c in enumerate(contents, 1)]
        store, _ = load_chunks(write_jsonl(recs))
        return {i.signature: i for i in build_evidence(
            store.chunks_for("AAA1111", "TSR20260731160128_AAA1111.pl.zip"))}

    def test_core_dumps_grouped_by_process_and_deduplicated(self):
        listing = ("3336 -rwxrwxr-x 1 root backup 3414235 Dec 19  2024 core.6.10.03.30.20.raidpop.199.gz\n"
                   "3336 -rwxrwxr-x 1 root backup 3414235 Dec 19  2024 core.6.10.03.30.20.raidpop.199.gz\n"
                   "1948 -rwxrwxr-x 1 root backup 1990748 Jan 02  2025 core.6.10.03.30.20.raidpop.207.gz")
        item = self.items(listing)["crash:raidpop"]
        self.assertEqual(item.occurrences, 2)          # repeated listing counted once
        self.assertEqual(item.first_seen, "2024-12-19")
        self.assertEqual(item.last_seen, "2025-01-02")

    def test_explicit_year_beats_inferred_year_regardless_of_order(self):
        no_year = "3561\t Feb 21 19:42\tcore.7.00.metric-engine.6553.gz"
        with_year = "3564 -rwxrwxr-x 1 root backup 3647232 Feb 21  2025 core.7.00.metric-engine.6553.gz"
        for order in ((no_year, with_year), (with_year, no_year)):
            self.assertEqual(self.items(*order)["crash:metric-engine"].first_seen, "2025-02-21")

    def test_excerpt_is_exact_source_line(self):
        line = "1948 -rwxrwxr-x 1 root backup 1990748 Jan 02  2025 core.thermald.690.gz"
        item = self.items("header\n" + line)["crash:thermald"]
        self.assertEqual(list(item.citations.values()), [line])


class DescribedRecordTests(unittest.TestCase):
    def test_records_grouped_by_description_not_by_severity_line(self):
        from tests.helpers import text_chunk
        block = ("Severity:    Critical\nDescription: CPU 2 temperature is greater than the upper critical threshold.\n"
                 "------\nx\ny\nz\n"
                 "Severity:    Critical\nDescription: Fan 3 RPM is less than the lower critical threshold.")
        store, _ = load_chunks(write_jsonl([text_chunk(1, "AAA1111", "tsr/dbglog/iDRACDebug.txt", block)]))
        texts = sorted(i.text for i in build_evidence(
            store.chunks_for("AAA1111", "TSR20260731160128_AAA1111.pl.zip")) if i.kind == "log_line")
        self.assertEqual(len(texts), 2)  # two different events, not one "Severity: Critical" group
        self.assertTrue(texts[0].startswith("Description: CPU 2"))


class FleetBaselineTests(unittest.TestCase):
    def test_no_fleet_comparison_with_too_few_servers(self):
        store, _ = load_chunks(write_jsonl(faulty_server("AAA1111") + faulty_server("CCC3333")))
        baseline = FleetBaseline(store)
        self.assertEqual(baseline.prevalence("sel:The watchdog timer reset the system."), 0.0)

    def test_fleet_comparison_with_enough_servers(self):
        tags = ["AAA1111", "BBB1111", "CCC1111", "DDD1111", "EEE1111", "FFF1111"]
        store, _ = load_chunks(write_jsonl([r for t in tags for r in faulty_server(t)]))
        self.assertEqual(FleetBaseline(store).prevalence("sel:The watchdog timer reset the system."), 1.0)


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.store, _ = load_chunks(write_jsonl(faulty_server() + quiet_server()))
        self.baseline = FleetBaseline(self.store)

    def select(self, tag):
        return select_evidence(self.store.chunks_for(tag, f"TSR20260731160128_{tag}.pl.zip"), self.baseline)

    def test_routine_events_excluded_and_reported(self):
        result = self.select("AAA1111")
        texts = [i.text for i in result.selected]
        self.assertFalse(any("Successfully logged in" in t for t in texts))
        self.assertIn("USR0030", result.excluded_routine)

    def test_notable_info_event_is_kept(self):
        texts = [i.text for i in self.select("AAA1111").selected]
        self.assertIn("System CPU Resetting.", texts)

    def test_recovery_kept_only_with_matching_problem(self):
        texts = [i.text for i in self.select("AAA1111").selected]
        self.assertIn("The Integrated NIC 1 Port 3 network link is started.", texts)

    def test_keys_are_sequential_and_unique(self):
        keys = [i.key for i in self.select("AAA1111").selected]
        self.assertEqual(keys, [f"E{n:02d}" for n in range(1, len(keys) + 1)])

    def test_unknown_informational_event_is_reported_not_dropped(self):
        from tests.helpers import event
        extra = [event(9, "AAA1111", "ZZZ999", "A brand-new kind of event.", severity="Informational",
                       category="Configuration")]
        store, _ = load_chunks(write_jsonl(faulty_server() + extra))
        result = select_evidence(store.chunks_for("AAA1111", "TSR20260731160128_AAA1111.pl.zip"),
                                 FleetBaseline(store))
        self.assertIn("ZZZ999", [i.message_id for i in result.unclassified])
        self.assertNotIn("ZZZ999", [i.message_id for i in result.selected])

    def test_quiet_server_selects_nothing(self):
        self.assertEqual(self.select("BBB2222").selected, [])
