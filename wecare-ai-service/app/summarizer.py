"""Phase 5 - turn selected evidence into a structured investigation.

Providers (chosen by LLM_PROVIDER in .env):
  extractive - no LLM. Deterministic, rule-based baseline. Always available,
               used for tests, offline demos, and as the comparison point that
               proves whether the LLM adds value.
  anthropic  - hosted Claude via HTTPS (stdlib urllib, no SDK needed)
  ollama     - local model via the Ollama HTTP API

All providers return the SAME JSON contract (MODEL_OUTPUT_CONTRACT below), and
all output goes through citations.validate_model_output afterwards.
"""
import json
import logging
import re
import urllib.error
import urllib.request
from typing import Dict, List, Optional

from app import config
from app.evidence import EvidenceItem, days_before

OLD_EVENT_DAYS = 180

logger = logging.getLogger(__name__)


class LLMError(RuntimeError):
    pass


MODEL_OUTPUT_CONTRACT = """{
  "status": "findings" | "no_significant_findings",
  "executive_summary": "2-4 sentences for a support agent",
  "findings": [
    {
      "title": "short title",
      "area": "power|thermal|network|storage|cpu_reset|chassis|authentication|management|other",
      "severity": "critical|warning|informational",
      "confidence": "high|medium|low",
      "description": "what the evidence shows, with counts and dates",
      "evidence_keys": ["E01"]
    }
  ],
  "probable_causes": [
    {"cause": "...", "confidence": "high|medium|low", "evidence_keys": ["E01"]}
  ],
  "recommended_next_steps": [
    {"step": "...", "evidence_keys": ["E01"]}
  ],
  "limitations": ["what the evidence cannot tell us"]
}"""

SYSTEM_PROMPT = f"""You are a hardware support investigation engine for Dell PowerEdge
diagnostic bundles (TSR). You receive pre-selected evidence items extracted from one
server's TSR. There is no user question: produce the investigation summary.

Strict rules:
1. Use ONLY the evidence items provided. Do not use outside knowledge to invent events,
   components, dates or counts.
2. Every finding, probable cause and next step MUST list the evidence keys (E01, E02 ...)
   that support it. Only use keys that appear in the evidence list.
3. A finding's severity must not exceed the severity of the evidence it cites.
4. "seen_on_other_servers_pct" shows how common a signal is across the fleet. A signal seen
   on most servers is weak evidence for this server's specific problem - say so.
5. Separate observation from interpretation. Probable causes are hypotheses: use
   confidence "low" or "medium" unless the evidence is direct and unambiguous.
6. Report EVERY distinct problem as its own finding (different components or different
   events are different findings). Do not merge unrelated evidence; do not stop after the
   most important one.
7. "last_seen_days_before_tsr_collection" shows how old a signal is. Events that stopped
   long before the TSR was collected are history, not necessarily the current problem.
   State this explicitly and do not present old events as the current fault.
8. If nothing indicates a real fault, set status to "no_significant_findings" and say so.
   That is a valid and useful result.
9. Values like [IP_1] or [USER_2] are redacted placeholders. Keep them exactly as written.
10. Respond with a single JSON object only, no markdown, matching this contract:
{MODEL_OUTPUT_CONTRACT}"""


AREAS = ["power", "thermal", "network", "storage", "cpu_reset", "chassis", "authentication", "management", "other"]
_KEYS = {"type": "array", "items": {"type": "string"}}

# JSON schema of MODEL_OUTPUT_CONTRACT. Ollama enforces it while generating
# ("structured outputs"), so even a small model cannot return malformed JSON.
OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["findings", "no_significant_findings"]},
        "executive_summary": {"type": "string"},
        "findings": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "area": {"type": "string", "enum": AREAS},
                "severity": {"type": "string", "enum": ["critical", "warning", "informational"]},
                "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                "description": {"type": "string"},
                "evidence_keys": _KEYS},
            "required": ["title", "area", "severity", "confidence", "description", "evidence_keys"]}},
        "probable_causes": {"type": "array", "items": {
            "type": "object",
            "properties": {"cause": {"type": "string"},
                           "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                           "evidence_keys": _KEYS},
            "required": ["cause", "confidence", "evidence_keys"]}},
        "recommended_next_steps": {"type": "array", "items": {
            "type": "object",
            "properties": {"step": {"type": "string"}, "evidence_keys": _KEYS},
            "required": ["step", "evidence_keys"]}},
        "limitations": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["status", "executive_summary", "findings", "probable_causes",
                 "recommended_next_steps", "limitations"],
}


def build_user_prompt(service_tag: str, source_tsr: str, evidence: List[dict], context: dict) -> str:
    return (
        f"Service tag: {service_tag}\nTSR bundle: {source_tsr}\n"
        f"TSR collected at: {context.get('tsr_collected_at')}\n"
        f"Selection context: {json.dumps(context)}\n\n"
        f"Evidence items ({len(evidence)}):\n{json.dumps(evidence, indent=1)}\n\n"
        "Produce the investigation JSON now."
    )


def extract_json(text: str) -> Optional[dict]:
    """Parse the first JSON object in a model reply (tolerates ``` fences)."""
    if not text:
        return None
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.MULTILINE).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        value = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _post_json(url: str, payload: dict, headers: Dict[str, str]) -> dict:
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers}, method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=config.LLM_TIMEOUT_SECONDS) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:200]
        raise LLMError(f"LLM HTTP {exc.code}: {body}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise LLMError(f"LLM unreachable: {exc}") from exc


def call_anthropic(messages: List[dict], system: str = None, schema: dict = None) -> str:
    if not config.ANTHROPIC_API_KEY:
        raise LLMError("ANTHROPIC_API_KEY is not set in wecare-ai-service/.env")
    if not config.ANTHROPIC_MODEL:
        raise LLMError("ANTHROPIC_MODEL is not set in wecare-ai-service/.env")
    data = _post_json(
        "https://api.anthropic.com/v1/messages",
        {"model": config.ANTHROPIC_MODEL, "max_tokens": 4000, "temperature": 0,
         "system": system or SYSTEM_PROMPT, "messages": messages},
        {"x-api-key": config.ANTHROPIC_API_KEY, "anthropic-version": "2023-06-01"},
    )
    return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")


def call_ollama(messages: List[dict], system: str = None, schema: dict = None) -> str:
    if not config.OLLAMA_MODEL:
        raise LLMError("OLLAMA_MODEL is not set in wecare-ai-service/.env")
    data = _post_json(
        f"{config.OLLAMA_URL.rstrip('/')}/api/chat",
        {"model": config.OLLAMA_MODEL, "stream": False,
         "format": schema or OUTPUT_SCHEMA,  # schema-enforced JSON (structured outputs)
         "keep_alive": config.OLLAMA_KEEP_ALIVE,
         "options": {"temperature": 0, "num_ctx": config.OLLAMA_NUM_CTX,
                     "num_predict": config.OLLAMA_NUM_PREDICT},
         "messages": [{"role": "system", "content": system or SYSTEM_PROMPT}, *messages]},
        {},
    )
    return data.get("message", {}).get("content", "")


def call_openai_compatible(messages: List[dict], system: str = None, schema: dict = None) -> str:
    """Any OpenAI-compatible /chat/completions endpoint: vLLM, LM Studio, Ollama's
    /v1 API, or a company gateway. One adapter covers most private deployments."""
    if not config.OPENAI_COMPAT_BASE_URL or not config.OPENAI_COMPAT_MODEL:
        raise LLMError("OPENAI_COMPAT_BASE_URL and OPENAI_COMPAT_MODEL must be set in .env")
    headers = {"Authorization": f"Bearer {config.OPENAI_COMPAT_API_KEY}"} if config.OPENAI_COMPAT_API_KEY else {}
    data = _post_json(
        f"{config.OPENAI_COMPAT_BASE_URL.rstrip('/')}/chat/completions",
        {"model": config.OPENAI_COMPAT_MODEL, "temperature": 0, "max_tokens": 4000,
         "messages": [{"role": "system", "content": system or SYSTEM_PROMPT}, *messages]},
        headers,
    )
    try:
        return data["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
        raise LLMError("Unexpected response shape from the OpenAI-compatible endpoint") from None


PROVIDERS = {"anthropic": call_anthropic, "ollama": call_ollama, "openai_compatible": call_openai_compatible}


def model_name() -> str:
    return {"anthropic": config.ANTHROPIC_MODEL, "ollama": config.OLLAMA_MODEL,
            "openai_compatible": config.OPENAI_COMPAT_MODEL}.get(
        config.LLM_PROVIDER, "rule-based")


def call_llm(messages: List[dict], system: str = None, schema: dict = None) -> str:
    try:
        provider = PROVIDERS[config.LLM_PROVIDER]
    except KeyError:
        raise LLMError(f"Unknown LLM_PROVIDER '{config.LLM_PROVIDER}'") from None
    return provider(messages, system=system, schema=schema)


# ---------------------------------------------------------------- extractive baseline

NEXT_STEP_BY_AREA = {
    "power": "Check PSU input cabling and both power feeds; confirm whether redundancy loss matches site power events.",
    "thermal": "Check fans, airflow and inlet temperature for the reported component; review thermal history around the event time.",
    "network": "Check cabling and switch-side port status for the reported NIC ports at the listed times.",
    "storage": "Check controller and battery status in the storage inventory and controller logs.",
    "cpu_reset": "Correlate the reset time with OS logs and other events at the same time to find the trigger.",
    "chassis": "Physically inspect the reported chassis component and check for hardware error indicators.",
    "authentication": "Identify which integration or user accounts are failing to log in and correct their credentials.",
    "management": "Review the iDRAC management configuration for the reported service (e.g. event subscriptions, export jobs).",
}


AREA_LABELS = {"cpu_reset": "CPU / reset", "authentication": "Authentication", "management": "iDRAC management"}


def area_label(area: str) -> str:
    return AREA_LABELS.get(area, area.replace("_", " ").title())


def recency_of(age_days) -> str:
    if age_days is None:
        return "undated"
    return "historical" if age_days > OLD_EVENT_DAYS else "current"


FLEET_WIDE_SHARE = 0.8  # seen on >=80% of other servers -> background, not server-specific


def scope_of(prevalence: float) -> str:
    return "fleet_wide" if prevalence >= FLEET_WIDE_SHARE else "this_server"


def short(text: str, limit: int = 90) -> str:
    """First line, cut at a word boundary (never mid-word)."""
    line = text.splitlines()[0].strip()
    if len(line) <= limit:
        return line
    return line[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "..."


def _when(item: EvidenceItem) -> str:
    if not item.first_seen:
        return ""
    if item.occurrences == 1 or item.first_seen == item.last_seen:
        return f" on {item.first_seen[:10]}"
    return f" between {item.first_seen[:10]} and {item.last_seen[:10]}"


def extractive_summary(items: List[EvidenceItem], collected=None) -> dict:
    """Deterministic baseline. One finding per (area, current/historical,
    this-server/fleet-wide, evidence type), so unrelated signals are never merged.
    Order: current server-specific, current fleet-wide background, historical."""
    problems = [i for i in items if not i.is_recovery and i.severity in ("critical", "warning")]
    groups: Dict[tuple, List[EvidenceItem]] = {}
    for item in problems:
        bucket = "historical" if recency_of(days_before(collected, item.last_seen)) == "historical" else "current"
        key = (item.dimension, bucket, scope_of(item.fleet_prevalence), item.kind)
        groups.setdefault(key, []).append(item)

    def order(kv):
        (_, bucket, scope, _), group = kv
        rank = 2 if bucket == "historical" else (1 if scope == "fleet_wide" else 0)
        return rank, -max(i.score for i in group)

    ordered = sorted(groups.items(), key=order)
    findings, steps, meta = [], [], []
    for (area, bucket, scope, _kind), group in ordered:
        group.sort(key=lambda i: -i.score)
        top = group[0]
        severity = "critical" if any(i.severity == "critical" for i in group) else "warning"
        label = area_label(area)
        times = "once" if top.occurrences == 1 else f"{top.occurrences} times"
        parts = [f"Observed {times}{_when(top)}."]
        if bucket == "historical":
            parts.append(f"Last seen {days_before(collected, top.last_seen)} days before the TSR was "
                         f"collected; no recent occurrence.")
        if scope == "fleet_wide":
            parts.append("Seen on nearly all servers, so it is background rather than specific to this server.")
        others = [f"{short(i.text, 80)} ({'once' if i.occurrences == 1 else f'{i.occurrences} times'})"
                  for i in group[1:4]]
        if others:
            parts.append("Same type: " + "; ".join(others) + ("; ..." if len(group) > 4 else "") + ".")
        tag = " (historical)" if bucket == "historical" else ""
        findings.append({
            "title": f"{label}{tag}: {short(top.text)}",
            "area": area,
            "severity": severity,
            "confidence": "medium" if bucket == "current" and scope == "this_server" else "low",
            "description": " ".join(parts),
            "evidence_keys": [i.key for i in group],
        })
        meta.append((bucket, scope, short(top.text, 60).rstrip(".")))
        if bucket == "current" and area in NEXT_STEP_BY_AREA:
            steps.append({"step": NEXT_STEP_BY_AREA[area], "evidence_keys": [top.key]})
        elif bucket == "historical":
            steps.append({"step": f"Confirm the earlier {label.lower()} problem was resolved "
                                  f"(no occurrences in the last {OLD_EVENT_DAYS} days).",
                          "evidence_keys": [top.key]})

    def listing(bucket, scope=None):
        return [f"{f['severity'].upper()} {m[2]}" for f, m in zip(findings, meta)
                if m[0] == bucket and (scope is None or m[1] == scope)]

    specific, background, historical = (listing("current", "this_server"),
                                        listing("current", "fleet_wide"), listing("historical"))
    sentences = []
    if specific:
        sentences.append("Specific to this server: " + "; ".join(specific) + ".")
    elif findings:
        sentences.append("No current problem specific to this server was found.")
    else:
        sentences.append("No warning or critical evidence was found in the selected diagnostic data.")
    if background:
        sentences.append(f"Background signals seen on nearly all servers: {len(background)}.")
    if historical:
        sentences.append("Historical only (older than "
                         f"{OLD_EVENT_DAYS} days): " + "; ".join(historical) + ".")

    return {
        "status": "findings" if findings else "no_significant_findings",
        "executive_summary": " ".join(sentences),
        "findings": findings,
        "probable_causes": [],  # the rule-based mode never guesses causes
        "recommended_next_steps": steps,
        "limitations": ["Rule-based summary: findings group and describe the evidence; "
                        "no causal interpretation was performed."],
    }


# ---------------------------------------------------------------- AI suggestions mode
SUGGESTION_SCHEMA = {
    "type": "object",
    "properties": {"suggestions": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "finding_id": {"type": "string"},
            "possible_cause": {"type": "string"},
            "suggested_check": {"type": "string"},
            "confidence": {"type": "string", "enum": ["low", "medium"]},
            "evidence_keys": {"type": "array", "items": {"type": "string"}}},
        "required": ["finding_id", "possible_cause", "suggested_check", "confidence", "evidence_keys"]}}},
    "required": ["suggestions"],
}

SUGGESTION_PROMPT = """You assist hardware support engineers. Problems in a Dell PowerEdge TSR were
already detected and verified by rules. For EACH finding, suggest one possible cause and one
concrete check an engineer could perform.

Strict rules:
1. Use only the evidence shown for that finding. Cite its evidence keys.
2. Phrase causes as possibilities ("may", "could"), never as facts.
3. Do NOT state how common a signal is, how long it lasted, whether it is current or resolved,
   or whether findings are related to each other - those facts are computed elsewhere.
4. Do NOT invent dates, counts, components or events.
5. confidence is "low" or "medium" only.
6. Values like [IP_1] or [USER_2] are placeholders; keep them unchanged.
7. Respond with a single JSON object: {"suggestions": [{"finding_id": "F1", "possible_cause": "...",
   "suggested_check": "...", "confidence": "low", "evidence_keys": ["E01"]}]}"""


# ---------------------------------------------------------------- four-section LLM report
REPORT_FIELDS = (
    "initial_insights",
    "change_event_analysis",
    "entity_analysis",
    "final_report",
)

REPORT_PROMPT = """You are a hardware support investigation engine for Dell PowerEdge
diagnostic bundles (TSR). You receive pre-selected evidence items from one uploaded TSR.
Write a concise technical investigation report for a support engineer.

You MUST return a JSON object with exactly these four string fields:
  initial_insights, change_event_analysis, entity_analysis, final_report

Section purpose (do not repeat the same finding in more than one section):
A. initial_insights — the most important current, server-specific findings, why they
   matter, and the current state only where the evidence establishes it.
B. change_event_analysis — the significant event sequence and relationships that
   timestamps and diagnostic evidence actually support. Do not invent causal chains.
C. entity_analysis — relevant components, their observed behaviour, and how they relate
   to the findings where supported. Do not restate the insights section.
D. final_report — a short overall explanation, possible causes clearly marked as
   unconfirmed, and specific next steps grounded in this evidence. Do not repeat
   the same recommended action.

Writing rules:
1. Use ONLY the evidence items provided. Do not invent events, components, dates,
   counts, severity, recovery, or resolution.
2. Cite evidence with the keys given (E01, E02, ...). Only use keys from the list.
3. Prioritize current findings specific to this server (scope=this_server, recency=current).
4. Treat scope=fleet_wide as background/fleet-wide warnings, distinct from this server.
5. Treat recency=historical as historical; do not present them as the current fault.
6. Explain the significance of technical warnings; do not dump raw messages only.
7. If the evidence is insufficient, say so. Do not invent a diagnosis.
8. Do not add generic recommendations unrelated to the evidence.
9. Be concise. Professional technical language. No markdown headings inside fields.
10. Values like [IP_1] or [USER_2] are redacted placeholders; keep them unchanged.
11. Respond with a single JSON object only.
12. When evidence items are listed, every section that states a finding MUST include
    at least one of those keys (E01, E02, ...) in the sentence it supports."""

REPORT_SCHEMA = {
    "type": "object",
    "properties": {field: {"type": "string"} for field in REPORT_FIELDS},
    "required": list(REPORT_FIELDS),
}

FALLBACK_NOT_LLM = (
    "This is a rule-based fallback report; it was not generated by the language model."
)


def annotate_evidence_item(item: EvidenceItem, collected=None, store=None) -> dict:
    """Evidence dict for the report prompt: computed recency/scope plus source lines."""
    data = item.to_prompt_dict(collected)
    data["recency"] = recency_of(days_before(collected, item.last_seen))
    data["scope"] = scope_of(item.fleet_prevalence)
    refs = []
    if store is not None:
        for chunk_id in list(item.citations)[:4]:
            chunk = store.get(chunk_id)
            if chunk is not None:
                refs.append({"file": chunk.file, "line_range": chunk.line_range})
    data["source_refs"] = refs
    return data


def build_report_prompt(service_tag: str, source_tsr: str, evidence: List[dict], context: dict) -> str:
    if not evidence:
        extra = ("\nNo evidence items were selected from this TSR. Explain that limitation "
                 "in initial_insights and leave the other sections brief. Do not invent faults.\n")
    else:
        extra = ""
    return (
        f"Service tag: {service_tag}\nTSR bundle: {source_tsr}\n"
        f"TSR collected at: {context.get('tsr_collected_at')}\n"
        f"Selection context: {json.dumps(context)}\n"
        f"{extra}\n"
        f"Evidence items ({len(evidence)}):\n{json.dumps(evidence, indent=1)}\n\n"
        "Produce the four-section investigation JSON now."
    )


def fallback_report(extractive: dict) -> dict:
    """Map the rule-based summary into the report object. Never labelled as LLM."""
    summary = str((extractive or {}).get("executive_summary") or "").strip()
    return {
        "initial_insights": summary,
        "change_event_analysis": "",
        "entity_analysis": "",
        "final_report": FALLBACK_NOT_LLM,
    }


def dedupe_report_sections(report: dict) -> dict:
    """Drop paragraphs that already appeared in an earlier section."""
    seen = set()
    out = {}
    for field in REPORT_FIELDS:
        kept = []
        for para in re.split(r"\n+", str(report.get(field) or "")):
            text = para.strip()
            if not text:
                continue
            key = re.sub(r"\s+", " ", text.lower())
            if key in seen:
                continue
            seen.add(key)
            kept.append(text)
        out[field] = "\n\n".join(kept)
    return out
