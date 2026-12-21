"""TEST 10 - citation validation rejects every kind of bad evidence."""
import unittest
from dataclasses import replace

from app.citations import (CitationValidator, report_needs_retry, validate_model_output,
                           validate_narrative_report)
from app.evidence import FleetBaseline
from app.load_chunks import load_chunks
from app.selection import select_evidence
from tests.helpers import faulty_server, write_jsonl

TAG = "AAA1111"
TSR = f"TSR20260731160128_{TAG}.pl.zip"


class CitationTests(unittest.TestCase):
    def setUp(self):
        other = faulty_server("CCC3333")
        self.store, _ = load_chunks(write_jsonl(faulty_server(TAG) + other))
        selection = select_evidence(self.store.chunks_for(TAG, TSR), FleetBaseline(self.store))
        self.evidence = selection.by_key()
        self.watchdog = next(k for k, i in self.evidence.items() if "watchdog" in i.text)
        self.nic = next(k for k, i in self.evidence.items() if "link is down" in i.text)

    def validate(self, raw, evidence=None, tag=TAG):
        v = CitationValidator(self.store, evidence or self.evidence, tag, TSR)
        return validate_model_output(raw, v)

    def finding(self, keys, severity="warning", text="Finding"):
        return {"title": text, "severity": severity, "confidence": "high",
                "description": "desc", "evidence_keys": keys}

    def test_valid_citation_accepted(self):
        clean, report = self.validate({"findings": [self.finding([self.nic])]})
        self.assertEqual(len(clean["findings"]), 1)
        self.assertEqual(report.validity_rate, 1.0)

    def test_fabricated_key_removed_and_finding_dropped(self):
        clean, report = self.validate({"findings": [self.finding(["E99"])]})
        self.assertEqual(clean["findings"], [])
        self.assertEqual(report.invalid_keys, ["E99"])

    def test_mixed_keys_keep_only_valid(self):
        clean, _ = self.validate({"findings": [self.finding([self.nic, "E77"])]})
        self.assertEqual(clean["findings"][0]["evidence_keys"], [self.nic])

    def test_chunk_from_another_service_tag_rejected(self):
        item = self.evidence[self.nic]
        foreign = replace(item, citations={"CCC3333_c0001": item.text})
        clean, report = self.validate({"findings": [self.finding([self.nic])]},
                                      evidence={self.nic: foreign})
        self.assertEqual(clean["findings"], [])
        self.assertIn("CCC3333_c0001", report.chunks_rejected)

    def test_tampered_excerpt_rejected(self):
        item = self.evidence[self.nic]
        cid = next(iter(item.citations))
        fake = replace(item, citations={cid: "The NIC caught fire."})
        clean, _ = self.validate({"findings": [self.finding([self.nic])]}, evidence={self.nic: fake})
        self.assertEqual(clean["findings"], [])

    def test_severity_capped_to_evidence(self):
        clean, report = self.validate({"findings": [self.finding([self.nic], severity="critical")]})
        self.assertEqual(clean["findings"][0]["severity"], "warning")
        self.assertTrue(report.severity_capped)

    def test_text_mentioning_unknown_key_dropped(self):
        f = self.finding([self.nic], text="See also E55")
        clean, _ = self.validate({"findings": [f]})
        self.assertEqual(clean["findings"], [])

    def test_causes_and_steps_need_evidence(self):
        raw = {"probable_causes": [{"cause": "PSU", "evidence_keys": []}],
               "recommended_next_steps": [{"step": "Check NIC", "evidence_keys": [self.nic]}]}
        clean, _ = self.validate(raw)
        self.assertEqual(clean["probable_causes"], [])
        self.assertEqual(len(clean["recommended_next_steps"]), 1)

    def test_garbage_output_is_safe(self):
        clean, _ = self.validate({"findings": "not a list", "limitations": None})
        self.assertEqual(clean["findings"], [])

    def _narrative_validator(self):
        return CitationValidator(self.store, self.evidence, TAG, TSR)

    def test_narrative_valid_keys_are_counted_once(self):
        v = self._narrative_validator()
        report = validate_narrative_report({
            "initial_insights": f"Watchdog reset ({self.watchdog}).",
            "change_event_analysis": f"SEL dated the reset ({self.watchdog}).",
            "entity_analysis": "Reset path only.",
            "final_report": f"Confirm in OS logs ({self.watchdog}).",
        }, v)
        self.assertIn(self.watchdog, report["initial_insights"])
        self.assertEqual(v.report.keys_cited, 1)
        self.assertEqual(v.report.keys_valid, 1)
        self.assertEqual(v.report.invalid_keys, [])
        refs = v.verified_chunks(self.watchdog)
        self.assertTrue(refs)
        self.assertTrue(refs[0]["source_file"])
        self.assertTrue(refs[0]["line_range"])
        self.assertIn(refs[0]["excerpt"], self.store.get(refs[0]["chunk_id"]).content)

    def test_narrative_invalid_key_is_rejected_not_counted_valid(self):
        v = self._narrative_validator()
        report = validate_narrative_report({
            "initial_insights": f"Watchdog ({self.watchdog}) and fake E99.",
            "change_event_analysis": "Dated SEL only.",
            "entity_analysis": "Reset path.",
            "final_report": "Unconfirmed.",
        }, v)
        self.assertNotIn("E99", report["initial_insights"])
        self.assertIn(self.watchdog, report["initial_insights"])
        self.assertEqual(v.report.keys_cited, 2)
        self.assertEqual(v.report.keys_valid, 1)
        self.assertEqual(v.report.invalid_keys, ["E99"])

    def test_narrative_missing_citations_need_retry_when_required(self):
        v = self._narrative_validator()
        report = validate_narrative_report({
            "initial_insights": "A reset occurred.",
            "change_event_analysis": "Sequence is unclear.",
            "entity_analysis": "No component named.",
            "final_report": "No diagnosis.",
        }, v)
        self.assertEqual(v.report.keys_cited, 0)
        self.assertEqual(v.report.keys_valid, 0)
        self.assertTrue(report_needs_retry({"initial_insights": "x"}, report, require_citations=True))
        self.assertFalse(report_needs_retry({"initial_insights": "x"}, report, require_citations=False))
