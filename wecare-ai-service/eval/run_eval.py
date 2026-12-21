"""Gold-set evaluation: measures the investigation pipeline instead of claiming it works.

Run from the wecare-ai-service folder:
    python -m eval.run_eval                         # uses LLM_PROVIDER from .env
    python -m eval.run_eval --provider extractive   # force the rule-based baseline

For every gold fact it reports:
  selected   - was the fact among the evidence handed to the summarizer? (retrieval recall)
  rank       - its position in that evidence list (1 = most important)
  cited      - did the final summary cite it?                            (summary recall)
  severity   - does the evidence severity match the expected severity?
  historical - is the fact correctly marked old/recent (when the gold set says so)?
Results are written to eval/results/ so runs can be compared over time.
"""
import argparse
import json
import tempfile
import time
from datetime import datetime
from pathlib import Path

from app import config
from app.evidence import days_before, tsr_collected_at
from app.investigation import InvestigationEngine
from app.load_chunks import load_chunks
from app.selection import select_evidence

EVAL_DIR = Path(__file__).resolve().parent
GOLD_FILE = EVAL_DIR / "gold_set.json"
RESULTS_DIR = EVAL_DIR / "results"


def evaluate(engine: InvestigationEngine, gold: dict, only=None, keep_results=None) -> dict:
    threshold = gold.get("historical_threshold_days", 180)
    rows, cases = [], []
    for case in gold["cases"]:
        tag = case["service_tag"]
        if only and tag not in only:
            continue
        tsr = engine.resolve_tsr(tag, None)
        selection = select_evidence(engine.store.chunks_for(tag, tsr), engine.baseline)
        started = time.perf_counter()
        result = engine.investigate(tag, save=False)
        seconds = round(time.perf_counter() - started, 2)
        if keep_results is not None:
            keep_results.append(result)
        cited = {e["key"] for e in result["evidence"]}
        collected = tsr_collected_at(tsr)

        for fact in case["facts"]:
            match = next((i for i in selection.selected if fact["match_text"] in i.text
                          and i.source_file.endswith(fact["expected_source_file"])), None)
            row = {"case": tag, "fact": fact["id"], "verified": fact["verified"],
                   "selected": match is not None,
                   "rank": selection.selected.index(match) + 1 if match else None,
                   "of": len(selection.selected),
                   "cited": bool(match and match.key in cited),
                   "severity_ok": bool(match and match.severity == fact["expected_severity"]),
                   "historical_ok": None}
            if match and fact["expect_historical"] is not None:
                age = days_before(collected, match.last_seen)
                row["historical_ok"] = age is not None and (age > threshold) == fact["expect_historical"]
            rows.append(row)

        cv = result["citation_validation"]
        cases.append({"case": tag, "status": result["status"], "findings": len(result["findings"]),
                      "evidence_sent": result["method"]["evidence_items_sent"],
                      "model_citation_validity": cv["model_citation_validity"],
                      "invalid_keys": len(cv["invalid_keys_removed"]),
                      "dropped_items": len(cv["items_dropped_for_no_valid_evidence"]),
                      "severity_raised": len(cv.get("severity_raised_to_evidence", [])),
                      "suggestions": result["method"].get("ai_suggestions") or {},
                      "llm_error": result["method"]["llm_error"],
                      "llm_attempts": result["method"].get("llm_attempts", 0),
                      "added_by_rule_check": result["method"].get("findings_added_by_rule_check", 0),
                      "generated_by": result["method"]["summary_generated_by"], "seconds": seconds})
    return {"rows": rows, "cases": cases}


def rate(rows, key):
    values = [r[key] for r in rows if r[key] is not None]
    return round(sum(values) / len(values), 3) if values else None


def summarize(report: dict) -> dict:
    out = {}
    for label, rows in (("all_facts", report["rows"]),
                        ("verified_facts_only", [r for r in report["rows"] if r["verified"]])):
        ranks = [r["rank"] for r in rows if r["rank"]]
        out[label] = {
            "facts": len(rows),
            "retrieval_recall": rate(rows, "selected"),
            "summary_recall": rate(rows, "cited"),
            "severity_accuracy": rate(rows, "severity_ok"),
            "historical_accuracy": rate(rows, "historical_ok"),
            "mean_rank": round(sum(ranks) / len(ranks), 1) if ranks else None,
        }
    out["avg_seconds_per_investigation"] = round(
        sum(c["seconds"] for c in report["cases"]) / max(len(report["cases"]), 1), 2)
    out["min_model_citation_validity"] = min(c["model_citation_validity"] for c in report["cases"])
    out["llm_fallbacks_to_rule_based"] = sum(1 for c in report["cases"] if c["llm_error"])
    out["invalid_citations_removed"] = sum(c["invalid_keys"] for c in report["cases"])
    out["items_dropped_unverifiable"] = sum(c["dropped_items"] for c in report["cases"])
    out["findings_added_by_rule_check"] = sum(c.get("added_by_rule_check", 0) for c in report["cases"])
    out["llm_severity_understated_and_corrected"] = sum(c.get("severity_raised", 0) for c in report["cases"])
    sug = [c.get("suggestions") or {} for c in report["cases"]]
    out["ai_suggestions_received"] = sum(x.get("received", 0) for x in sug)
    out["ai_suggestions_kept"] = sum(x.get("kept", 0) for x in sug)
    out["ai_suggestions_removed_by_guard"] = sum(len(x.get("removed", [])) for x in sug)
    return out


def print_report(report: dict, summary: dict) -> None:
    print(f"\nProvider: {config.LLM_PROVIDER}\n")
    print(f"{'fact':8} {'verified':8} {'selected':8} {'rank':7} {'cited':6} {'severity':8} historical")
    for r in report["rows"]:
        rank = f"{r['rank']}/{r['of']}" if r["rank"] else "-"
        hist = "-" if r["historical_ok"] is None else ("ok" if r["historical_ok"] else "WRONG")
        print(f"{r['fact']:8} {str(r['verified']):8} {str(r['selected']):8} {rank:7} "
              f"{str(r['cited']):6} {'ok' if r['severity_ok'] else 'WRONG':8} {hist}")
    print("\nPer investigation:")
    for c in report["cases"]:
        print(f"  {c['case']}: {c['status']}, findings={c['findings']}, evidence={c['evidence_sent']}, "
              f"model citation validity={c['model_citation_validity']}, {c['seconds']}s"
              + (f", attempts={c['llm_attempts']}" if c["llm_attempts"] else "")
              + (f", added by rule check={c['added_by_rule_check']}" if c.get("added_by_rule_check") else "")
              + (f", suggestions kept {c['suggestions'].get('kept', 0)}/{c['suggestions'].get('received', 0)}"
                 if c.get("suggestions") else "")
              + (f", LLM ERROR -> rule-based fallback: {c['llm_error'][:80]}" if c["llm_error"] else ""))
    print("\nSummary:")
    print(json.dumps(summary, indent=2))
    if summary["verified_facts_only"]["facts"] == 0:
        print("\nNOTE: no facts are verified yet - these numbers are provisional.")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", help="override LLM_PROVIDER for this run")
    parser.add_argument("--only", nargs="+", metavar="TAG", help="evaluate only these service tags")
    parser.add_argument("--review", action="store_true",
                        help="also write a faithfulness review file (eval/results/review_*.json)")
    args = parser.parse_args()
    if args.provider:
        config.LLM_PROVIDER = args.provider

    gold = json.loads(GOLD_FILE.read_text(encoding="utf-8"))
    store, _ = load_chunks()
    engine = InvestigationEngine(store, summaries_dir=tempfile.mkdtemp())
    kept = [] if args.review else None
    report = evaluate(engine, gold, only=args.only, keep_results=kept)
    if not report["rows"]:
        raise SystemExit("No gold cases matched --only")
    summary = summarize(report)
    print_report(report, summary)
    if args.review:
        from eval.review import write_review_file
        print(f"Faithfulness review file: {write_review_file(kept, RESULTS_DIR)}")

    RESULTS_DIR.mkdir(exist_ok=True)
    out = RESULTS_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_{config.LLM_PROVIDER}.json"
    out.write_text(json.dumps({"summary": summary, **report}, indent=2), encoding="utf-8")
    print(f"\nSaved: {out}")


if __name__ == "__main__":
    main()
