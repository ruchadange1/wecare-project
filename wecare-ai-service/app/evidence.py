"""Phase 2 - turn raw chunks into evidence items.

Why not hand raw chunks to the LLM? One TSR has 1,500-6,200 chunks, and 99% of
lifecycle events are routine audit entries (logins, LOG007 repeat markers).
An evidence item groups identical events so the LLM sees "NIC.Integrated.1-3
link down x22, first ... last ..." instead of 22 near-identical rows - while
still keeping the exact chunk_ids and excerpts needed for citations.

Three evidence kinds, each derived from data actually present in v2:
  lifecycle_event  - curr_lclog.xml events grouped by (message_id, fqdd),
                     with LOG007 "repeated N times" folded into the previous event
  sel_record       - CurrentMBSEL.txt records parsed out of 20-line text chunks,
                     grouped by description
  log_line         - error-like lines in other text logs, grouped by template
"""
import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional

from app.load_chunks import Chunk, ChunkStore

MAX_CITED_CHUNKS = 4  # representative chunk_ids kept per evidence item
MAX_VARIANTS = 3      # extra distinct messages shown per group (e.g. other users/IPs)
CONTEXT_LINES = 2     # lines kept before/after an error-like log line

# SEL numeric severity -> label. Inferred from the data: every "4" record
# describes a failure (redundancy lost, critical temperature, watchdog reset),
# every "2" record describes a normal/restored state.
SEL_SEVERITY = {"4": "critical", "3": "warning", "2": "info", "1": "info"}

SEL_RECORD_RE = re.compile(
    r"Record\s*:\s*(?P<num>\d+)\s*\n"
    r"Date/Time\s*:\s*(?P<dt>[^\n]+)\n"
    r"Severity\s*:\s*(?P<sev>\S+)\s*\n"
    r"Description\s*:\s*(?P<desc>[^\n]+)"
)

# Error-like vocabulary for unstructured text logs. Kept narrow on purpose:
# a broad pattern matched process names ("watchdogd") and mount options.
LOG_LINE_RE = re.compile(
    r"\b(fail(?:ed|ure|s)?|errors?(?!=)|critical|timed out|timeout|panic|oops|"
    r"unable to|fault(?:y|ed)?|degraded|link (?:is )?down|not responding|abort(?:ed)?)\b",
    re.IGNORECASE,
)
LOG_SOURCE_EXCLUDE = ("CurrentMBSEL.txt",)
LOG_EXCLUDE_LINE_RE = re.compile(r"\bwatchdogd\b|type vfat|allow_utime")

DIMENSION_RULES = [
    ("power", r"\bpsu\b|power suppl|input power|redundan|voltage"),
    ("thermal", r"temperature|thermal|\bfan\b"),
    ("network", r"\bnic\b|network link|link is (down|started)|\bport \d"),
    ("storage", r"raid|\bdisk\b|drive|controller|perc|patrol read|smart|ahci"),
    ("cpu_reset", r"cpu.*reset|watchdog|resetting|\breboot"),
    ("chassis", r"chassis|intrusion|led panel"),
    ("authentication", r"log ?in|logged|session|will be blocked|credential"),
    ("management", r"redfish|event service|i2c|idrac|mctpd|configuration profile|\bjob\b|supportassist|export"),
]

# iDRAC service crash dumps, listed in iDRACStateInfo.txt / iDRACDebug.txt, e.g.
#   "... 3414235 Dec 19  2024 core.6.10.03.30.20.fcgi-rfsql.19955.gz"
#   "3561\t Feb 21 19:42\tcore.7.00.02.00.174.metric-engine.6553.gz"
# Found on 9 of 11 servers; missed by keyword rules (no error words on the line).
CORE_DUMP_RE = re.compile(
    r"(?:(?P<mon>[A-Z][a-z]{2})\s+(?P<day>\d{1,2})\s+(?P<yt>\d{4}|\d{1,2}:\d{2})\s+)?"
    r"(?P<file>core\.(?:(?P<ver>\d+(?:\.\d+)+)\.)?(?P<proc>[A-Za-z][\w-]*)\.\d+\.gz)"
)

# Some text logs (e.g. iDRACDebug.txt) state the record's severity next to it.
INLINE_SEVERITY_RE = re.compile(r"Severity:\s*(Critical|Warning|Informational|Info)\b", re.IGNORECASE)

DESCRIPTION_RE = re.compile(r"Description:[^\n]+")

RECOVERY_RE = re.compile(
    r"restored|are redundant|operating normally|within range|is started|operating correctly|is closed",
    re.IGNORECASE,
)


@dataclass
class EvidenceItem:
    signature: str            # stable identity, e.g. "lc:NIC100:NIC.Integrated.1-3"
    kind: str                 # lifecycle_event | sel_record | log_line
    source_file: str
    text: str                 # representative message (exact text from the data)
    severity: str             # critical | warning | info
    dimension: str
    component: Optional[str]
    message_id: Optional[str]
    occurrences: int
    first_seen: Optional[str]
    last_seen: Optional[str]
    # chunk_id -> exact excerpt that must appear in that chunk's content
    citations: Dict[str, str] = field(default_factory=dict)
    variants: List[str] = field(default_factory=list)  # other distinct messages in the group
    is_recovery: bool = False
    fleet_prevalence: float = 0.0  # share of all service tags showing this signature
    key: str = ""             # short ID shown to the LLM (E01, E02, ...)
    score: float = 0.0

    def to_prompt_dict(self, collected: Optional[datetime] = None) -> dict:
        return {
            "key": self.key,
            "source": self.source_file,
            "type": self.kind,
            "severity": self.severity,
            "area": self.dimension,
            "component": self.component,
            "message_id": self.message_id,
            "message": self.text,
            "other_variants": self.variants,
            "occurrences": self.occurrences,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "seen_on_other_servers_pct": round(self.fleet_prevalence * 100),
            "last_seen_days_before_tsr_collection": days_before(collected, self.last_seen),
        }


TSR_TIME_RE = re.compile(r"TSR(\d{14})")


def tsr_collected_at(source_tsr: str) -> Optional[datetime]:
    """TSR file names start with TSR<yyyymmddHHMMSS> (verified on all 11 bundles)."""
    m = TSR_TIME_RE.search(source_tsr or "")
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y%m%d%H%M%S")
    except ValueError:
        return None


def parse_timestamp(value: Optional[str]) -> Optional[datetime]:
    """Parse the ISO-style timestamps found in the data; timezone is dropped
    because SEL records carry none (day-level recency is all we need)."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value[:19])
    except ValueError:
        return None


def days_before(collected: Optional[datetime], value: Optional[str]) -> Optional[int]:
    seen = parse_timestamp(value)
    if collected is None or seen is None:
        return None
    return (collected - seen).days


def classify_dimension(text: str, fqdd: Optional[str] = None) -> str:
    haystack = f"{text} {fqdd or ''}".lower()
    for name, pattern in DIMENSION_RULES:
        if re.search(pattern, haystack):
            return name
    return "other"


def _lc_severity(value: Optional[str]) -> str:
    value = (value or "").lower()
    if value == "critical":
        return "critical"
    if value == "warning":
        return "warning"
    return "info"


def _parse_sel_time(value: str) -> Optional[str]:
    try:
        return datetime.strptime(value.strip(), "%a %b %d %Y %H:%M:%S").isoformat()
    except ValueError:
        return None


def _spread(items: List[str], limit: int = MAX_CITED_CHUNKS) -> List[str]:
    """First, last and evenly spaced picks - shows the span of a repeated event."""
    if len(items) <= limit:
        return items
    step = (len(items) - 1) / (limit - 1)
    return [items[round(i * step)] for i in range(limit)]


def _template(line: str) -> str:
    line = re.sub(r"^\s*\[[\d.\s]+\]\s*", "", line)          # dmesg uptime prefix
    line = re.sub(r"0x[0-9a-fA-F]+|\b[0-9a-fA-F]{8,}\b", "#", line)
    line = re.sub(r"\d+", "#", line)
    return re.sub(r"\s+", " ", line).strip()[:160]


def lifecycle_items(chunks: List[Chunk]) -> List[EvidenceItem]:
    events = sorted((c for c in chunks if c.is_lifecycle_event and c.message_id),
                    key=lambda c: (c.sequence is None, c.sequence or 0))
    by_sequence = {c.sequence: c for c in events if c.sequence is not None}
    groups: Dict[tuple, List[Chunk]] = defaultdict(list)
    extra_repeats: Dict[tuple, int] = defaultdict(int)

    for ev in events:
        if ev.message_id == "LOG007":
            # "The previous log entry was repeated N times" -> add N to the previous event
            previous = by_sequence.get(ev.sequence - 1) if ev.sequence is not None else None
            repeats = int(ev.message_args[0]) if ev.message_args and ev.message_args[0].isdigit() else 0
            if previous is not None and previous.message_id != "LOG007":
                extra_repeats[(previous.message_id, previous.fqdd)] += repeats
            continue
        groups[(ev.message_id, ev.fqdd)].append(ev)

    items = []
    for (message_id, fqdd), group in groups.items():
        first, last = group[0], group[-1]
        severity = max((_lc_severity(c.severity) for c in group),
                       key=["info", "warning", "critical"].index)
        cited = _spread([c.chunk_id for c in group])
        by_id = {c.chunk_id: c for c in group}
        distinct = list(dict.fromkeys(c.content for c in group))
        items.append(EvidenceItem(
            signature=f"lc:{message_id}:{fqdd}",
            kind="lifecycle_event",
            source_file=first.file,
            text=first.content,
            severity=severity,
            dimension=classify_dimension(first.content, fqdd),
            component=fqdd,
            message_id=message_id,
            occurrences=len(group) + extra_repeats[(message_id, fqdd)],
            first_seen=first.timestamp,
            last_seen=last.timestamp,
            citations={cid: by_id[cid].content for cid in cited},
            variants=distinct[1:1 + MAX_VARIANTS],
            is_recovery=bool(RECOVERY_RE.search(first.content)),
        ))
    return items


def sel_items(chunks: List[Chunk]) -> List[EvidenceItem]:
    records = []  # (time, chunk, match)
    for c in chunks:
        if not c.file.endswith("CurrentMBSEL.txt"):
            continue
        for m in SEL_RECORD_RE.finditer(c.content):
            records.append((_parse_sel_time(m.group("dt")), c, m))

    groups: Dict[str, list] = defaultdict(list)
    for rec in records:
        groups[rec[2].group("desc").strip()].append(rec)

    items = []
    for desc, recs in groups.items():
        recs.sort(key=lambda r: r[0] or "")
        severity = max((SEL_SEVERITY.get(r[2].group("sev"), "info") for r in recs),
                       key=["info", "warning", "critical"].index)
        citations = {}
        for _, chunk, m in recs:
            citations.setdefault(chunk.chunk_id, m.group(0))
        cited = _spread(list(citations))
        items.append(EvidenceItem(
            signature=f"sel:{desc}",
            kind="sel_record",
            source_file=recs[0][1].file,
            text=desc,
            severity=severity,
            dimension=classify_dimension(desc),
            component=None,
            message_id=None,
            occurrences=len(recs),
            first_seen=recs[0][0],
            last_seen=recs[-1][0],
            citations={cid: citations[cid] for cid in cited},
            is_recovery=bool(RECOVERY_RE.search(desc)),
        ))
    return items


def log_line_items(chunks: List[Chunk]) -> List[EvidenceItem]:
    groups: Dict[tuple, list] = defaultdict(list)
    line_counts: Dict[tuple, int] = defaultdict(int)
    for c in chunks:
        if c.is_lifecycle_event or not c.file.endswith((".txt", ".log")):
            continue
        if c.file.endswith(LOG_SOURCE_EXCLUDE):
            continue
        lines = c.content.split("\n")
        covered_until = -1
        for i, line in enumerate(lines):
            if not LOG_LINE_RE.search(line) or LOG_EXCLUDE_LINE_RE.search(line):
                continue
            line_counts[(c.file, _template(line))] += 1  # every matching line counts
            if i <= covered_until:
                continue  # already shown inside the previous hit's context window
            start, end = max(i - CONTEXT_LINES, 0), min(i + CONTEXT_LINES + 1, len(lines))
            block = "\n".join(lines[start:end])  # contiguous, so it is a substring of content
            # Records like "Severity: Critical / Description: CPU 2 temperature ..." are
            # identified by their Description, not by the line that matched.
            described = DESCRIPTION_RE.search(block)
            key_line = described.group(0).strip() if described else line.strip()
            groups[(c.file, _template(key_line))].append((c, block, key_line))
            covered_until = end - 1

    items = []
    for (file, template), hits in groups.items():
        citations = {}
        for chunk, block, _ in hits:
            citations.setdefault(chunk.chunk_id, block)  # excerpt keeps context lines
        cited = _spread(list(citations))
        first_block, first_line = hits[0][1], hits[0][2]
        stated = INLINE_SEVERITY_RE.search(first_block)
        severity = {"critical": "critical", "warning": "warning"}.get(
            stated.group(1).lower() if stated else "", "warning")
        items.append(EvidenceItem(
            signature=f"log:{file.rsplit('/', 1)[-1]}:{template}",
            kind="log_line",
            source_file=file,
            text=first_line,  # the error-like line itself; context is in the excerpt
            severity=severity,  # stated severity if the log gives one, otherwise "warning"
            dimension=classify_dimension(first_line),
            component=None,
            message_id=None,
            occurrences=line_counts[(file, template)],
            first_seen=None,
            last_seen=None,
            citations={cid: citations[cid] for cid in cited},
        ))
    return items


def _core_dump_date(m, collected: Optional[datetime]) -> Optional[str]:
    """ls shows 'Mon DD YYYY' for old files and 'Mon DD HH:MM' for files from the
    last ~6 months (year omitted) - infer that year from the TSR collection date."""
    if not m.group("mon"):
        return None
    year_or_time = m.group("yt")
    try:
        if ":" in year_or_time:
            if collected is None:
                return None
            d = datetime.strptime(f"{m.group('mon')} {m.group('day')} {collected.year}", "%b %d %Y")
            if d > collected:
                d = d.replace(year=collected.year - 1)
        else:
            d = datetime.strptime(f"{m.group('mon')} {m.group('day')} {year_or_time}", "%b %d %Y")
    except ValueError:
        return None
    return d.date().isoformat()


def crash_dump_items(chunks: List[Chunk]) -> List[EvidenceItem]:
    collected = tsr_collected_at(chunks[0].source_tsr) if chunks else None
    dumps: Dict[str, dict] = {}  # core file name -> first sighting (listings repeat)
    for c in chunks:
        if c.is_lifecycle_event or not c.file.endswith((".txt", ".log")):
            continue
        for line in c.content.split("\n"):
            m = CORE_DUMP_RE.search(line)
            if not m:
                continue
            explicit_year = bool(m.group("yt")) and ":" not in m.group("yt")
            seen = dumps.get(m.group("file"))
            # The same file can be listed twice; an explicit year beats an inferred one.
            if seen is None or (explicit_year and not seen["explicit_year"]):
                dumps[m.group("file")] = {"proc": m.group("proc"), "chunk": c, "line": line.strip(),
                                          "date": _core_dump_date(m, collected),
                                          "explicit_year": explicit_year}

    by_proc: Dict[str, list] = defaultdict(list)
    for d in dumps.values():
        by_proc[d["proc"]].append(d)

    items = []
    for proc, group in by_proc.items():
        group.sort(key=lambda d: d["date"] or "")
        citations = {}
        for d in group:
            citations.setdefault(d["chunk"].chunk_id, d["line"])
        dated = [d["date"] for d in group if d["date"]]
        items.append(EvidenceItem(
            signature=f"crash:{proc}",
            kind="crash_dump",
            source_file=group[0]["chunk"].file,
            # Derived description; the exact source lines are kept in citations.
            text=f"iDRAC service '{proc}' crashed and left a core dump file",
            severity="warning",
            dimension="management",
            component=proc,
            message_id=None,
            occurrences=len(group),
            first_seen=dated[0] if dated else None,
            last_seen=dated[-1] if dated else None,
            citations={cid: citations[cid] for cid in _spread(list(citations))},
        ))
    return items


def build_evidence(chunks: List[Chunk]) -> List[EvidenceItem]:
    return lifecycle_items(chunks) + sel_items(chunks) + log_line_items(chunks) + crash_dump_items(chunks)


class FleetBaseline:
    """How common each evidence signature is across all service tags.

    A signal present on 10 of 11 servers (e.g. the iDRAC I2C mux messages) is
    far less likely to explain one ticket than a signal unique to this server.
    """

    def __init__(self, store: ChunkStore):
        tags_by_signature: Dict[str, set] = defaultdict(set)
        datasets = store.datasets()
        self.total_tags = len({d["service_tag"] for d in datasets}) or 1
        for d in datasets:
            for item in build_evidence(store.chunks_for(d["service_tag"], d["source_tsr"])):
                tags_by_signature[item.signature].add(d["service_tag"])
        self._counts = {sig: len(tags) for sig, tags in tags_by_signature.items()}

    MIN_OTHER_SERVERS = 5  # below this, "how common is it elsewhere" is not meaningful

    def prevalence(self, signature: str, own_tag_counts: bool = True) -> float:
        """Share of OTHER servers that show this signature (0.0 - 1.0).
        Returns 0.0 (no fleet comparison) when fewer than 5 other servers exist."""
        if self.total_tags - 1 < self.MIN_OTHER_SERVERS:
            return 0.0
        others = self._counts.get(signature, 0) - (1 if own_tag_counts else 0)
        denominator = max(self.total_tags - 1, 1)
        return max(others, 0) / denominator


def log_scaled(n: int) -> float:
    return math.log10(1 + max(n, 0))
