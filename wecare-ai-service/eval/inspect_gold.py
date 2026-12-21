"""Retrieval evaluation against the gold set.

Measures whether rule-based evidence selection and semantic retrieval
find the facts that a human expert has verified in the TSR data.

Metrics reported per case and in aggregate:
  selected  - fact's match_text found in a selected evidence item (retrieval recall)
  cited     - fact's key appears in the final investigation evidence list
  severity  - evidence severity matches expected_severity
  recency   - historical/current label matches expect_historical

Precision, Recall and F1 are computed at the retrieval (selection) level only —
LLM narrative quality cannot be measured without a human judge.

Usage (from the wecare-ai-service folder):
    python -m eval.inspect_gold                    # uses WECARE_SEMANTIC_RETRIEVAL from .env
    python -m eval.inspect_gold --no-semantic      # rule-based only
    python -m eval.inspect_gold --semantic-only    # semantic only (skips rules score)
    python -m eval.inspect_gold --tag 3CLDMP2      # single case

Gold set field: cases[n].facts (not verified_facts).
Only facts where verified=true are included in metrics.
"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config
from app.evidence import FleetBaseline, build_evidence, tsr_collected_at
from app.investigation import InvestigationEngine
from app.load_chunks import load_chunks
from app.selection import select_evidence

EVAL_DIR = Path(__file__).resolve().parent
GOLD_FILE = EVAL_DIR / "gold_set.json"
RESULTS_DIR = EVAL_DIR / "results"


# ─────────────────────────────────────────────────────────────────────────────
def _fact_in_selection(fact: dict, selected) -> bool:
    """True if the fact's match_text appears in any selected evidence item."""
    text = fact.get("match_text", "").lower()
    if not text:
        return False
    return any(text in item.text.lower() for item in selected)


def _fact_in_evidence(fact: dict, evidence: list) -> bool:
    """True if the fact's match_text appears in the final cited evidence."""
    text = fact.get("match_text", "").lower()
    if not text:
        return False
    return any(text in e.get("message", "").lower() for e in evidence)


def _severity_ok(fact: dict, selected) -> bool:
    text = fact.get("match_text", "").lower()
    expected = (fact.get("expected_severity") or "").lower()
    if not expected:
        return True  # not checked
    for item in selected:
        if text in item.text.lower():
            # SEL severity 4 -> critical, warning -> warning
            actual = item.severity.lower() if item.severity else ""
            # allow info==informational
            if actual in ("info", "informational"):
                actual = "informational"
            if expected in ("info", "informational"):
                expected = "informational"
            return actual == expected
    return False


def _recency_ok(fact: dict, selected, collected) -> bool:
    from app.evidence import days_before
    from app.summarizer import recency_of
    text = fact.get("match_text", "").lower()
    expect_hist = fact.get("expect_historical")
    if expect_hist is None:
        return True  # not checked
    for item in selected:
        if text in item.text.lower():
            recency = recency_of(days_before(collected, item.last_seen))
            is_hist = recency == "historical"
            return is_hist == expect_hist
    return False


# ─────────────────────────────────────────────────────────────────────────────
def evaluate_case(engine: InvestigationEngine, case: dict, semantic: bool) -> dict:
    tag = case["service_tag"]
    facts = [f for f in case.get("facts", []) if f.get("verified")]
    if not facts:
        return {"service_tag": tag, "skipped": True, "reason": "no verified facts"}

    tsr = engine.resolve_tsr(tag, None)
    chunks = engine.store.chunks_for(tag, tsr)
    collected = tsr_collected_at(tsr)
    baseline = engine.baseline

    t0 = time.perf_counter()
    selection = select_evidence(chunks, baseline)
    semantic_status = "disabled"

    if semantic:
        from app.selection import add_semantic_hits
        notes: list = []
        hits = engine._retrieve_semantic(tag, tsr, notes)
        semantic_status = engine._semantic_status
        if semantic_status == "unavailable":
            # Fail hybrid evaluation if semantic retrieval failed.
            return {
                "service_tag": tag,
                "skipped": True,
                "reason": f"semantic retrieval failed: {notes[-1] if notes else 'unknown'}",
            }
        # Also reject if the budget was zero — no search actually ran.
        if semantic_status != "used":
            return {
                "service_tag": tag,
                "skipped": True,
                "reason": (
                    f"semantic retrieval did not run (status={semantic_status!r}). "
                    "Hybrid evaluation requires semantic_used=true for every case."
                ),
            }
        if hits:
            engine._semantic_chunks_added = add_semantic_hits(
                selection, chunks, [h["chunk_id"] for h in hits]
            )

    elapsed = round(time.perf_counter() - t0, 3)

    rows = []
    for fact in facts:
        sel_hit = _fact_in_selection(fact, selection.selected)
        sev_ok = _severity_ok(fact, selection.selected) if sel_hit else False
        rec_ok = _recency_ok(fact, selection.selected, collected) if sel_hit else False
        rows.append({
            "fact_id": fact["id"],
            "description": fact["description"][:60],
            "selected": sel_hit,
            "severity_ok": sev_ok,
            "recency_ok": rec_ok,
        })

    tp = sum(1 for r in rows if r["selected"])
    fn = len(rows) - tp
    # Issue 5: never assume FP=0. The gold set only labels positive facts (recall targets).
    # Precision and F1 cannot be computed without labelled negatives.
    # Report them as None (unavailable) rather than a spuriously perfect 1.0.
    recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0

    return {
        "service_tag": tag,
        "purpose": case.get("purpose", ""),
        "tsr": tsr,
        "facts_total": len(rows),
        "facts_selected": tp,
        "precision": None,          # unavailable: gold set has no labelled negatives
        "recall": round(recall, 3),
        "f1": None,                 # unavailable: requires precision
        "retrieval_seconds": elapsed,
        "semantic_used": semantic and semantic_status == "used",
        "semantic_chunks_added": getattr(engine, "_semantic_chunks_added", 0),
        "rows": rows,
        "skipped": False,
    }


# ─────────────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="WeCare retrieval evaluation")
    parser.add_argument("--no-semantic", action="store_true",
                        help="Disable semantic retrieval (rules only)")
    parser.add_argument("--semantic-only", action="store_true",
                        help="Force semantic retrieval on (overrides .env)")
    parser.add_argument("--tag", default=None, help="Evaluate one service tag only")
    parser.add_argument("--json", action="store_true", help="Output JSON instead of text")
    args = parser.parse_args()

    gold = json.loads(GOLD_FILE.read_text(encoding="utf-8"))
    cases = gold["cases"]
    if args.tag:
        cases = [c for c in cases if c["service_tag"] == args.tag]
        if not cases:
            print(f"Tag {args.tag!r} not found in gold set.", file=sys.stderr)
            sys.exit(1)

    store, _ = load_chunks(config.CHUNKS_FILE)
    engine = InvestigationEngine(store, summaries_dir=Path(RESULTS_DIR / "tmp"))
    engine._semantic_status = "disabled"
    engine._semantic_chunks_added = 0

    semantic = not args.no_semantic
    if args.semantic_only:
        semantic = True
    # Override config flag for this run
    import app.config as cfg_mod
    original = cfg_mod.SEMANTIC_RETRIEVAL
    cfg_mod.SEMANTIC_RETRIEVAL = semantic

    print(f"\nWeCare retrieval evaluation  —  gold set v{gold.get('version')}")
    print(f"Mode: {'semantic+rules' if semantic else 'rules only'}  |  "
          f"Cases: {len(cases)}  |  Chunks: {len(store)}\n")

    results = []
    for case in cases:
        tag = case["service_tag"]
        if tag not in {d["service_tag"] for d in store.datasets()}:
            print(f"  {tag:12s}  SKIP — not in loaded store")
            results.append({"service_tag": tag, "skipped": True, "reason": "not in store"})
            continue
        r = evaluate_case(engine, case, semantic)
        results.append(r)
        if r.get("skipped"):
            print(f"  {tag:12s}  SKIP — {r.get('reason')}")
            continue
        status = "✓" if r["recall"] >= 1.0 else ("~" if r["recall"] > 0 else "✗")
        sem_note = f"  +{r['semantic_chunks_added']} semantic" if r.get("semantic_used") else ""
        # precision/f1 are None (unavailable) — only recall is reported
        print(f"  {status} {tag:12s}  "
              f"recall={r['recall']:.2f}  precision=N/A  f1=N/A  "
              f"selected={r['facts_selected']}/{r['facts_total']}  "
              f"{r['retrieval_seconds']:.3f}s{sem_note}")
        for row in r["rows"]:
            check = "✓" if row["selected"] else "✗"
            sev = " sev_ok" if row.get("severity_ok") else (" sev_FAIL" if row["selected"] else "")
            rec = " rec_ok" if row.get("recency_ok") else (" rec_FAIL" if row["selected"] else "")
            print(f"      {check} {row['fact_id']:8s}  {row['description']}{sev}{rec}")

    # Aggregate
    active = [r for r in results if not r.get("skipped")]
    skipped = [r for r in results if r.get("skipped")]
    if skipped and semantic:
        print(f"\n  WARNING: {len(skipped)} case(s) skipped in hybrid mode — "
              f"semantic did not run for every case.")
    if active:
        total_facts = sum(r["facts_total"] for r in active)
        total_selected = sum(r["facts_selected"] for r in active)
        agg_recall = total_selected / total_facts if total_facts else 0.0
        agg_time = sum(r["retrieval_seconds"] for r in active)
        print(f"\n{'─' * 60}")
        print(f"Aggregate  recall={agg_recall:.3f}  facts={total_selected}/{total_facts}  total_time={agg_time:.2f}s")
        print(f"Precision: UNAVAILABLE — gold set has no labelled negatives (non-facts).")
        print(f"F1:        UNAVAILABLE — requires precision.")
        print(f"\nTo compute precision and F1, label non-facts in eval/gold_set.json.")
    else:
        # Issue 5: exit nonzero if no evaluation cases were evaluated
        print("No evaluable cases. Check store contents.", file=sys.stderr)
        cfg_mod.SEMANTIC_RETRIEVAL = original
        sys.exit(1)

    cfg_mod.SEMANTIC_RETRIEVAL = original

    if args.json:
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        out = RESULTS_DIR / "last_eval.json"
        out.write_text(json.dumps({"mode": "semantic+rules" if semantic else "rules",
                                   "results": results}, indent=2), encoding="utf-8")
        print(f"\nResults written to {out}")


if __name__ == "__main__":
    main()
