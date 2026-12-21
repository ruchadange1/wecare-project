"""Quick inspection: how many gold-set cases have loaded data."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

gold = json.loads(Path("eval/gold_set.json").read_text())
cases = gold["cases"]
print(f"Gold set version: {gold.get('version')}")
print(f"Cases: {len(cases)}")
for c in cases:
    facts = c.get("verified_facts", [])
    print(f"  {c['service_tag']:12s}  facts={len(facts):2d}  tsr={c.get('source_tsr','')[:45]}")

from app.load_chunks import load_chunks
from app import config
store, report = load_chunks(config.CHUNKS_FILE)
print(f"\nChunks loaded: {len(store)}  TSRs: {len(store.datasets())}")
tags = {d["service_tag"] for d in store.datasets()}
gold_tags = {c["service_tag"] for c in cases}
available = gold_tags & tags
print(f"Gold tags in store: {available if available else 'NONE — evaluation requires real TSR data'}")
