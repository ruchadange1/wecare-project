# API

Base URL: `http://127.0.0.1:8000`. All endpoints except `/health` require the header
`X-API-Key: <AI_SERVICE_API_KEY>` when that variable is set (it must be for any demo).
Interactive docs: `/docs`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Status, chunks loaded, LLM provider, whether auth is enabled |
| GET | `/datasets` | TSRs loaded (service tag, TSR, counts) |
| POST | `/ingest/url` | Backend path: presigned S3 URL -> download, parse, investigate (202, background) |
| POST | `/ingest/upload` | Local/demo path: multipart TSR file (202, background) |
| GET | `/jobs/{job_id}` | Ingestion status; includes `investigation` when completed |
| POST | `/investigations` | Re-run the investigation for a loaded TSR |
| GET | `/investigations/{service_tag}?source_tsr=` | Saved investigation (no re-run) |
| GET | `/evidence/{chunk_id}` | Full source record behind a citation ("view source") |

## Ingestion

`POST /ingest/url`
```json
{"download_url": "https://<bucket>.s3.ap-south-1.amazonaws.com/...",
 "file_name": "TSR20260731160128_4PK5MP2.pl.zip",
 "upload_id": "3f2c...", "ticket_number": "T-123", "expected_service_tag": "4PK5MP2", "force": false}
```
`job_id` equals `upload_id` when given. Job `status` moves through
`queued -> downloading -> validating -> parsing -> investigating -> completed | failed`.

Ingestion error codes (`error.code` in a failed job, or the response for request errors):
`invalid_file_name`, `empty_file`, `invalid_zip`, `too_large`, `too_large_uncompressed`,
`too_many_entries`, `no_supported_files`, `empty_extraction`, `parser_failed`,
`parser_timeout`, `parser_missing`, `download_not_allowed`, `download_failed`, `internal_error`.
Warnings (job still completes): duplicate upload, partial extraction, invalid records
skipped, service tag different from the device the upload was registered for.

## Investigation result (main fields)

| Field | Meaning |
|---|---|
| `status` | `findings_identified` or `no_significant_findings` |
| `overall_severity` | Highest severity among **current** findings (`critical`/`warning`/`informational`/`none`) |
| `historical_max_severity` | Highest severity among historical findings |
| `executive_summary` | Specific-to-this-server issues, background count, historical issues |
| `findings[]` | `title`, `area`, `severity`, `confidence`, `description`, `evidence_keys`, `recency` (`current`/`historical`/`undated`), `scope` (`this_server`/`fleet_wide`) |
| `probable_causes[]` | AI suggestions: `finding_id`, `cause`, `suggested_check`, `confidence` (low/medium), `evidence_keys`, `label` ("AI suggestion - not verified"), `verified: false`. Empty in rule-based mode |
| `recommended_next_steps[]` | `step`, `evidence_keys` |
| `timeline[]`, `affected_components[]` | Built in code from verified evidence |
| `evidence[]` | Each key with `references[]`: `chunk_id`, `stable_ref`, `source_tsr`, `source_file`, `line_range`, `timestamp`, `excerpt` |
| `unclassified_events[]` | Informational events neither known-routine nor notable (for review) |
| `findings[].source` | `llm` or `rules` (added by the coverage check, or rule-based mode) |
| `limitations[]` | What the summary cannot tell you |
| `method.summary_generated_by` | "Rule-based analysis (no LLM)" or "LLM: provider / model" |
| `citation_validation` | Counts of cited, valid and removed citations |
