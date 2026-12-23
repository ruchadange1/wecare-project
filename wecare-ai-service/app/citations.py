"""Phase 6 - citation validation. Nothing reaches the summary unverified.

The LLM never sees chunk_ids; it only sees short evidence keys (E01, E02 ...).
That removes the easiest hallucination (inventing a plausible-looking chunk id).
Every key the LLM cites is then checked here:

  1. the key exists in the evidence we actually gave the LLM
  2. each underlying chunk_id exists in the chunk store
  3. the chunk belongs to the requested service_tag AND source_tsr
  4. the exact excerpt is present in that chunk's content
  5. text that mentions an evidence key must only mention valid keys

Invalid citations are removed; a finding or cause left with zero valid
citations is dropped and reported. Severity is capped at the strongest
severity of the evidence it cites (the LLM cannot escalate an info event
to "critical").
"""
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from app.evidence import SEL_RECORD_RE, EvidenceItem, _parse_sel_time
from app.load_chunks import ChunkStore
from app.summarizer import REPORT_FIELDS

SEVERITY_ORDER = ["informational", "warning", "critical"]
EVIDENCE_SEVERITY_MAP = {"info": "informational", "warning": "warning", "critical": "critical"}
CONFIDENCE_VALUES = {"high", "medium", "low"}
KEY_IN_TEXT_RE = re.compile(r"\bE\d{2,3}\b")


@dataclass
class CitationReport:
    keys_cited: int = 0
    keys_valid: int = 0
    invalid_keys: List[str] = field(default_factory=list)
    chunks_checked: int = 0
    chunks_rejected: List[str] = field(default_factory=list)
    dropped_items: List[str] = field(default_factory=list)
    severity_capped: List[str] = field(default_factory=list)
    section_validation: Dict = field(default_factory=dict)  # Issue 2 fix: per-section validation

    @property
    def validity_rate(self) -> float:
        return 1.0 if self.keys_cited == 0 else self.keys_valid / self.keys_cited

    def to_dict(self) -> dict:
        result = {
            "keys_cited_by_model": self.keys_cited,
            "keys_valid": self.keys_valid,
            "model_citation_validity": round(self.validity_rate, 3),
            "invalid_keys_removed": self.invalid_keys,
            "chunks_checked": self.chunks_checked,
            "chunks_rejected": self.chunks_rejected,
            "items_dropped_for_no_valid_evidence": self.dropped_items,
            "severity_capped_to_evidence": self.severity_capped,
            "final_citation_validity": 1.0,  # by construction: only verified chunks are returned
        }
        # Issue 2 fix: Include section validation if available
        if self.section_validation:
            result["section_validation"] = self.section_validation
        return result


def _record_time(excerpt: str):
    """For SEL excerpts, the cited record's own Date/Time (not the chunk's first one)."""
    m = SEL_RECORD_RE.search(excerpt)
    return _parse_sel_time(m.group("dt")) if m else None


class CitationValidator:
    def __init__(self, store: ChunkStore, evidence: Dict[str, EvidenceItem],
                 service_tag: str, source_tsr: str):
        self.store = store
        self.evidence = evidence
        self.service_tag = service_tag
        self.source_tsr = source_tsr
        self.report = CitationReport()
        self._cache: Dict[str, List[dict]] = {}

    def verified_chunks(self, key: str) -> List[dict]:
        """Return the verified evidence references for one key (empty if invalid)."""
        if key in self._cache:
            return self._cache[key]
        item = self.evidence.get(key)
        refs: List[dict] = []
        if item is not None:
            for chunk_id, excerpt in item.citations.items():
                self.report.chunks_checked += 1
                chunk = self.store.get(chunk_id)
                ok = (
                    chunk is not None
                    and chunk.service_tag == self.service_tag
                    and chunk.source_tsr == self.source_tsr
                    and excerpt in chunk.content
                )
                if not ok:
                    self.report.chunks_rejected.append(chunk_id)
                    continue
                refs.append({
                    "chunk_id": chunk.chunk_id,
                    # Survives a parser re-run (chunk_ids are positional); unique in v2 data.
                    "stable_ref": f"{chunk.source_tsr}::{chunk.file}::{chunk.line_range}",
                    "source_tsr": chunk.source_tsr,
                    "source_file": chunk.file,
                    "line_range": chunk.line_range,
                    # Text chunks only store the first timestamp in a 20-line block,
                    # which may not be the cited record's time; the excerpt has it.
                    "timestamp": chunk.timestamp if chunk.is_lifecycle_event else _record_time(excerpt),
                    "message_id": chunk.message_id,
                    "severity": chunk.severity,
                    "excerpt": excerpt,
                    "ticket_id": chunk.ticket_id,
                })
        self._cache[key] = refs
        return refs

    def _check_keys(self, keys) -> List[str]:
        if not isinstance(keys, list):
            return []
        valid = []
        for key in keys:
            key = str(key).strip()
            self.report.keys_cited += 1
            if self.verified_chunks(key):
                self.report.keys_valid += 1
                if key not in valid:
                    valid.append(key)
            else:
                self.report.invalid_keys.append(key)
        return valid

    def _text_refs_ok(self, *texts: str) -> bool:
        for text in texts:
            for key in KEY_IN_TEXT_RE.findall(text or ""):
                if not self.verified_chunks(key):
                    return False
        return True

    def _max_evidence_severity(self, keys: List[str]) -> str:
        levels = [EVIDENCE_SEVERITY_MAP[self.evidence[k].severity] for k in keys]
        return max(levels, key=SEVERITY_ORDER.index)

    def validate_findings(self, findings) -> List[dict]:
        clean = []
        for n, f in enumerate(findings if isinstance(findings, list) else [], start=1):
            if not isinstance(f, dict):
                continue
            title = str(f.get("title", "")).strip() or f"Finding {n}"
            description = str(f.get("description", "")).strip()
            keys = self._check_keys(f.get("evidence_keys"))
            if not keys or not self._text_refs_ok(title, description):
                self.report.dropped_items.append(f"finding: {title}")
                continue
            severity = str(f.get("severity", "")).lower()
            if severity not in SEVERITY_ORDER:
                severity = "informational"
            ceiling = self._max_evidence_severity(keys)
            if SEVERITY_ORDER.index(severity) > SEVERITY_ORDER.index(ceiling):
                self.report.severity_capped.append(f"{title}: {severity} -> {ceiling}")
                severity = ceiling
            confidence = str(f.get("confidence", "")).lower()
            clean.append({
                "id": f"F{len(clean) + 1}",
                "title": title,
                "area": str(f.get("area", "other")),
                "severity": severity,
                "confidence": confidence if confidence in CONFIDENCE_VALUES else "low",
                "description": description,
                "evidence_keys": keys,
            })
        return clean

    def validate_keyed_list(self, items, text_field: str, label: str,
                            require_evidence: bool = True) -> List[dict]:
        clean = []
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            text = str(item.get(text_field, "")).strip()
            if not text:
                continue
            keys = self._check_keys(item.get("evidence_keys"))
            if (require_evidence and not keys) or not self._text_refs_ok(text):
                self.report.dropped_items.append(f"{label}: {text[:80]}")
                continue
            out = {text_field: text, "evidence_keys": keys}
            confidence = str(item.get("confidence", "")).lower()
            if "confidence" in item:
                out["confidence"] = confidence if confidence in CONFIDENCE_VALUES else "low"
            clean.append(out)
        return clean


def _strip_invalid_keys(text: str, validator: "CitationValidator") -> str:
    """Remove fabricated evidence keys from narrative text; keep the rest."""
    def keep(match):
        key = match.group(0)
        return key if validator.verified_chunks(key) else ""

    cleaned = KEY_IN_TEXT_RE.sub(keep, text or "")
    return re.sub(r"[ \t]{2,}", " ", cleaned).strip()


def _tally_narrative_keys(source: dict, validator: CitationValidator) -> None:
    """Count unique keys the model wrote. Mentions of the same key are not double-counted."""
    seen = []
    for field in REPORT_FIELDS:
        for key in KEY_IN_TEXT_RE.findall(str(source.get(field, ""))):
            if key in seen:
                continue
            seen.append(key)
            validator.report.keys_cited += 1
            if validator.verified_chunks(key):
                validator.report.keys_valid += 1
            else:
                validator.report.invalid_keys.append(key)


def validate_narrative_report(raw: Optional[dict], validator: CitationValidator) -> dict:
    """Four-section LLM report. Invalid keys are stripped, not used to invent sources."""
    source = raw if isinstance(raw, dict) else {}
    _tally_narrative_keys(source, validator)
    report = {}
    for field in REPORT_FIELDS:
        report[field] = _strip_invalid_keys(str(source.get(field, "")).strip(), validator)
    return report


def validate_narrative_sections(report: dict, validator: CitationValidator, evidence_available: bool = True) -> dict:
    """
    Validate that each non-empty narrative section cites at least one valid key.
    Returns dict with per-section validation results.
    
    Issue 2 fix: Backend validation of factual report sections.
    Each section must cite valid evidence if evidence is available.
    """
    section_validation = {}
    for field in REPORT_FIELDS:
        text = report.get(field, '')
        if not text:
            section_validation[field] = {
                'has_content': False,
                'has_citation': None,
                'cited_keys': [],
                'valid_keys': []
            }
            continue
        
        # Check if section has any valid citation
        cited_keys = list(set(KEY_IN_TEXT_RE.findall(text)))
        valid_cited = [k for k in cited_keys if validator.verified_chunks(k)]
        
        section_validation[field] = {
            'has_content': True,
            'has_citation': len(valid_cited) > 0 if evidence_available else None,
            'cited_keys': cited_keys,
            'valid_keys': valid_cited
        }
    
    return section_validation


def report_has_valid_citation(report: dict) -> bool:
    return any(KEY_IN_TEXT_RE.search(report.get(field) or "") for field in REPORT_FIELDS)


def report_needs_retry(raw: Optional[dict], report: dict, *, require_citations: bool = False, 
                       evidence_available: bool = True) -> bool:
    """
    Determine if LLM report generation needs retry.
    
    Issue 2 fix: Handle reports with no evidence gracefully.
    If evidence is unavailable, don't require citations.
    """
    if raw is None:
        return True
    if not any(report.get(field) for field in REPORT_FIELDS):
        return True
    
    # If evidence is available and citations are required,
    # at least one section must have valid citations
    if require_citations and evidence_available:
        has_any_citation = any(
            KEY_IN_TEXT_RE.search(report.get(field) or '') 
            for field in REPORT_FIELDS
        )
        if not has_any_citation:
            return True
    
    return False


def overall_severity(findings: List[dict]) -> str:
    if not findings:
        return "none"
    return max((f["severity"] for f in findings), key=SEVERITY_ORDER.index)


def validate_model_output(raw: dict, validator: CitationValidator) -> Tuple[dict, CitationReport]:
    findings = validator.validate_findings(raw.get("findings"))
    causes = validator.validate_keyed_list(raw.get("probable_causes"), "cause", "probable_cause")
    steps = validator.validate_keyed_list(raw.get("recommended_next_steps"), "step", "next_step")
    summary = str(raw.get("executive_summary", "")).strip()
    if not validator._text_refs_ok(summary):
        summary = ""  # never show a summary that points at evidence we cannot verify
    limitations = [str(x) for x in raw.get("limitations", []) if str(x).strip()] \
        if isinstance(raw.get("limitations"), list) else []
    clean = {
        "executive_summary": summary,
        "findings": findings,
        "probable_causes": causes,
        "recommended_next_steps": steps,
        "limitations": limitations,
        "overall_severity": overall_severity(findings),
    }
    return clean, validator.report


def needs_retry(report: CitationReport, raw: Optional[dict]) -> bool:
    """Retry once if the model produced unusable JSON or fabricated evidence."""
    return raw is None or bool(report.invalid_keys) or bool(report.dropped_items)
