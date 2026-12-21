"""TSR ingestion: Apurva's real parser run on synthetic TSR bundles."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import config
from app.ingest import IngestError, JobStore, download_tsr, ingest, validate_file_name
from app.investigation import InvestigationEngine
from app.load_chunks import load_chunks
from tests.helpers import faulty_server, write_jsonl
from tests.tsr_factory import LCLOG, SEL, make_tsr

NAME = "TSR20260731160128_ZZZ9999.pl.zip"


class IngestTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(config, "LLM_PROVIDER", "extractive")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = Path(tempfile.mkdtemp())
        self.base = write_jsonl(faulty_server())
        store, _ = load_chunks(self.base)
        self.engine = InvestigationEngine(store, summaries_dir=self.tmp / "summaries",
                                          ingested_dir=self.tmp / "ingested")
        self.jobs = JobStore(self.tmp / "jobs.json")

    def run_ingest(self, zip_path, name=NAME, **kw):
        job = self.jobs.create(None, name)
        return ingest(self.engine, self.jobs, job["job_id"], zip_path, name, **kw)

    def test_valid_tsr_end_to_end(self):
        job = self.run_ingest(make_tsr(self.tmp), expected_service_tag="ZZZ9999",
                              ticket_number="T-7", upload_id="u-1")
        self.assertEqual(job["status"], "completed", job.get("error"))
        self.assertEqual(job["service_tag"], "ZZZ9999")
        ids = [c.chunk_id for c in self.engine.store.chunks_for("ZZZ9999", NAME)]
        self.assertTrue(ids and all(i.startswith("TSR20260731160128_ZZZ9999__chunk_") for i in ids))
        result = self.engine.load_saved("ZZZ9999")
        self.assertEqual(result["ticket_number"], "T-7")
        self.assertIn("Specific to this server: CRITICAL The watchdog timer reset the system",
                      result["executive_summary"])
        self.assertIn("raidpop", [e["component"] for e in result["evidence"]])
        nic = next(e for e in result["evidence"] if e["message_id"] == "NIC100")
        self.assertEqual(nic["occurrences"], 1 + 3)  # LOG007 repeat folded in
        for ev in result["evidence"]:  # every citation points at the ingested TSR
            for ref in ev["references"]:
                self.assertEqual(ref["source_tsr"], NAME)

    def test_ingested_tsr_survives_restart(self):
        self.run_ingest(make_tsr(self.tmp))
        store, report = load_chunks(self.base, extra_dir=self.tmp / "ingested")
        self.assertTrue(report.ok)
        self.assertTrue(store.has_tsr(NAME))

    def test_duplicate_upload_is_idempotent(self):
        self.run_ingest(make_tsr(self.tmp))
        count = len(self.engine.store)
        job = self.run_ingest(make_tsr(self.tmp))
        self.assertEqual(job["status"], "completed")
        self.assertEqual(len(self.engine.store), count)
        self.assertTrue(any("already ingested" in w for w in job["warnings"]))

    def test_force_replaces(self):
        self.run_ingest(make_tsr(self.tmp))
        count = len(self.engine.store)
        job = self.run_ingest(make_tsr(self.tmp), force=True)
        self.assertEqual((job["status"], len(self.engine.store)), ("completed", count))

    def test_forced_reingest_of_base_tsr_does_not_double_after_restart(self):
        base_tsr = "TSR20260731160128_AAA1111.pl.zip"
        before = len(self.engine.store.chunks_for("AAA1111", base_tsr))
        self.run_ingest(make_tsr(self.tmp, base_tsr), name=base_tsr, force=True)
        store, _ = load_chunks(self.base, extra_dir=self.tmp / "ingested")
        after = len(store.chunks_for("AAA1111", base_tsr))
        self.assertGreater(after, 0)
        self.assertEqual(after, len(self.engine.store.chunks_for("AAA1111", base_tsr)))
        self.assertNotEqual(after, before + after)  # not doubled

    def test_service_tag_mismatch_is_warned(self):
        job = self.run_ingest(make_tsr(self.tmp), expected_service_tag="OTHER11")
        self.assertTrue(any("belongs to ZZZ9999" in w for w in job["warnings"]))

    def test_partial_extraction_is_reported(self):
        files = {"tsr/hardware/CurrentMBSEL/CurrentMBSEL.txt": SEL,
                 "tsr/hardware/broken.xml": "<not closed"}
        job = self.run_ingest(make_tsr(self.tmp, files=files))
        self.assertEqual(job["status"], "completed")
        self.assertTrue(any("partial extraction" in w for w in job["warnings"]))

    def assert_fails(self, job, code):
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["error"]["code"], code)

    def test_not_a_zip(self):
        bad = self.tmp / NAME
        bad.write_text("this is not a zip")
        self.assert_fails(self.run_ingest(bad), "invalid_zip")

    def test_empty_file(self):
        bad = self.tmp / NAME
        bad.write_bytes(b"")
        self.assert_fails(self.run_ingest(bad), "empty_file")

    def test_no_supported_files(self):
        self.assert_fails(self.run_ingest(make_tsr(self.tmp, files={"tsr/a.json": "{}"})), "no_supported_files")

    def test_only_malformed_content_gives_empty_extraction(self):
        self.assert_fails(self.run_ingest(make_tsr(self.tmp, files={"tsr/a.xml": "<broken"})), "empty_extraction")

    def test_zip_bomb_guard(self):
        files = {"tsr/big.txt": "A" * (2 * 1024 * 1024)}
        with mock.patch.object(config, "MAX_UNCOMPRESSED_MB", 1):
            self.assert_fails(self.run_ingest(make_tsr(self.tmp, files=files)), "too_large_uncompressed")

    def test_size_limit(self):
        with mock.patch.object(config, "MAX_TSR_MB", 0):
            self.assert_fails(self.run_ingest(make_tsr(self.tmp)), "too_large")

    def test_parser_missing(self):
        with mock.patch.object(config, "PARSER_PATH", self.tmp / "nope.py"):
            self.assert_fails(self.run_ingest(make_tsr(self.tmp)), "parser_missing")

    def test_file_name_validation(self):
        for bad in ("evil.zip", "../../TSR20260731160128_AAA.pl.zip.exe", "TSR_ABC.pl.zip", ""):
            with self.assertRaises(IngestError):
                validate_file_name(bad)
        self.assertEqual(validate_file_name("C:/tmp/" + NAME), NAME)  # path parts stripped

    def test_download_guard(self):
        for url in ("http://bucket.s3.ap-south-1.amazonaws.com/x", "https://evil.example.com/x",
                    "file:///etc/passwd", "https://169.254.169.254/latest"):
            with self.assertRaises(IngestError) as ctx:
                download_tsr(url, self.tmp / "x.zip")
            self.assertEqual(ctx.exception.code, "download_not_allowed")

    def test_job_store_persists(self):
        job = self.jobs.create("upload-123", NAME)
        self.jobs.update(job["job_id"], status="completed")
        self.assertEqual(JobStore(self.tmp / "jobs.json").get("upload-123")["status"], "completed")


class OpenAICompatibleTests(unittest.TestCase):
    def test_adapter_parses_reply(self):
        from app import summarizer
        with mock.patch.object(config, "OPENAI_COMPAT_BASE_URL", "http://gateway.local/v1"), \
             mock.patch.object(config, "OPENAI_COMPAT_MODEL", "approved-model"), \
             mock.patch.object(summarizer, "_post_json",
                               return_value={"choices": [{"message": {"content": "{\"findings\": []}"}}]}) as post:
            self.assertEqual(summarizer.call_openai_compatible([{"role": "user", "content": "x"}]),
                             "{\"findings\": []}")
            url, payload, _ = post.call_args[0]
            self.assertEqual(url, "http://gateway.local/v1/chat/completions")
            self.assertEqual(payload["messages"][0]["role"], "system")

    def test_adapter_requires_configuration(self):
        from app import summarizer
        with mock.patch.object(config, "OPENAI_COMPAT_BASE_URL", ""):
            with self.assertRaises(summarizer.LLMError):
                summarizer.call_openai_compatible([])


class OllamaAndReviewTests(unittest.TestCase):
    def test_ollama_payload_enforces_schema_and_context(self):
        from app import summarizer
        with mock.patch.object(config, "OLLAMA_MODEL", "qwen2.5:3b"), \
             mock.patch.object(summarizer, "_post_json",
                               return_value={"message": {"content": "{}"}}) as post:
            summarizer.call_ollama([{"role": "user", "content": "x"}])
            url, payload, _ = post.call_args[0]
        self.assertTrue(url.endswith("/api/chat"))
        self.assertEqual(payload["format"]["required"][0], "status")
        self.assertEqual(payload["options"]["num_ctx"], config.OLLAMA_NUM_CTX)
        self.assertEqual(payload["options"]["temperature"], 0)

    def test_schema_matches_validator_fields(self):
        from app.summarizer import OUTPUT_SCHEMA, REPORT_SCHEMA, REPORT_FIELDS
        finding = OUTPUT_SCHEMA["properties"]["findings"]["items"]["required"]
        self.assertEqual(set(finding), {"title", "area", "severity", "confidence", "description", "evidence_keys"})
        self.assertEqual(tuple(REPORT_SCHEMA["required"]), REPORT_FIELDS)

    def test_review_file_and_score(self):
        from eval.review import score, write_review_file
        result = {"service_tag": "T1", "findings": [{"title": "A", "description": "d", "evidence_keys": ["E01"],
                                                      "source": "llm"}],
                  "probable_causes": [], "evidence": [{"key": "E01", "message": "m", "occurrences": 1,
                                                        "first_seen": None, "last_seen": None}],
                  "method": {"summary_generated_by": "LLM: ollama / x"}}
        path = write_review_file([result], Path(tempfile.mkdtemp()))
        items = json.loads(path.read_text())
        items[0]["supported"] = False
        path.write_text(json.dumps(items))
        self.assertEqual(score(path)["unsupported_claim_rate"], 1.0)


class ReviewServerToolTests(unittest.TestCase):
    def test_review_file_for_any_server(self):
        from eval.review_server import review_servers
        from eval.review import write_review_file
        store, _ = load_chunks(write_jsonl(faulty_server()))
        eng = InvestigationEngine(store, summaries_dir=tempfile.mkdtemp())
        with mock.patch.object(config, "LLM_PROVIDER", "extractive"):
            results = review_servers(eng, ["AAA1111"])
        path = write_review_file(results, Path(tempfile.mkdtemp()))
        self.assertEqual(json.loads(path.read_text()), [])  # rule-based mode: nothing to judge
