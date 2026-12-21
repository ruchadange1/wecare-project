"""Phase 1 - load Apurva's normalized_chunks.jsonl and validate its schema.

The parser produces two record shapes (verified on the v2 data):
  * lifecycle-log events (curr_lclog.xml): 15 fields incl. severity, category,
    message_id, sequence, agent_id, fqdd, message_args
  * text/log/other-XML chunks: 8 fields (no event fields)

Invalid records are never silently dropped: every rejection is reported.
Run:  python -m app.load_chunks
"""
import json
import logging
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from app import config

logger = logging.getLogger(__name__)

REQUIRED_FIELDS = ("chunk_id", "service_tag", "source_tsr", "file", "content", "line_range")
EVENT_FIELDS = ("severity", "category", "message_id", "sequence")
LCLOG_SUFFIX = "curr_lclog.xml"


@dataclass(frozen=True)
class Chunk:
    chunk_id: str
    service_tag: str
    source_tsr: str
    file: str
    content: str
    line_start: int
    line_end: int
    ticket_id: Optional[str] = None
    timestamp: Optional[str] = None
    severity: Optional[str] = None
    category: Optional[str] = None
    message_id: Optional[str] = None
    sequence: Optional[int] = None
    agent_id: Optional[str] = None
    fqdd: Optional[str] = None
    message_args: tuple = ()

    @property
    def is_lifecycle_event(self) -> bool:
        return self.file.endswith(LCLOG_SUFFIX)

    @property
    def file_name(self) -> str:
        return self.file.rsplit("/", 1)[-1]

    @property
    def line_range(self) -> str:
        return f"{self.line_start}-{self.line_end}"


@dataclass
class ValidationReport:
    total_lines: int = 0
    valid: int = 0
    problems: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


class ChunkStore:
    """All valid chunks, indexed by chunk_id and by (service_tag, source_tsr)."""

    def __init__(self, chunks: List[Chunk]):
        self.by_id: Dict[str, Chunk] = {c.chunk_id: c for c in chunks}
        self._by_dataset: Dict[tuple, List[Chunk]] = defaultdict(list)
        for c in chunks:
            self._by_dataset[(c.service_tag, c.source_tsr)].append(c)

    def add(self, chunks: List[Chunk]) -> None:
        """Add chunks from a newly ingested TSR (ids must be new)."""
        for c in chunks:
            if c.chunk_id in self.by_id:
                raise ValueError(f"duplicate chunk_id {c.chunk_id}")
        for c in chunks:
            self.by_id[c.chunk_id] = c
            self._by_dataset[(c.service_tag, c.source_tsr)].append(c)

    def has_tsr(self, source_tsr: str) -> bool:
        return any(tsr == source_tsr for (_, tsr) in self._by_dataset)

    def remove_tsr(self, source_tsr: str) -> None:
        for key in [k for k in self._by_dataset if k[1] == source_tsr]:
            for c in self._by_dataset.pop(key):
                self.by_id.pop(c.chunk_id, None)

    def __len__(self) -> int:
        return len(self.by_id)

    def get(self, chunk_id: str) -> Optional[Chunk]:
        return self.by_id.get(chunk_id)

    def datasets(self) -> List[dict]:
        """One entry per uploaded TSR (a service tag can have several TSRs)."""
        out = []
        for (tag, tsr), chunks in sorted(self._by_dataset.items()):
            out.append({
                "service_tag": tag,
                "source_tsr": tsr,
                "chunks": len(chunks),
                "lifecycle_events": sum(c.is_lifecycle_event for c in chunks),
            })
        return out

    def tsrs_for(self, service_tag: str) -> List[str]:
        return sorted(tsr for (tag, tsr) in self._by_dataset if tag == service_tag)

    def chunks_for(self, service_tag: str, source_tsr: str) -> List[Chunk]:
        return self._by_dataset.get((service_tag, source_tsr), [])


def _parse_line_range(value) -> Optional[tuple]:
    try:
        start, end = (int(x) for x in str(value).split("-"))
    except (TypeError, ValueError):
        return None
    return (start, end) if 0 < start <= end else None


def _to_int(value) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _clean(value) -> Optional[str]:
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def parse_record(record: dict, line_no: int, report: ValidationReport) -> Optional[Chunk]:
    missing = [f for f in REQUIRED_FIELDS if not _clean(record.get(f))]
    if missing:
        report.problems.append(f"line {line_no}: missing required {missing}")
        return None

    line_range = _parse_line_range(record["line_range"])
    if line_range is None:
        report.problems.append(f"line {line_no}: bad line_range {record['line_range']!r}")
        return None

    is_event = str(record["file"]).endswith(LCLOG_SUFFIX)
    if is_event:
        missing_event = [f for f in EVENT_FIELDS if not _clean(record.get(f))]
        if missing_event:
            # Still usable as evidence, but selection quality drops - so warn.
            report.warnings.append(f"line {line_no}: lifecycle event missing {missing_event}")

    if record.get("ticket_id") and record["ticket_id"] != record["service_tag"]:
        report.warnings.append(f"line {line_no}: ticket_id differs from service_tag")

    args = record.get("message_args") or ()
    return Chunk(
        chunk_id=_clean(record["chunk_id"]),
        service_tag=_clean(record["service_tag"]),
        source_tsr=_clean(record["source_tsr"]),
        file=_clean(record["file"]),
        content=str(record["content"]),
        line_start=line_range[0],
        line_end=line_range[1],
        ticket_id=_clean(record.get("ticket_id")),
        timestamp=_clean(record.get("timestamp")),
        severity=_clean(record.get("severity")),
        category=_clean(record.get("category")),
        message_id=_clean(record.get("message_id")),
        sequence=_to_int(record.get("sequence")),
        agent_id=_clean(record.get("agent_id")),
        fqdd=_clean(record.get("fqdd")),
        message_args=tuple(str(a) for a in args) if isinstance(args, list) else (),
    )


def parse_lines(lines, report: ValidationReport, seen: set, label: str = "") -> List[Chunk]:
    """Validate JSON lines into Chunks. Every rejection is recorded in the report."""
    chunks: List[Chunk] = []
    for line_no, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        report.total_lines += 1
        where = f"{label}line {line_no}"
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            report.problems.append(f"{where}: invalid JSON ({exc.msg})")
            continue
        if not isinstance(record, dict):
            report.problems.append(f"{where}: record is not an object")
            continue
        chunk = parse_record(record, line_no, report)
        if chunk is None:
            continue
        if chunk.chunk_id in seen:
            report.problems.append(f"{where}: duplicate chunk_id {chunk.chunk_id}")
            continue
        seen.add(chunk.chunk_id)
        chunks.append(chunk)
    report.valid += len(chunks)
    return chunks


def load_chunks(path: Optional[Path] = None, extra_dir: Optional[Path] = None):
    """Return (ChunkStore, ValidationReport).

    Supports fresh installations: if the base chunks file does not exist the
    function returns an empty store so the first TSR can be ingested normally.
    Validation errors in existing data are still reported.

    Loads the base dataset plus every TSR ingested at runtime (extra_dir/*.jsonl),
    so ingested TSRs survive a restart.
    """
    path = Path(path or config.CHUNKS_FILE)
    report = ValidationReport()
    seen: set = set()

    if not path.exists():
        # Fresh installation: no base dataset yet.  This is not an error.
        logger.info("No base chunks file at %s — starting with an empty dataset.", path)
        chunks: List[Chunk] = []
    else:
        with open(path, "r", encoding="utf-8") as f:
            chunks = parse_lines(f, report, seen)

    if extra_dir is not None and Path(extra_dir).is_dir():
        ingested: List[Chunk] = []
        for extra in sorted(Path(extra_dir).glob("*.jsonl")):
            with open(extra, "r", encoding="utf-8") as f:
                ingested += parse_lines(f, report, seen, label=f"{extra.name} ")
        # A TSR re-ingested with force=True replaces its copy in the base dataset (no doubling).
        replaced = {c.source_tsr for c in ingested}
        chunks = [c for c in chunks if c.source_tsr not in replaced] + ingested
    logger.info("Loaded %d valid chunks (%d problems, %d warnings) from %s",
                report.valid, len(report.problems), len(report.warnings), path)
    return ChunkStore(chunks), report


def print_summary(store: ChunkStore, report: ValidationReport) -> None:
    events = [c for c in store.by_id.values() if c.is_lifecycle_event]
    print("=" * 56)
    print(f"Records read:       {report.total_lines}")
    print(f"Valid chunks:       {report.valid}")
    print(f"Problems:           {len(report.problems)}")
    print(f"Warnings:           {len(report.warnings)}")
    print(f"Lifecycle events:   {len(events)}")
    print(f"Other chunks:       {report.valid - len(events)}")
    print(f"Datasets (TSRs):    {len(store.datasets())}")
    print("=" * 56)
    for d in store.datasets():
        print(f"  {d['service_tag']}  {d['source_tsr']}  chunks={d['chunks']}")
    print("Lifecycle severity:", dict(Counter(c.severity for c in events)))
    for p in report.problems[:10]:
        print("  PROBLEM:", p)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print_summary(*load_chunks())
