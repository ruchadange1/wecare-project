# Architecture

## Final end-to-end flow

```
Support user uploads TSR on the existing upload page          [existing - Aditya]
        | presigned PUT
        v
S3 (ap-south-1) stores the file                                [existing]
        |
Node backend: confirm -> security scan marks "clean"          [existing + AI patch]
        |  creates a 15-minute presigned GET URL (AWS keys stay in Node)
        |  POST /ingest/url  (X-API-Key)
        v
AI Service (Python / FastAPI)                                  [this repository]
  1. download TSR (https, allow-listed host, size limit)
  2. validate: TSR file name, valid zip, entry/size limits (zip-bomb guard)
  3. Apurva's parser.py, unchanged, on that one TSR             [Apurva's code]
  4. normalized chunks -> schema validation -> added to the store
  5. evidence building: group events, fold repeats, parse SEL records,
     error-like log lines, iDRAC crash dumps
  6. evidence selection (retrieval): drop routine events, rank by severity,
     volume and rarity across the fleet
  7. summary: rule-based (default) or an approved LLM (redacted input)
  8. citation validation (5 checks) + severity capped by evidence
  9. deterministic timeline, components, current/historical, server/fleet scope
 10. investigation saved; job marked completed
        |  GET /jobs/{upload_id}, GET /evidence/{chunk_id}
        v
Node backend: GET /api/uploads/:id/investigation (proxy)       [AI patch]
        v
Dashboard drawer: "AI investigation (automatic)" panel         [AI patch]
```

## Components and ownership

| Component | Owner | Location |
|---|---|---|
| Upload page, S3, scan, SQLite, Strapi mirror | Aditya (existing) | `wecare-upload-system` |
| AI trigger, proxy routes, dashboard panel | Rucha (written), Aditya (review/merge) | integration patch |
| TSR parser | Apurva | `vendor/apurva_parser/parser.py` (unchanged) |
| Ingestion, evidence, selection, summary, validation, API | Rucha | `app/` |

## Key design decisions

| Decision | Reason |
|---|---|
| Structured + keyword evidence selection, no embeddings at runtime | Measured: rules found 8/8 verified facts, embeddings 6/8 and added no relevant evidence after the crash-dump rule ([EXPERIMENTS.md](EXPERIMENTS.md)) |
| Rule-based summary as the default and fallback | Works with no external service and no data leaving the machine; LLM is optional and needs approval |
| LLM sees short keys (E01...), never chunk ids | Removes the easiest hallucination; every key is verified afterwards |
| Timeline, components, recency, scope computed in code | Facts that must be exact are never written by a model |
| Parser run as a subprocess, unchanged | Respects ownership; her output format is the contract |
| Presigned download URL from Node | AWS credentials never reach the AI service |
| Files + JSON instead of a new database | POC scale (tens of TSRs); nothing to operate |
