# Local LLM (Ollama) - setup and evaluation

**Decision:** the LLM runs locally with Ollama, so no diagnostic data leaves the laptop.
**Model:** `qwen2.5:3b` (about 1.9 GB; fits an 8 GB laptop; follows structured output well).
Alternative: `llama3.2:3b` (change `OLLAMA_MODEL`).

## Current role of the model
After measurement (run 1: model alone missed 4 of 11 facts; run 2 review: 12 of 16 model-written
statements unsupported), the model's role is **AI suggestions**: findings come from the rules, and the
model proposes a possible cause and a check per finding, filtered by a guard and labelled
"not verified". `LLM_ROLE=full` restores the earlier hybrid for comparison.

## How it fits (this is the RAG part)
1. **Retrieval:** the evidence selection picks the 15 most relevant evidence items from a TSR
   (15 is the smallest limit that keeps all 11 verified gold facts - measured).
2. **Augmentation:** those items (IPs/accounts replaced by placeholders) go into the prompt
   with strict rules: use only this evidence, cite keys, don't present old events as current.
3. **Generation:** the local model writes findings, probable causes and next steps as JSON.
   Ollama enforces the JSON schema while generating, so the output is always well-formed.
4. **Validation:** every citation is checked against the source data; invalid ones are removed;
   one retry with feedback; if the model fails, the rule-based summary is used and labelled.

## Settings (`.env`)
| Setting | Value | Why |
|---|---|---|
| `LLM_PROVIDER` | `ollama` | use the local model |
| `OLLAMA_MODEL` | `qwen2.5:3b` | model chosen above |
| `MAX_EVIDENCE_ITEMS` | `15` | shorter prompt = faster on CPU; no gold fact lost |
| `LLM_TIMEOUT_SECONDS` | `900` | CPU generation can take minutes |
| `OLLAMA_NUM_CTX` | `8192` (default) | prompt (~3.6k tokens) + answer must fit |
| `LLM_MAX_ATTEMPTS` | `2` (default) | one retry if citations are invalid |

## Measured speed (i5-1135G7, 8 GB RAM, no GPU)
69-151 s per investigation, about 2 minutes on average (5 gold servers); the first call is
slower while the model loads.

## Coverage check
The 3B model missed 4 of 11 verified facts on its own (it reports 1-2 findings per server).
Any evidence it does not cite is now added by the rule engine and marked "added by rule check".
Close other heavy apps. Ingestion still returns immediately; the dashboard shows
"Investigating automatically..." until the summary is ready.

## Evaluation
```
python -m eval.run_eval --provider ollama --only 4PK5MP2      # one server first (~3-5 min)
python -m eval.run_eval --provider ollama --review            # all 5 gold servers (~15-25 min)
python -m eval.review eval\results\review_XXXX.json           # after judging the review file
```
Compare with `python -m eval.run_eval --provider extractive`. Report: summary recall,
citation validity, invalid citations removed, fallbacks, time, and the human-judged
**unsupported-claim rate** (statements not backed by their cited evidence).

## Troubleshooting
| Symptom | Cause / fix |
|---|---|
| `LLM unreachable` | Ollama not running: start the Ollama app, or run `ollama serve` |
| `model ... not found` | run `ollama pull qwen2.5:3b` |
| Very slow / laptop freezes | close browser tabs; RAM is the limit |
| `timed out` | raise `LLM_TIMEOUT_SECONDS` (e.g. 1500) |
| Summary says "Rule-based analysis" | the LLM failed; `method.llm_error` says why |
