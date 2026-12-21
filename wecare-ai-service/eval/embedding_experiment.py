"""Embeddings experiment: does semantic search add evidence that keyword rules miss?

Run from the wecare-ai-service folder:
    python -m eval.embedding_experiment                  # build index, run both tests
    python -m eval.embedding_experiment --score FILE     # after you judge the candidates

Test A - semantic-only recall on the verified gold facts that live in text files.
         (Keyword + structured selection already finds all of them: 1.0.)
Test B - "new" candidates: chunks semantic search ranks highly for an investigation
         topic, which keyword rules would never surface. You judge each one; the
         share judged relevant is the precision of what embeddings ADD.

Decision rule (agreed before seeing results, so we cannot move the goalposts):
    keep embeddings only if Test B finds at least one relevant chunk that the
    current pipeline misses on these servers.
"""
import argparse
import json
import time
from datetime import datetime
from pathlib import Path

from app.evidence import CORE_DUMP_RE, LOG_LINE_RE, SEL_RECORD_RE
from app.load_chunks import load_chunks
from app.semantic import (INVESTIGATION_TOPICS, SemanticIndex, SentenceTransformerEmbedder,
                          is_embeddable)

EVAL_DIR = Path(__file__).resolve().parent
RESULTS_DIR = EVAL_DIR / "results"
TOP_K_RECALL = 5      # Test A: a fact counts as found if it is in a topic's top 5
TOP_K_CANDIDATES = 3  # Test B: top 3 per topic, before removing already-covered chunks


def keyword_covered(chunk) -> bool:
    """Would the current keyword/structured rules look at this chunk at all?"""
    if chunk.file.endswith("CurrentMBSEL.txt"):
        return any(m.group("sev") in ("3", "4") for m in SEL_RECORD_RE.finditer(chunk.content))
    return bool(LOG_LINE_RE.search(chunk.content) or CORE_DUMP_RE.search(chunk.content))


def run(index: SemanticIndex, store, gold: dict) -> dict:
    report = {"test_a": [], "test_b": [], "timing": {}}
    query_times = []
    for case in gold["cases"]:
        tag = case["service_tag"]
        tsr = store.tsrs_for(tag)[-1]
        hits_by_topic = {}
        for topic, query in INVESTIGATION_TOPICS.items():
            t = time.perf_counter()
            hits_by_topic[topic] = index.search(tag, tsr, query, k=max(TOP_K_RECALL, TOP_K_CANDIDATES))
            query_times.append(time.perf_counter() - t)

        # Test A
        for fact in case["facts"]:
            chunk = store.get(fact["verify_chunk_id"])
            if chunk is None or not is_embeddable(chunk) or not fact["verified"]:
                continue
            found_by = [topic for topic, hits in hits_by_topic.items()
                        if fact["verify_chunk_id"] in [h["chunk_id"] for h in hits[:TOP_K_RECALL]]]
            report["test_a"].append({"fact": fact["id"], "found_by_semantic": bool(found_by),
                                     "topics": found_by})

        # Test B
        candidates = {}
        for topic, hits in hits_by_topic.items():
            for h in hits[:TOP_K_CANDIDATES]:
                chunk = store.get(h["chunk_id"])
                if keyword_covered(chunk):
                    continue
                entry = candidates.setdefault(h["chunk_id"], {
                    "service_tag": tag, "chunk_id": h["chunk_id"], "file": chunk.file,
                    "line_range": chunk.line_range, "topics": [], "best_score": 0.0,
                    "preview": [ln[:140] for ln in chunk.content.splitlines()[:8]],
                    "relevant": None})
                entry["topics"].append(topic)
                entry["best_score"] = max(entry["best_score"], h["score"])
        report["test_b"] += sorted(candidates.values(), key=lambda e: -e["best_score"])

    report["timing"] = {
        "index_build_seconds": index.build_seconds,
        "index_loaded_from_cache": index.loaded_from_cache,
        "embedded_chunks": len(index.chunk_ids),
        "avg_query_ms": round(1000 * sum(query_times) / max(len(query_times), 1), 1),
    }
    return report


def print_report(report: dict) -> None:
    a = report["test_a"]
    found = sum(r["found_by_semantic"] for r in a)
    print("\nTEST A - semantic-only recall on verified text-file gold facts")
    for r in a:
        print(f"  {r['fact']:8} {'found' if r['found_by_semantic'] else 'MISSED':7} {', '.join(r['topics'])}")
    print(f"  semantic-only recall: {found}/{len(a)}   (keyword + structured: {len(a)}/{len(a)})")

    print("\nTEST B - candidates keyword rules would never surface (judge these)")
    per_tag = {}
    for c in report["test_b"]:
        per_tag[c["service_tag"]] = per_tag.get(c["service_tag"], 0) + 1
    for tag, n in per_tag.items():
        print(f"  {tag}: {n} new candidate chunk(s)")
    print(f"  total: {len(report['test_b'])}")
    print("\nTiming:", json.dumps(report["timing"]))


def score(path: Path) -> None:
    report = json.loads(path.read_text(encoding="utf-8"))
    judged = [c for c in report["test_b"] if c["relevant"] is not None]
    relevant = [c for c in judged if c["relevant"] is True]
    print(f"Judged {len(judged)}/{len(report['test_b'])} candidates; relevant: {len(relevant)}")
    if judged:
        print(f"Precision of what embeddings add: {len(relevant) / len(judged):.2f}")
    for c in relevant:
        print(f"  RELEVANT: {c['service_tag']} {c['chunk_id']} {c['file']} topics={c['topics']}")
    if len(judged) < len(report["test_b"]):
        print("Not all candidates judged yet.")
    elif relevant:
        print("Decision: embeddings found evidence the pipeline misses -> integrate them.")
    else:
        print("Decision: no relevant new evidence -> keep the simpler keyword + structured approach.")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--score", type=Path, help="candidates file you have judged")
    args = parser.parse_args()
    if args.score:
        score(args.score)
        return

    gold = json.loads((EVAL_DIR / "gold_set.json").read_text(encoding="utf-8"))
    store, _ = load_chunks()
    index = SemanticIndex(store, SentenceTransformerEmbedder()).build_or_load()
    report = run(index, store, gold)
    print_report(report)

    RESULTS_DIR.mkdir(exist_ok=True)
    out = RESULTS_DIR / f"embedding_candidates_{datetime.now():%Y%m%d_%H%M%S}.json"
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\nCandidates saved for judging: {out}")


if __name__ == "__main__":
    main()
