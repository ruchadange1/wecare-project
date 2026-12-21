# Methodology

## 1. Input
Apurva's parser output: one JSON record ("chunk") per lifecycle-log event
(`curr_lclog.xml`, with severity, category, message id, timestamp, FQDD) and per
20 non-empty lines of text logs. The loader validates every record (required fields,
line range, unique id) and reports every rejection.

## 2. Evidence representation (`app/evidence.py`)
Raw chunks are turned into **evidence items**, each keeping exact excerpts and chunk ids:

| Kind | Source | Representation |
|---|---|---|
| `lifecycle_event` | curr_lclog.xml | Grouped by (message id, component); "previous entry repeated N times" (LOG007) folded into the event it repeats |
| `sel_record` | CurrentMBSEL.txt | Individual hardware-log records parsed out of text chunks, grouped by description; SEL severity 4 = critical |
| `log_line` | other text logs | Error-like lines (fail, error, critical, timeout...) with 2 lines of context, grouped by their `Description:` when present; stated severity used if the log gives one |
| `crash_dump` | iDRAC state/debug | iDRAC service core-dump files grouped by service; dates from the listing (explicit year preferred) |

## 3. Evidence selection - the retrieval step (`app/selection.py`)
There is no user question, so selection is driven by the data itself:
1. **Routine events removed** (successful logins, log exports, SupportAssist collection steps,
   patrol reads...). The list was built by reading these messages across all 11 TSRs.
2. **Informational events kept only if notable** (reset, unable, failed, lost, cleared) - e.g.
   "System CPU Resetting" is logged as Informational but matters.
3. **Ranking**: severity weight + log(occurrences) - penalty for signals common across the fleet.
4. **Recoveries** ("input power restored") kept only as context for a selected problem area.
5. Cap of `MAX_EVIDENCE_ITEMS` (30).

Embeddings were evaluated as an alternative and not adopted (see EXPERIMENTS.md).

## 4. Investigation (`app/investigation.py`)
- **Current vs historical**: last occurrence more than 180 days before the TSR collection
  date (taken from the TSR file name) = historical.
- **This server vs fleet-wide**: signal present on >=80% of the other servers = background.
  Only applied when at least 5 other servers exist (otherwise there is nothing to compare).
- **Overall severity** = highest severity of current findings; historical severity is reported separately.
- **Timeline, affected components, recency, scope** are computed in code from verified evidence.

## 5. Summary generation (`app/summarizer.py`)
- **Rule-based (default)**: one finding per (area, current/historical, scope, evidence type) so
  unrelated signals are never merged; plain-language titles from the evidence text; standard
  next step per area; historical findings get "confirm it was resolved". It never states causes.
- **LLM (chosen: local `qwen2.5:3b` via Ollama, see LOCAL_LLM.md)**: providers `ollama` (in use),
  `anthropic` and `openai_compatible` (available if a different deployment is approved later).
  With Ollama the JSON schema is enforced during generation.
  The model receives only the selected evidence (~2.5k-4.5k tokens, ~120x less than the raw TSR),
  with IPs/accounts/e-mails replaced by placeholders, and must answer in a fixed JSON contract
  citing evidence keys. Invalid output gets one retry with feedback; if the LLM is unavailable the
  rule-based summary is used and labelled as such.

### LLM role: AI suggestions (default, `LLM_ROLE=suggestions`)
Chosen after the faithfulness review (12 of 16 model-written statements unsupported). Findings,
severity, recency, scope, timeline and next steps come from the rules. The model receives the rule
findings with their evidence and returns, per finding, one possible cause and one check. A guard
(`app/suggestions.py`) removes suggestions that claim prevalence, duration, currency or relatedness,
contain dates not in the evidence, cite evidence outside their finding, or state a cause as fact
(causes must be phrased as possibilities). Kept suggestions are shown as "AI suggestion - not
verified". If the model fails, the rule-based summary is complete on its own.
Two further rules from the run-3 review: suggestions are requested only for server-specific findings
(background signals seen on 80%+ of servers get none), and a check copied verbatim across findings about
different events is removed everywhere (one event recorded in two files keeps the first copy).

### Earlier hybrid (`LLM_ROLE=full`, kept for the record): coverage guarantee
A small local model tends to report only the most important problem. After the LLM answers,
every selected evidence item it did not cite is passed to the rule engine, and the resulting
findings are added (`source: "rules"`), with a sentence appended to the executive summary and a
limitation noting how many were added. So the LLM supplies interpretation (summary, causes,
next steps) and the rules guarantee nothing important is dropped.

### Severity lock and unclassified events
- An LLM finding's severity is set by its evidence: overstatement is capped by the validator, and
  understatement is raised to the evidence level (reported in `citation_validation.severity_raised_to_evidence`).
- Informational events that are neither known-routine nor notable are not silently dropped: they
  are listed in `unclassified_events` with a limitation line, so a new event type is visible for
  review (3 such types across the 11 TSRs, all benign).

## 6. Citation validation (`app/citations.py`)
For every cited key: (1) it is one the summarizer was given, (2) each chunk exists, (3) belongs
to the requested service tag and (4) TSR, (5) contains the exact excerpt. Invalid citations are
removed; findings left without valid evidence are dropped; text mentioning unknown keys is
rejected; a finding's severity cannot exceed its evidence. Only verified references are returned.

## 7. Limitations
- Rule-based mode describes evidence; it does not explain causes.
- Routine-event list and keyword vocabulary were derived from 11 TSRs of one hardware family;
  new firmware or new message types may need additions.
- SEL times carry no timezone; cross-source ordering is approximate within hours.
- Fleet comparison depends on which servers are loaded; it changes as TSRs are added.
- The parser covers .txt/.log/.xml; JSON and nested archives inside a TSR are not parsed.
- Gold set: 11 facts on 5 servers - evidence that the pipeline works on these cases, not a
  general accuracy figure.
