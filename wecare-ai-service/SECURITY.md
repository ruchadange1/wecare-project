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

### Known residual risks and remaining security limitations

#### Customer isolation (not implemented — requires company identity system)
The AI service authenticates services with a single shared API key (`X-API-Key`). This authenticates
the Node backend as a trusted caller but provides **no per-customer authorization**. Any request
carrying the API key can access investigations and evidence for any service tag. In production,
customer-level authorization must be layered on top using the company's identity system (e.g. JWT
claims verifying the caller owns the device being queried). This cannot be implemented in code
without knowing the company's auth infrastructure.

#### Simulated malware scanning (not implemented — requires company infrastructure)
The Node backend marks uploaded files `scan_status='clean'` after a **4-second timer**. This is
a placeholder. No actual virus or malware analysis occurs. Files that are potentially malicious can
trigger TSR parsing and investigation. In production, replace this with:
- A real scanning pipeline (e.g. ClamAV, AWS GuardDuty Malware Protection, or a Lambda triggered
  by an S3 event notification).
- Files must remain in `scan_status='pending'` or `scan_status='quarantined'` until a real scan
  confirms they are clean.
- The AI ingestion trigger (`triggerAiInvestigation`) must only fire after a confirmed-clean result
  from the real scanner, not after the timer.
- If production scanning infrastructure is unavailable, keep files in `pending` state and document
  clearly that the demo is operating without malware scanning.

#### Other residual risks
- Redaction removes IPs, account names, emails, tokens, passwords and PEM keys from LLM input.
  Hostnames, service tags, firmware version strings and component names are not redacted.
- Node.js chat route is disabled (`/api/chat` returns 503). If re-enabled, it must use the
  Ollama-based AI service, not an external hosted API.
- S3 bucket encryption and access control must be verified in the deployment configuration.
  The code assumes server-side encryption is enforced by the bucket policy.
- Presigned upload URLs are HMAC-signed in local mode. In S3 mode, AWS SDK presigned URLs are used.
  Confirm URL expiry and scope are set correctly in your AWS configuration.
- The `/ready` endpoint is unauthenticated (intentional — it's a readiness probe). Do not expose
  it on a public interface in production; keep it on the internal/loopback interface only.
