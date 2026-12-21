"""Investigate any server(s) and write a faithfulness review file for its AI suggestions.
Used for servers outside the gold set (e.g. checking the suggestion rules on unseen output).

    python -m eval.review_server 2YHVB33                     (uses LLM_PROVIDER from .env)
    python -m eval.review_server 2YHVB33 --provider ollama
then judge the file and run:  python -m eval.review eval\\results\\review_XXXX.json
"""
import argparse
import tempfile

from app import config
from app.investigation import InvestigationEngine
from app.load_chunks import load_chunks
from eval.review import write_review_file
from eval.run_eval import RESULTS_DIR


def review_servers(engine, tags):
    results = []
    for tag in tags:
        r = engine.investigate(tag, save=False)
        results.append(r)
        s = r["method"].get("ai_suggestions") or {}
        print(f"{tag}: {r['method']['summary_generated_by']} | findings={len(r['findings'])} "
              f"| suggestions kept {s.get('kept', 0)}/{s.get('received', 0)} | "
              f"{r['method']['duration_seconds']}s" + (f" | LLM ERROR: {r['method']['llm_error']}" if r['method']['llm_error'] else ""))
        for reason in s.get("removed", []):
            print(f"   removed by guard: {reason}")
    return results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("tags", nargs="+")
    parser.add_argument("--provider")
    args = parser.parse_args()
    if args.provider:
        config.LLM_PROVIDER = args.provider
    store, _ = load_chunks(extra_dir=config.INGESTED_DIR)
    engine = InvestigationEngine(store, summaries_dir=tempfile.mkdtemp())
    results = review_servers(engine, [t.upper() for t in args.tags])
    path = write_review_file(results, RESULTS_DIR)
    print(f"Review file: {path}  ({sum(len(r['probable_causes']) for r in results)} suggestion(s) to judge)")


if __name__ == "__main__":
    main()
