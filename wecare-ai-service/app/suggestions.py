"""AI suggestions - the LLM's role after the faithfulness review.

Measured: 12 of 16 free-text statements written by the local 3B model were not
supported by their evidence (misstated how common a signal was, said a one-off
event "persisted", invented links between events, guessed generic causes).

So findings now come only from the rules, and the model may only add, per rule
finding, a POSSIBLE cause and a CHECK to perform - shown as "AI suggestion, not
verified". A deterministic guard removes any suggestion that:
  * cites evidence outside its finding, or refers to an unknown finding
  * makes claims the code computes itself (how common, how long, current/resolved,
    related to other findings)
  * contains a date that is not a date of its cited evidence
  * states the cause as a fact instead of a possibility (may/might/could/likely...)
"""
import json
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from app.evidence import EvidenceItem, days_before

# Claims the rules compute and the model must not make (measured failure modes).
FORBIDDEN_CLAIMS = [
    ("prevalence", r"other servers?|most servers|all servers|fleet|not specific|specific to this|common across"),
    ("duration", r"persist|ongoing|continuous(ly)?|since \d|for (several|many) (days|weeks|months)"),
    ("currency", r"\bcurrent(ly)?\b|still (happening|occurring|present)|(has been|was|is) resolved|no longer"),
    ("relatedness", r"not related|unrelated|related to (the|this|other)|primary issue|main issue|affecting the"),
]
FORBIDDEN_RE = [(name, re.compile(pattern, re.IGNORECASE)) for name, pattern in FORBIDDEN_CLAIMS]
CERTAINTY_RE = re.compile(r"\b(definitely|certainly|clearly caused|is caused by|was caused by|the cause is)\b", re.IGNORECASE)
DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
HEDGE_RE = re.compile(r"\b(may|might|could|possibly|possible|likely|potentially|perhaps)\b", re.IGNORECASE)
MAX_TEXT = 400

LABEL = "AI suggestion - not verified"


@dataclass
class SuggestionReport:
    received: int = 0
    kept: int = 0
    removed: List[str] = field(default_factory=list)  # "F2: prevalence claim" etc.

    def to_dict(self) -> dict:
        return {"received": self.received, "kept": self.kept, "removed": self.removed}


def build_prompt(service_tag: str, findings: List[dict], evidence: Dict[str, EvidenceItem],
                 collected, redactor) -> str:
    items = []
    for f in findings:
        items.append({
            "finding_id": f["id"],
            "title": f["title"],
            "severity": f["severity"],
            "evidence": [{"key": k, "source": evidence[k].source_file.rsplit("/", 1)[-1],
                          "message": evidence[k].text, "occurrences": evidence[k].occurrences,
                          "first_seen": evidence[k].first_seen, "last_seen": evidence[k].last_seen}
                         for k in f["evidence_keys"] if k in evidence],
        })
    payload = redactor.redact_obj(items)
    return (f"Server: {service_tag}\nFindings ({len(items)}):\n{json.dumps(payload, indent=1)}\n\n"
            "Return the suggestions JSON now, one entry per finding.")


def _problem(text: str, allowed_dates: set, must_hedge: bool = False) -> Optional[str]:
    for name, pattern in FORBIDDEN_RE:
        if pattern.search(text):
            return f"{name} claim"
    if CERTAINTY_RE.search(text) or (must_hedge and not HEDGE_RE.search(text)):
        return "stated as certain"
    bad = [d for d in DATE_RE.findall(text) if d not in allowed_dates]
    if bad:
        return f"date not in evidence ({bad[0]})"
    return None


def validate(raw: Optional[dict], findings: List[dict], evidence: Dict[str, EvidenceItem]):
    """Return (kept suggestions, SuggestionReport). Never raises on bad model output."""
    report = SuggestionReport()
    by_id = {f["id"]: f for f in findings}
    kept, seen = [], set()
    entries = raw.get("suggestions") if isinstance(raw, dict) else None
    for s in entries if isinstance(entries, list) else []:
        if not isinstance(s, dict):
            continue
        report.received += 1
        fid = str(s.get("finding_id", "")).strip()
        finding = by_id.get(fid)
        if finding is None:
            report.removed.append(f"{fid or '?'}: unknown finding")
            continue
        keys = [k for k in s.get("evidence_keys") or [] if k in finding["evidence_keys"]]
        if not keys:
            report.removed.append(f"{fid}: cites evidence outside its finding")
            continue
        cause = str(s.get("possible_cause", "")).strip()[:MAX_TEXT]
        check = str(s.get("suggested_check", "")).strip()[:MAX_TEXT]
        if not cause or fid in seen:
            report.removed.append(f"{fid}: empty or duplicate")
            continue
        dates = {str(d)[:10] for k in keys for d in (evidence[k].first_seen, evidence[k].last_seen) if d}
        problem = _problem(cause, dates, must_hedge=True) or _problem(check, dates)
        if problem:
            report.removed.append(f"{fid}: {problem}")
            continue
        seen.add(fid)
        confidence = str(s.get("confidence", "low")).lower()
        kept.append({"finding_id": fid, "cause": cause, "suggested_check": check,
                     "confidence": confidence if confidence in ("low", "medium") else "low",
                     "evidence_keys": keys, "label": LABEL, "verified": False})
    kept = _remove_copied_checks(kept, evidence, report)
    report.kept = len(kept)
    return kept, report


def _norm(text: str) -> str:
    return re.sub(r"\W+", " ", re.sub(r"^\s*description:\s*", "", text or "", flags=re.IGNORECASE).lower()).strip()


def _remove_copied_checks(kept: List[dict], evidence: Dict[str, EvidenceItem], report: SuggestionReport):
    """Measured failure: the model pasted one check ("verify connectivity to the network share")
    onto four findings about different events. A check copied across DIFFERENT events is not
    specific to any of them -> every copy is removed. The same suggestion on two findings about
    the SAME event (one event recorded in two files) keeps only the first."""
    groups: Dict[str, List[dict]] = {}
    for s in kept:
        groups.setdefault(_norm(s["suggested_check"]), []).append(s)
    drop = set()
    for group in groups.values():
        if len(group) < 2:
            continue
        events = {frozenset(_norm(evidence[k].text) for k in s["evidence_keys"]) for s in group}
        if len(events) > 1:
            drop.update(id(s) for s in group)
            report.removed += [f"{s['finding_id']}: check copied across different findings" for s in group]
        else:
            drop.update(id(s) for s in group[1:])
            report.removed += [f"{s['finding_id']}: duplicate of {group[0]['finding_id']}" for s in group[1:]]
    return [s for s in kept if id(s) not in drop]
