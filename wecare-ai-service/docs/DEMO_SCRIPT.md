# Demo script (about 10 minutes)

## Before the demo
- AI service running: `python -m uvicorn app.main:app --host 127.0.0.1 --port 8000`
  (`.env` has `AI_SERVICE_API_KEY`; `/health` shows `"auth": "enabled"`).
- Node backend running with the integration patch and the same key in its `.env`.
- Dashboard open: `wecare-upload-system/public/dashboard.html`.
- One real TSR zip ready (approved for demo use), named `TSR<date>_<servicetag>.pl.zip`.

## Path A - full flow (needs working AWS credentials)
1. **Upload**: open the upload page, enter the device serial (= service tag) and ticket number,
   choose the TSR, upload. *Say:* "This is the existing WeCare upload system, unchanged."
2. **Automatic start**: open the dashboard, click the new upload. The drawer shows
   "Waiting for the security scan..." then "Investigating automatically... (parsing)".
   *Say:* "Nobody types a question. The scan finishing triggers the investigation."
3. **Summary**: after a few minutes (local LLM on CPU) the panel shows severity, the method
   label "Rule-based findings + AI suggestions (ollama / qwen2.5:3b)" and the executive summary.
   *Say:* "The model runs on this laptop - no customer data leaves it."
   *Say:* "Current problems specific to this server come first. Signals every server shows are
   counted as background. Old events are listed separately as historical."
4. **Finding and evidence**: expand a current finding -> evidence -> excerpt.
5. **View source**: click "View source". *Say:* "This is the exact record from the TSR. Every
   citation is checked against the source before it is shown - fabricated citations are removed."
6. **Rest of panel**: affected components, recommended next steps, timeline, limitations
   (incl. "Citations verified: N of N").
7. **Error handling** (optional): upload a non-TSR file -> "AI investigation applies to TSR bundles only".

## Path B - fallback (AWS credentials not yet rotated)
1. In http://localhost:8000/docs -> `POST /ingest/upload` -> paste the key into the `x-api-key` field, choose the TSR
   file and an `upload_id` -> `GET /jobs/{upload_id}` shows `completed` with the investigation.
2. In the dashboard, open any existing upload row for the **same device serial**: the panel shows
   that investigation, labelled "showing the latest one for the same device".
3. Continue from step 3 of Path A.

## Final human live-demo test (pass/fail)
| Check | Pass when |
|---|---|
| Upload of a real TSR | Row appears in the dashboard |
| Automatic investigation | Panel reaches a summary without any typed input |
| Severity | Shown, and reflects current (not historical) problems |
| Current vs historical | Separate sections, dates visible |
| Server-specific vs background | Separate sections |
| Findings / components / timeline / next steps / limitations | All visible |
| Evidence | At least one "View source" opens the matching record |
| Method label | "Rule-based findings + AI suggestions (ollama / qwen2.5:3b)" ("Rule-based analysis (no LLM)" only if the LLM failed) |
| AI suggestions | Shown in their own section, labelled "not verified" |
| Error state | Stopping the AI service shows "not reachable" with Retry |
