# Security

## Status: NOT company-demo ready until the company actions below are done

### Company / Aditya actions (cannot be done in code)
| # | Action | Why |
|---|---|---|
| 1 | **Revoke and regenerate** the AWS access key, Strapi API token and Anthropic API key that were committed in `wecare-upload-system/server/.env.example` | They are in git history; deleting them from the file does not remove them |
| 2 | Replace that file with the placeholder version from the integration patch | Stops further exposure |
| 3 | Check the GitHub repository's visibility and history; if it was ever public, treat the keys as compromised | Public keys are scraped quickly |
| 4 | Confirm no TSR data or `normalized_chunks.jsonl` was ever committed | They contain customer IPs, account names and domains |
| 5 | Mentor/company approval for: real TSRs in the demo, data on laptops, any LLM provider, sharing records with AI assistants | Data-handling decisions belong to the company |
| 6 | Set `CORS_ORIGIN` in the Node `.env` to the dashboard origin (it defaults to `*`) | Limits which sites can call the backend |

### Implemented in the AI service
| Control | Where |
|---|---|
| Shared-secret `X-API-Key` on every endpoint except `/health` (constant-time comparison); `/health` reports if auth is disabled | `app/main.py` |
| Binds to `127.0.0.1` in all run instructions; CORS closed (server-to-server only) | README, `app/main.py` |
| TSR file name validated (no paths), size limit, zip validity, entry limit, uncompressed-size limit (zip bomb) | `app/ingest.py` |
| Apurva's parser runs with a fixed argument list (no shell), in a private temp folder, with a timeout | `app/ingest.py` |
| Presigned download only over https from allow-listed hosts (SSRF guard); URLs never logged | `app/ingest.py` |
| Request validation (service tag pattern, field lengths) | `app/main.py` |
| Logs contain ids, counts and error codes only - never record content | all modules |
| Raw evidence endpoint requires the API key; Node proxy only returns evidence for the upload's own device | `app/main.py`, integration patch |
| Rule-based mode sends nothing outside the machine; LLM mode redacts IPs, accounts and e-mails and requires explicit configuration | `app/redaction.py`, `.env.example` |
| `.env`, data, summaries, ingested TSRs, jobs and eval results are git-ignored | `.gitignore` |
| No secrets in code; `.env.example` holds placeholders only | `.env.example` |

### Known residual risks (POC)
- Redaction removes IPs, account names and e-mails, not hostnames, service tags or firmware details.
- Single shared API key; no per-user authorization in the AI service (the dashboard has none either).
- The malware scan in the upload system is simulated (existing behaviour).
