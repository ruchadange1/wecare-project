"""Faithfulness review: is each generated statement supported by its cited evidence?

Citation validation proves the cited evidence EXISTS. It cannot prove the model's
sentence says what that evidence says (e.g. a wrong date or an invented cause).
That needs a human judgement, recorded here so it becomes a measured number.

1) python -m eval.run_eval --provider ollama --review      -> writes the file
2) open eval/results/review_*.json; for each item set "supported" to true/false
   (false if ANY part of the statement is not backed by the evidence shown)
3) python -m eval.review eval/results/review_XXXX.json     -> unsupported-claim rate
"""
import json
import sys
from datetime import datetime
from pathlib import Path


QUESTION_FACT = ("Is EVERYTHING in this statement supported by the evidence shown "
                 "(including how common and how old it is)?")
QUESTION_SUGGESTION = ("This is labelled 'AI suggestion - not verified'. Is it consistent with the evidence "
                       "(not contradicted by it) and free of invented facts (dates, counts, how common, how long, "
                       "events not shown)? A plausible but unproven cause is acceptable.")


def _evidence(by_key, keys):
    return [{"key": k, "message": by_key[k]["message"], "occurrences": by_key[k]["occurrences"],
             "first_seen": by_key[k]["first_seen"], "last_seen": by_key[k]["last_seen"],
             "seen_on_other_servers_pct": by_key[k].get("seen_on_other_servers_pct"),
             "last_seen_days_before_tsr_collection": by_key[k].get("last_seen_days_before_tsr_collection")}
            for k in keys if k in by_key]


def write_review_file(results, results_dir: Path) -> Path:
    items = []
    for r in results:
        by_key = {e["key"]: e for e in r["evidence"]}
        statements = [("finding", f["title"] + " - " + f["description"], f["evidence_keys"], QUESTION_FACT)
                      for f in r["findings"] if f.get("source") == "llm"]
        for c in r["probable_causes"]:
            if c.get("label"):  # suggestions mode
                text = f"{c['cause']} | Suggested check: {c.get('suggested_check', '')}"
                statements.append(("ai_suggestion", text, c["evidence_keys"], QUESTION_SUGGESTION))
            else:
                statements.append(("probable_cause", c["cause"], c["evidence_keys"], QUESTION_FACT))
        for kind, text, keys, question in statements:
            items.append({"service_tag": r["service_tag"], "kind": kind, "question": question,
                          "statement": text, "evidence": _evidence(by_key, keys),
                          "generated_by": r["method"]["summary_generated_by"], "supported": None})
    results_dir.mkdir(exist_ok=True)
    out = results_dir / f"review_{datetime.now():%Y%m%d_%H%M%S}.json"
    out.write_text(json.dumps(items, indent=2), encoding="utf-8")
    return out


def score(path: Path) -> dict:
    items = json.loads(Path(path).read_text(encoding="utf-8"))
    judged = [i for i in items if i["supported"] is not None]
    unsupported = [i for i in judged if i["supported"] is False]
    return {"statements": len(items), "judged": len(judged), "unsupported": len(unsupported),
            "unsupported_claim_rate": round(len(unsupported) / len(judged), 3) if judged else None}


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: python -m eval.review eval/results/review_XXXX.json")
    print(json.dumps(score(Path(sys.argv[1])), indent=2))
