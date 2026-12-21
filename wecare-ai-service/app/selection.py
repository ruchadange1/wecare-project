"""Phase 3 - pick the evidence worth investigating, without any user question.

Rules are derived from the v2 data, not guessed:
  * ROUTINE_MESSAGE_IDS are lifecycle events that are high-volume and describe
    normal operation (verified by reading their messages across all 11 TSRs).
  * Severity alone is not enough: "System CPU Resetting" (SYS1003) is logged as
    Informational/Audit but matters, so NOTABLE_INFO_RE rescues such events.
  * Signals common to most servers in the fleet are ranked down.
"""
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from app import config
from app.evidence import EvidenceItem, FleetBaseline, build_evidence, log_scaled
from app.load_chunks import Chunk

ROUTINE_MESSAGE_IDS = {
    "USR0030": "successful login",
    "USR0032": "session logged off",
    "LOG007": "repeat marker (folded into previous event)",
    "LOG008": "lifecycle log export",
    "LOG009": "lifecycle log view/export",
    "LOG203": "lifecycle log archived",
    "SYS043": "configuration profile exported",
    "SYS057": "configuration profile export started",
    "SYS505": "telemetry metric definition updated",
    "CTL37": "patrol read started",
    "CTL38": "patrol read completed",
    "CTL129": "boot media information",
    "JCP027": "job created",
    "JCP036": "job deleted",
    "JCP037": "job completed",
    "USR107": "job queue operation by user",
}
ROUTINE_PREFIXES = ("SRV",)  # SupportAssist collection steps (the TSR being created)
# Info-level records that still deserve attention.
NOTABLE_INFO_RE = re.compile(r"reset|unable|failed|not supported|cleared|lost", re.IGNORECASE)
ROUTINE_SEL_RE = re.compile(r"unsupported event occurred|installing an operating system", re.IGNORECASE)

SEVERITY_WEIGHT = {"critical": 10.0, "warning": 5.0, "info": 1.0}


@dataclass
class SelectionResult:
    selected: List[EvidenceItem]
    considered: int
    excluded_routine: Dict[str, int] = field(default_factory=dict)
    dropped_low_priority: int = 0
    # Informational events that are neither known-routine nor notable. Never silently
    # dropped: reported so a new/unknown event type is visible for review.
    unclassified: List[EvidenceItem] = field(default_factory=list)

    def by_key(self) -> Dict[str, EvidenceItem]:
        return {item.key: item for item in self.selected}


def is_routine(item: EvidenceItem) -> bool:
    if item.kind == "lifecycle_event" and item.message_id:
        if item.message_id in ROUTINE_MESSAGE_IDS:
            return True
        if item.message_id.startswith(ROUTINE_PREFIXES) and not NOTABLE_INFO_RE.search(item.text):
            return True
    if item.kind == "sel_record" and ROUTINE_SEL_RE.search(item.text):
        return True
    return False


def score(item: EvidenceItem) -> float:
    value = SEVERITY_WEIGHT[item.severity] + 1.5 * log_scaled(item.occurrences)
    if item.severity == "info" and NOTABLE_INFO_RE.search(item.text):
        value += 3.0
    penalty = 4.0 if item.kind == "log_line" else 2.0
    return value - penalty * item.fleet_prevalence


def select_evidence(chunks: List[Chunk], baseline: FleetBaseline,
                    limit: int = config.MAX_EVIDENCE_ITEMS) -> SelectionResult:
    items = build_evidence(chunks)
    excluded = Counter()
    candidates, unclassified = [], []
    for item in items:
        item.fleet_prevalence = baseline.prevalence(item.signature)
        if is_routine(item):
            excluded[item.message_id or item.text[:40]] += item.occurrences
            continue
        if item.severity == "info" and not item.is_recovery and not NOTABLE_INFO_RE.search(item.text):
            unclassified.append(item)
            continue
        item.score = score(item)
        candidates.append(item)

    problems = sorted((i for i in candidates if not i.is_recovery), key=lambda i: -i.score)
    recoveries = sorted((i for i in candidates if i.is_recovery), key=lambda i: -i.score)

    # Recoveries are context ("PSU input restored"): keep only those in an area
    # where a problem was also selected, and give them at most a quarter of the budget.
    chosen = problems[: max(limit - limit // 4, 1)]
    areas = {i.dimension for i in chosen}
    context = [r for r in recoveries if r.dimension in areas][: limit - len(chosen)]
    selected = chosen + context

    selected.sort(key=lambda i: (-i.score, i.signature))
    for n, item in enumerate(selected, start=1):
        item.key = f"E{n:02d}"
    return SelectionResult(
        selected=selected,
        considered=len(items),
        excluded_routine=dict(excluded.most_common()),
        dropped_low_priority=len(candidates) - len(selected),
        unclassified=sorted(unclassified, key=lambda i: -i.occurrences),
    )


def _passthrough_item(chunk: Chunk) -> EvidenceItem:
    """Keep a retrieved chunk even when keyword grouping finds no log_line."""
    lines = [ln for ln in chunk.content.strip().splitlines() if ln.strip()]
    excerpt = "\n".join(lines[:4])[:400] or chunk.content[:200]
    return EvidenceItem(
        signature=f"sem:{chunk.chunk_id}",
        kind="log_line",
        source_file=chunk.file,
        text=excerpt,
        severity="info",
        dimension="other",
        component=None,
        message_id=None,
        occurrences=1,
        first_seen=chunk.timestamp,
        last_seen=chunk.timestamp,
        citations={chunk.chunk_id: excerpt},
    )


def add_semantic_hits(selection: SelectionResult, chunks: List[Chunk], hit_ids: List[str],
                      extra_slots: Optional[int] = None) -> int:
    """Append evidence built from embedding hits that the rules did not already keep.

    Re-keys E01.. after merge so citation IDs stay contiguous. Returns how many
    extra items were added (0 if every hit was already selected).
    """
    budget = config.SEMANTIC_MAX_CHUNKS if extra_slots is None else extra_slots
    if budget <= 0 or not hit_ids:
        return 0
    already = {cid for item in selection.selected for cid in item.citations}
    wanted = [cid for cid in hit_ids if cid not in already]
    if not wanted:
        return 0
    wanted_set = set(wanted)
    extra_chunks = [c for c in chunks if c.chunk_id in wanted_set]
    extras = build_evidence(extra_chunks)
    covered = {cid for item in extras for cid in item.citations}
    extras.extend(_passthrough_item(c) for c in extra_chunks if c.chunk_id not in covered)
    seen_sig = {item.signature for item in selection.selected}
    added = 0
    for item in extras:
        if item.signature in seen_sig:
            continue
        if not any(cid in wanted_set for cid in item.citations):
            continue
        selection.selected.append(item)
        seen_sig.add(item.signature)
        added += 1
        if added >= budget:
            break
    if added:
        for n, item in enumerate(selection.selected, start=1):
            item.key = f"E{n:02d}"
    return added
