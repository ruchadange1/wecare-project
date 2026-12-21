# Production roadmap (not implemented in the POC)

Recommended target architecture: **detect -> correlate -> retrieve -> explain -> verify**.

| Item | Why | Evidence / status |
|---|---|---|
| Detect-then-explain: rules fix the findings list; the LLM explains each finding in a focused call | Completeness by construction; small tasks suit smaller models | Run 2: model wrote ~9 of ~31 findings; coverage check added 22 |
| Vendor message-ID knowledge base (event registry: severity, component, recommended action) | Systematic detection of new message IDs; authoritative next steps | Availability/format/licensing to verify |
| Model inside Teqsys's AWS account (ap-south-1), or self-hosted 7-14B if cloud is not allowed | Privacy, audit, no GPU operations; stronger model | Requires company approval; choose by running the gold set |
| Past-ticket retrieval (embeddings over resolved tickets) | Best source for probable causes | Requires access to ticket history; unverified |
| Larger gold set (30-50 facts from support engineers, on TSRs not used to build rules) | 11 facts show the pipeline works, not general accuracy | Needs engineer time |
| Agent feedback on findings | Grows the evaluation set from real use | Needs dashboard + storage work |
| Parse JSON / nested archives inside TSRs | Parser covers .txt/.log/.xml only | Apurva |
