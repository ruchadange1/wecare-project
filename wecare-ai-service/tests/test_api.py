"""API tests (run where fastapi, httpx and python-multipart are installed).
All writes go to a temporary folder; authentication is switched on."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    from fastapi.testclient import TestClient
    HAVE_FASTAPI = True
except ImportError:
    HAVE_FASTAPI = False

from app import config
from tests.helpers import REAL_DATA
from tests.tsr_factory import make_tsr

KEY = {"X-API-Key": "test-key"}


@unittest.skipUnless(HAVE_FASTAPI and REAL_DATA.exists(), "needs fastapi, httpx, python-multipart and real data")
class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.patchers = [mock.patch.object(config, name, value) for name, value in {
            "API_KEY": "test-key", "JOBS_FILE": cls.tmp / "jobs.json",
            "INGESTED_DIR": cls.tmp / "ingested", "SUMMARIES_DIR": cls.tmp / "summaries"}.items()]
        for p in cls.patchers:
            p.start()
        from app.main import app
        cls.client_cm = TestClient(app)
        cls.client = cls.client_cm.__enter__()  # runs the startup hook

    @classmethod
    def tearDownClass(cls):
        cls.client_cm.__exit__(None, None, None)
        for p in cls.patchers:
            p.stop()

    def test_health_is_public_and_reports_auth(self):
        body = self.client.get("/health").json()
        self.assertEqual((body["status"], body["auth"]), ("ok", "enabled"))
        self.assertGreaterEqual(body["chunks_loaded"], 46881)

    def test_endpoints_require_api_key(self):
        for path in ("/datasets", "/investigations/4PK5MP2", "/evidence/chunk_000001", "/jobs/x"):
            self.assertEqual(self.client.get(path).status_code, 401, path)
            self.assertEqual(self.client.get(path, headers={"X-API-Key": "wrong"}).status_code, 401, path)

    def test_investigation_create_fetch_and_evidence(self):
        r = self.client.post("/investigations", json={"service_tag": "4PK5MP2", "ticket_number": "T-42"},
                             headers=KEY)
        self.assertEqual(r.status_code, 200, r.text)
        saved = self.client.get("/investigations/4PK5MP2", headers=KEY).json()
        self.assertEqual(saved["investigation_id"], r.json()["investigation_id"])
        ref = r.json()["evidence"][0]["references"][0]
        src = self.client.get(f"/evidence/{ref['chunk_id']}", headers=KEY).json()
        self.assertIn(ref["excerpt"], src["content"])

    def test_bad_requests(self):
        self.assertEqual(self.client.post("/investigations", json={"service_tag": "XXXXXXX"},
                                          headers=KEY).status_code, 404)
        self.assertEqual(self.client.post("/investigations", json={}, headers=KEY).status_code, 422)
        self.assertEqual(self.client.post("/investigations", json={"service_tag": "../etc"},
                                          headers=KEY).status_code, 422)
        self.assertEqual(self.client.get("/evidence/chunk_nope", headers=KEY).status_code, 404)

    def test_upload_ingestion_end_to_end(self):
        name = "TSR20260801120000_API0001.pl.zip"
        path = make_tsr(self.tmp, name)
        with open(path, "rb") as f:
            r = self.client.post("/ingest/upload", headers=KEY, files={"file": (name, f, "application/zip")},
                                 data={"upload_id": "up-api-1", "ticket_number": "T-9"})
        self.assertEqual(r.status_code, 202, r.text)
        job = self.client.get("/jobs/up-api-1", headers=KEY).json()  # background task already ran
        self.assertEqual(job["status"], "completed", job.get("error"))
        self.assertEqual(job["investigation"]["service_tag"], "API0001")
        self.assertEqual(job["investigation"]["ticket_number"], "T-9")

    def test_upload_rejects_bad_name(self):
        r = self.client.post("/ingest/upload", headers=KEY, files={"file": ("evil.exe", b"x")})
        self.assertEqual((r.status_code, r.json()["code"]), (422, "invalid_file_name"))

    def test_url_ingestion_blocks_disallowed_hosts(self):
        r = self.client.post("/ingest/url", headers=KEY, json={
            "download_url": "https://169.254.169.254/latest", "upload_id": "up-ssrf",
            "file_name": "TSR20260801120000_API0002.pl.zip"})
        self.assertEqual(r.status_code, 202)
        job = self.client.get("/jobs/up-ssrf", headers=KEY).json()
        self.assertEqual((job["status"], job["error"]["code"]), ("failed", "download_not_allowed"))
