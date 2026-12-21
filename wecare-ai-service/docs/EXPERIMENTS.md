# Experiment: do embeddings improve evidence selection?

**Date:** 2026-10-01 · **Decision:** not used at runtime (kept as documented, re-runnable experiment)

## Question
Does semantic search (embeddings) find important evidence in unstructured text logs
that keyword + structured selection misses? No user question is involved: 7 fixed
investigation topics (power, thermal, memory, storage, network, reset/crash, firmware)
act as the queries.

## Setup
- Model: `BAAI/bge-small-en-v1.5` (384 dimensions, 512-token input), run locally on CPU.
  Chosen over `all-MiniLM-L6-v2` because its 256-token limit would truncate most
  ~1,500-character chunks.
- Embedded: 2,655 text/log chunks. Excluded: lifecycle events (handled by structured
  rules) and large XML files (one huge chunk each; the model would only see a prefix).
- Index: exact NumPy cosine search per server (~250 chunks). FAISS not needed at this scale.
- Cost: 478 s one-time embedding on an i5-1135G7 laptop (cached); ~32 ms per topic search.
- Decision rule, fixed before results: keep embeddings only if they surface at least one
  relevant chunk that the rule-based pipeline misses.

## Results
**Test A — recall on 8 human-verified gold facts in text files**

| Approach | Found |
|---|---|
| Keyword + structured rules | 8 / 8 |
| Semantic search alone (top 5 per topic) | 6 / 8 |

Missed: the CPU 2 critical record inside a mostly-unrelated iDRACDebug chunk, and the
chassis-open SEL record. The PSU facts were retrieved by the thermal/storage/network/
reset topics but not by the power topic - suggesting similarity was driven by the SEL
file format rather than by meaning.

**Test B — chunks semantic search ranks highly that the rules never look at**
21 candidates across 5 servers, each judged against the source data and fleet baselines:

| Type | Count | Judgement |
|---|---|---|
| iDRAC `top`/process lists | 11 | Normal: same load pattern (11.5-15) on all 11 servers |
| Config/state output (kernel args, meminfo, netstat, MACs, firmware build) | 6 | Normal |
| ME firmware triage report | 1 | Normal (report states no issue) |
| CPU 2 temperature recovery | 1 | Already covered by SEL evidence |
| BIOS/diagnostics firmware update completed | 1 | Context, not a fault |
| iDRAC process core dump (`metric-engine`) | 1 | **Relevant** |

Precision of what embeddings added: 1 / 21.

## What the one relevant hit revealed
Searching all servers for core dumps showed 9 of 11 servers have iDRAC service crash
dumps (e.g. `raidpop` on 3CLDMP2, `thermald` on 3CL8MP2, a burst of 100+ dumps on
2YHVB33 around 2025-12-31). The rule-based pipeline missed all of them; embeddings found
one, on one server, under the "network" topic (the chunk also lists NIC MAC addresses).

Fix: a deterministic crash-dump rule (`crash_dump_items` in `app/evidence.py`) now
surfaces them on all 9 servers. Re-checked against Test B: the relevant candidate is now
covered, and the remaining 20 candidates were all judged not relevant.

## Decision
Embeddings add no relevant evidence beyond the improved rules on this data, at a cost
of a 478 s indexing step and a ~1 GB dependency (PyTorch). They are not used at runtime.
`app/semantic.py` and `eval/embedding_experiment.py` remain so the experiment can be
re-run if the data changes (e.g. new free-text sources such as engineer notes).

## Limitations
- Test B covers the top 3 results per topic on 5 servers; absence of other relevant hits
  is evidence, not proof.
- Candidate judgements were made by Claude against the source data, with a human
  spot-check of a sample.
- One embedding model and one topic wording were tested.
