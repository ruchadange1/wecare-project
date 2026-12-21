# WeCare AI investigation — integration patch for `wecare-upload-system`

**For:** Aditya (review and merge). **Written by:** Rucha's AI work (Claude-assisted).
**Effect:** clean TSR uploads are investigated automatically, and the dashboard drawer shows the result.
No chatbot; the existing chat panel is untouched.

## URGENT, before anything else: credential rotation
`server/.env.example` in the repository contains **live-looking AWS, Strapi and Anthropic keys**.
1. Revoke/regenerate all three (AWS IAM, Strapi admin -> API Tokens, Anthropic console).
2. Replace `server/.env.example` with `files/server/.env.example` (placeholders only).
   It is deliberately **not** in the `.patch` file, because a diff would contain the old secrets.
3. If the repository was ever public, treat the keys as compromised.

## What changes (9 files; 5 new)
| File | Change |
|---|---|
| `server/aiClient.js` (new) | Calls the AI service with `X-API-Key`, 15 s timeout; never throws into the upload flow; never logs presigned URLs |
| `server/s3Service.js` | Adds `createPresignedDownloadUrl(key)` (15-minute GET URL) |
| `server/routes/uploads.js` | After the simulated scan marks a file `clean`, TSR bundles (`TSR<14 digits>_<tag>.pl.zip`) are sent to the AI service. New routes: `GET /api/uploads/:id/investigation`, `POST /api/uploads/:id/investigation/retry`, `GET /api/uploads/:id/evidence/:chunkId` (only evidence for the upload's own device) |
| `public/ai-investigation.js` (new) | Drawer panel: severity, method label, summary, current / background / historical findings, evidence, view source, components, next steps, timeline, limitations, loading/error/retry states. All text HTML-escaped |
| `public/dashboard.html` | Loads the panel script, adds CSS, widens the drawer to 560 px, adds one drawer row and one `AIInvestigation.load(...)` call |
| `server/package.json` | Adds `"test": "node --test"` |
| `server/test/*` (new) | 16 tests using Node's built-in runner and stand-ins (no credentials needed) |
| `server/.env.example` | Placeholders only + AI settings (see above) |

## Local mode (new): run everything without AWS
`STORAGE_MODE=local` stores uploads in `server/local-uploads/` and sends the file straight to the AI
service, so the full upload -> investigation -> dashboard flow runs on one laptop. `STORAGE_MODE=s3`
(the default) leaves the S3 behaviour as before. Files added: `server/localStorage.js` (HMAC-signed 5-minute
upload URLs, path-traversal protection), small changes in `server/index.js`, `server/s3Service.js`,
`routes/uploads.js`, `aiClient.js`; `run-local.ps1` and `RUN_LOCAL.md` explain how to run it. Local mode
is a development switch: the final company demo should use S3 once a bucket and keys exist.

## Apply
From the repository root, either copy the files in `files/` over the repository, or:
```
git apply --check wecare-upload-system.patch
git apply wecare-upload-system.patch
```
then copy `files/server/.env.example` over `server/.env.example`.

## Configure (`server/.env`)
```
AI_SERVICE_URL=http://127.0.0.1:8000
AI_SERVICE_API_KEY=<same value as AI_SERVICE_API_KEY in wecare-ai-service/.env>
AI_INVESTIGATION_ENABLED=true
MAX_FILE_SIZE_MB=50     # REQUIRED: a real TSR measured 12.5 MB; the old 10 MB default rejects it
```
Also set `CORS_ORIGIN` to the dashboard origin instead of `*`.

## Test
```
cd server
npm test            # expect: 16 pass, 0 fail (works without AWS)
npm start
```
With the AI service running, upload a TSR and open it in the dashboard: the "AI investigation
(automatic)" row progresses from "Waiting for the security scan" to the summary.

## Design notes for review
- AWS credentials stay in Node; the AI service only receives a 15-minute presigned URL and only
  accepts `https` URLs on `*.amazonaws.com`.
- If no job exists for an upload (e.g. uploaded before this patch), the route falls back to the
  latest investigation for the same device serial and the panel labels it as such.
- If the AI service is down, uploads are unaffected; the panel shows "not reachable" with Retry.
- `GET /api/uploads/` and the existing chat are unchanged.
