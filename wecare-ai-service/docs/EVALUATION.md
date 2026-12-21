# Evaluation

## Method
- **Gold set** (`eval/gold_set.json`): 11 facts on 5 servers, drafted from the data and each
  **verified by a person** against its source record (`"verified": true`). Cases cover a recent
  critical event, an event confirmed in two files, old events that must be labelled historical,
  a rare hardware error, and a failed job plus link-down events.
- **Metrics** (`python -m eval.run_eval`): retrieval recall (fact reached the summarizer),
  summary recall (fact cited in the summary), severity accuracy, historical accuracy,
  mean rank, citation validity, time per investigation.
- **Independent miss check**: every SEL warning/critical record and every non-routine
  lifecycle warning type on all 11 servers (7,089 records) was checked for representation in
  the selected evidence - this does not depend on the gold set.

## Results (rule-based mode, final code)

| Metric | Result |
|---|---|
| Retrieval recall | 1.0 (11/11) |
| Summary recall | 1.0 (11/11) |
| Severity accuracy | 1.0 |
| Historical accuracy | 1.0 |
| Mean rank of gold facts | 3.7 |
| Citation validity (all 11 servers) | 100% of returned citations verified |
| Missed warning/critical records (all 11 servers) | 0 |
| Time per investigation | ~0.05-0.07 s |

State these as **"100% on our 11-fact human-verified gold set"**, not as general accuracy.

## Regressions caught by evaluation
1. iDRAC debug record labelled "warning" while the log says `Severity: Critical` - fixed by
   reading inline severity.
2. A wording change dropped retrieval recall to 0.909 (the CPU 2 critical record vanished
   because its matched line was only `Severity: Critical`) - fixed by identifying records by
   their `Description:`; regression test added.

## Real-TSR ingestion check
The raw bundle `TSR20260731220417_2YHVB33.pl.zip` (12.5 MB compressed, 27.8 MB uncompressed, 48 entries,
3 nested zips) was run through the ingestion wrapper (`app/ingest.py`, Apurva's parser unchanged):
4,395 records produced in 4.8 s, **identical in content to Apurva's original output** for that TSR;
0 skipped files, 0 XML errors. Note: this TSR is one of the 11 development TSRs, so it validates the
ingestion path, not detection on unseen data. It also showed that **real TSRs exceed the upload
system's default 10 MB limit** (`MAX_FILE_SIZE_MB` must be raised).

## Unseen-output check of the AI suggestions (2YHVB33)
The suggestions for 2YHVB33 were never part of the review that shaped the guard rules. Of 2 suggestions, the guard removed 1 (cited evidence outside its finding); the remaining 1 (a possible resource-exhaustion cause for a burst of iDRAC service crashes) was judged consistent with its evidence by a human reviewer: 0 of 1 unsupported. This is a very small sample: it shows the guard and rules behave correctly on new output, not a reliable rate.

## Experiment: embeddings
See EXPERIMENTS.md: semantic-only 6/8 vs rules 8/8; 1 relevant of 21 new candidates, which
revealed a crash-dump gap now covered by a rule on 9 of 11 servers.

## LLM mode (local qwen2.5:3b, CPU laptop) vs rule-based - measured

| Metric | Rule-based | LLM only (run 1) | LLM + rule-based coverage check (run 2) |
|---|---|---|---|
| Summary recall (11 verified facts) | 1.0 | **0.636** | **1.0** |
| Model citation validity | 1.0 | 1.0 | 1.0 |
| Invalid citations removed | 0 | 0 | 0 |
| Fallbacks to rule-based | n/a | 0 | 0 |
| Findings written by the LLM / added by rule check | n/a | 6 / n/a | ~9 / **22** |
| Unsupported-claim rate (human-judged) | n/a | not reviewed | **0.75 (12 of 16)** |
| Understated severity (automated, corrected) | n/a | n/a | measured from the next run |
| Time per investigation | ~0.08 s | ~127 s | ~127 s (100-182 s) |

**Run 1:** the 3B model reported 1-2 findings per server and missed 4 of 11 verified facts
(chassis-open on 3CM7MP2; failed export job and both NIC link-down events on 3CLDMP2); everything it
cited was valid. **Run 2**, after adding the item-by-item coverage check: all 11 facts reported,
0 fallbacks, valid citations. 22 of the ~31 findings came from the rule check, i.e. the model mainly
contributes the narrative summary and its top finding - evidence for the production design in which
detection stays deterministic and the model explains each detected finding.

### Faithfulness review (run 2) - and the decision it forced
A person judged each of the 16 statements the model wrote (9 findings, 7 probable causes) against
their evidence, including how common and how old each signal was: **12 of 16 were not fully
supported**. Failure patterns: misstating prevalence ("seen on other servers" for events on 10% of
servers), invented duration ("persisted since" for a one-off event that recovered in 20 s), invented
links between events, dismissals ("not related to the current problem"), and generic causes that
missed a real correlation (link-down events seconds before CPU resets).

**Decision:** the model no longer writes findings. Findings come only from the rules (summary recall
1.0, valid citations). The model adds, per rule finding, one possible cause and one check, shown as
**"AI suggestion - not verified"**, after a deterministic guard removes any suggestion that makes a
prevalence, duration, currency or relatedness claim, uses a date not in its evidence, cites evidence
outside its finding, or states a cause as fact. Applied to the reviewed statements, the guard removes
5 of the 7 causes automatically; the 9 findings are no longer generated.

**Review standard for suggestions** (stated explicitly, because it differs from the standard for
facts): a suggestion passes if it is consistent with the evidence and free of invented facts; a
plausible but unproven cause is acceptable because it is labelled as unverified. Facts keep the
strict standard - and in this mode all facts come from the rules.

| Suggestions mode (run 3) | Result |
|---|---|
| Summary recall (11 verified facts) | **1.0** (findings are the rule findings) |
| Fallbacks / invalid citations | 0 / 0 |
| Suggestions received / kept by guard / removed by guard | 31 / 28 / 3 (2 duration, 1 relatedness) |
| Human review of the 28 kept: inconsistent or inventing facts | **7 of 28 (0.25)** |
| Time per investigation | ~76 s (60-90 s) |

Of the 7 rejected suggestions, 6 were on background signals present on 90-100% of servers (per-server
causes for fleet-wide messages), and several reused one pasted check ("verify connectivity to the
network share") across unrelated findings. Two rules were added: suggestions only for server-specific
findings, and removal of a check copied across findings about different events. Applied to the same
human judgements: **0 of 12 kept suggestions unsupported**.

**Caution:** both rules were derived from this review set, so 0/12 is an in-sample result. The
independent check is the review of suggestions for a real TSR not used in development (pending).

### Progression of the LLM's role (all measured on the same 11-fact gold set)
| Design | Summary recall | Unsupported statements (human-judged) |
|---|---|---|
| LLM writes findings alone | 0.636 | not reviewed |
| LLM findings + rule coverage check | 1.0 | 12 of 16 (0.75) |
| Rule findings + guarded AI suggestions | 1.0 | 7 of 28 (0.25) |
| + server-specific only + copied-check rule | 1.0 | 0 of 12 (in-sample) |

Retrieval recall is identical in both modes (same evidence selection). The faithfulness review
(`eval/review.py`) measures what citation validation cannot: whether a statement says what its
cited evidence says.
