# Run the whole WeCare flow on one laptop (no AWS needed)

Flow: upload page -> backend (local storage instead of S3) -> security-scan step -> AI service
(parse + investigate) -> dashboard drawer "AI investigation (automatic)".

`STORAGE_MODE=local` is a development/demo switch. With `STORAGE_MODE=s3` (the default) the backend
uses S3 exactly as before, which is what the final company demo should use once a bucket is available.

## Setup (once)
1. **AI service ready** (`C:\Teqsys\wecare-ai-service`, venv active): `python -m pytest -q` passes, and
   `data\normalized_chunks.jsonl` exists. For fast results use `python -m tools.set_env LLM_PROVIDER=extractive`;
   for the LLM demo use `LLM_PROVIDER=ollama` (Ollama running).
2. **Apply the patch**: copy the contents of `files\` over `wecare-upload-system\` (see INTEGRATION.md).
3. **Backend packages**: `cd server`, `npm install`, `npm test` (expect 16 pass).
4. **Backend `.env`** (in `server\`, run each line):
   ```
   copy .env.example .env
   python C:\Teqsys\wecare-ai-service\tools\set_env.py STORAGE_MODE=local MAX_FILE_SIZE_MB=50 CORS_ORIGIN=http://localhost:5500 AI_SERVICE_URL=http://127.0.0.1:8000
   $k = (Select-String -Path C:\Teqsys\wecare-ai-service\.env -Pattern '^AI_SERVICE_API_KEY=(.+)$').Matches[0].Groups[1].Value
   (Get-Content .env) -replace '^AI_SERVICE_API_KEY=.*', "AI_SERVICE_API_KEY=$k" | Set-Content .env
   ```
   The key is copied across without being printed.

## Run
From `wecare-upload-system`: `.\run-local.ps1` (or start the three commands inside it by hand).

## Live test
1. Upload page: Device Serial = the TSR's service tag (e.g. `2YHVB33` for `TSR20260731220417_2YHVB33.pl.zip`),
   optional ticket number, choose the TSR zip, upload.
2. Dashboard: open the row. The "AI investigation (automatic)" row goes from "Waiting for the security scan"
   to "Investigating automatically..." to the summary.
3. Check the pass/fail list in the AI service's `docs\DEMO_SCRIPT.md`.

## Notes
- Uploaded files are stored in `server\local-uploads\` (customer data: git-ignored, never share it).
- Download links are disabled in local mode; the AI service receives the file directly.
- A TSR whose service tag is already loaded is recognised as a duplicate (the existing data is re-investigated).
