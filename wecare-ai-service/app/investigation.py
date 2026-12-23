"""The automatic investigation pipeline - no user question involved.

  select evidence -> (redact) -> LLM or baseline -> validate citations
  -> (one retry with feedback) -> restore redactions -> assemble -> save

The timeline and affected components are built deterministically from
verified evidence, not written by the LLM, so they cannot be hallucinated.
"""
import json
import logging
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from app import config
from app.citations import (EVIDENCE_SEVERITY_MAP, KEY_IN_TEXT_RE, SEVERITY_ORDER, CitationReport,
                           CitationValidator, needs_retry, report_needs_retry, validate_model_output,
                           validate_narrative_report)
from app.evidence import FleetBaseline, days_before, tsr_collected_at
from app.load_chunks import ChunkStore
from app.redaction import NoRedaction, Redactor
from app.selection import SelectionResult, add_semantic_hits, select_evidence
from app import suggestions as ai_suggestions
from app.summarizer import (LLMError, recency_of, scope_of, SUGGESTION_PROMPT, SUGGESTION_SCHEMA,
                            REPORT_PROMPT, REPORT_SCHEMA, annotate_evidence_item, build_report_prompt,
                            build_user_prompt, call_llm, dedupe_report_sections, extract_json,
                            extractive_summary, fallback_report, model_name)

logger = logging.getLogger(__name__)
SCHEMA_VERSION = "1.0"
SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]")


class InvestigationError(Exception):
    """Raised for requests that cannot be investigated (mapped to HTTP 4xx)."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


class InvestigationEngine:
    def __init__(self, store: ChunkStore, summaries_dir: Optional[Path] = None,
                 ingested_dir: Optional[Path] = None, embedder=None, index_dir: Optional[Path] = None):
        self.store = store
        self.baseline = FleetBaseline(store)
        # Resolved at call time (not import time) so tests/config changes take effect.
        self.summaries_dir = Path(summaries_dir or config.SUMMARIES_DIR)
        self.summaries_dir.mkdir(parents=True, exist_ok=True)
        self.ingested_dir = Path(ingested_dir or config.INGESTED_DIR)
        self.embedder = embedder
        self.index_dir = Path(index_dir) if index_dir else None
        self._semantic_status = "disabled"
        self._semantic_chunks_added = 0
        # Ingestion (background thread) and investigations (request threads) share the store.
        self._lock = threading.RLock()

    def add_tsr(self, chunks, lines, replace: bool = False) -> None:
        """Add a newly parsed TSR: persist it, add it to the store, refresh the fleet baseline."""
        tsr = chunks[0].source_tsr
        with self._lock:
            if self.store.has_tsr(tsr):
                if not replace:
                    raise InvestigationError(f"TSR '{tsr}' is already loaded", 409)
                self.store.remove_tsr(tsr)
            self.ingested_dir.mkdir(parents=True, exist_ok=True)
            target = self.ingested_dir / f"{SAFE_NAME_RE.sub('_', tsr)}.jsonl"
            tmp = target.with_suffix(".tmp")
            tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            tmp.replace(target)
            self.store.add(chunks)
            self.baseline = FleetBaseline(self.store)  # fleet prevalence changes with the fleet
        logger.info("Added TSR %s (%d chunks); fleet now %d TSRs", tsr, len(chunks), len(self.store.datasets()))

    # ------------------------------------------------------------------ helpers
    def resolve_tsr(self, service_tag: str, source_tsr: Optional[str]) -> str:
        tsrs = self.store.tsrs_for(service_tag)
        if not tsrs:
            raise InvestigationError(f"No diagnostic data for service tag '{service_tag}'", 404)
        if source_tsr:
            if source_tsr not in tsrs:
                raise InvestigationError(
                    f"TSR '{source_tsr}' does not belong to service tag '{service_tag}'", 404)
            return source_tsr
        return tsrs[-1]  # TSR names start with TSR<yyyymmddHHMMSS>, so the last is newest

    def _run_model(self, service_tag, tsr, selection: SelectionResult, validator, notes: List[str]):
        collected = tsr_collected_at(tsr)
        self._llm_stats = None
        self._coverage_added = 0
        self._suggestion_report = None
        self._report_source = "fallback"
        self._suggestions_llm_succeeded = False   # suggestions mode: LLM ran without error
        if config.LLM_PROVIDER == "extractive":
            raw = extractive_summary(selection.selected, collected)
            clean = validate_model_output(raw, validator)[0]
            clean["report"] = fallback_report(raw)
            return clean, raw, None

        if config.LLM_ROLE == "suggestions":
            # Findings from the rules (authoritative); the LLM only adds guarded suggestions.
            raw = extractive_summary(selection.selected, collected)
            clean = validate_model_output(raw, validator)[0]
            clean["report"] = fallback_report(raw)
            return self._add_suggestions(clean, selection, collected, service_tag, notes)

        if config.LLM_ROLE != "full":
            # Default: Qwen writes the four-section report; rules keep structured findings.
            return self._generate_report(service_tag, tsr, selection, validator, notes, collected)

        redactor = Redactor() if config.REDACT_BEFORE_LLM else NoRedaction()
        evidence = redactor.redact_obj([i.to_prompt_dict(collected) for i in selection.selected])
        context = {"tsr_collected_at": collected.isoformat() if collected else None,
                   "evidence_items_considered": selection.considered,
                   "routine_events_excluded": selection.excluded_routine}
        messages = [{"role": "user", "content": build_user_prompt(service_tag, tsr, evidence, context)}]

        llm_error = None
        raw = None
        self._llm_stats = {"attempts": 0, "seconds": 0.0}
        for attempt in range(1, config.LLM_MAX_ATTEMPTS + 1):
            self._llm_stats["attempts"] = attempt
            t0 = time.perf_counter()
            try:
                reply = call_llm(messages)
                self._llm_stats["seconds"] += time.perf_counter() - t0
            except LLMError as exc:
                self._llm_stats["seconds"] += time.perf_counter() - t0
                llm_error = str(exc)
                logger.error("LLM call failed (attempt %d): %s", attempt, exc)
                break
            raw = extract_json(reply)
            attempt_validator = CitationValidator(self.store, selection.by_key(), service_tag, tsr)
            clean, report = validate_model_output(raw or {}, attempt_validator)
            if not needs_retry(report, raw):
                validator.report = report
                self._report_source = "llm"
                return self._ensure_coverage(redactor.restore(clean), selection, collected, service_tag, tsr), raw, None
            feedback = ("Your previous answer was not valid JSON." if raw is None else
                        f"These evidence keys were invalid: {report.invalid_keys}. "
                        f"These items had no valid evidence and were dropped: {report.dropped_items}.")
            logger.warning("Attempt %d needs retry: %s", attempt, feedback)
            messages += [{"role": "assistant", "content": reply or ""},
                         {"role": "user", "content": feedback + " Return the corrected JSON only, "
                                                                 "citing only keys from the evidence list."}]
            validator.report = report

        if raw is not None and llm_error is None:
            # Second attempt still had problems: keep only what validated.
            notes.append("Some model statements were removed because their evidence could not be verified.")
            final_validator = CitationValidator(self.store, selection.by_key(), service_tag, tsr)
            clean, report = validate_model_output(raw, final_validator)
            validator.report = report
            self._report_source = "llm"
            return self._ensure_coverage(redactor.restore(clean), selection, collected, service_tag, tsr), raw, None

        notes.append("The LLM was unavailable, so a rule-based summary was produced instead.")
        validator.report = CitationReport()
        raw = extractive_summary(selection.selected, collected)
        clean = validate_model_output(raw, validator)[0]
        clean["report"] = fallback_report(raw)
        return clean, raw, llm_error

    def _generate_report(self, service_tag, tsr, selection: SelectionResult, validator, notes: List[str],
                         collected):
        """LLM writes the four-section narrative. Rule findings stay for traceability.
        Coverage-check prose is never appended to a successful LLM report."""
        rules_raw = extractive_summary(selection.selected, collected)
        clean = validate_model_output(rules_raw, validator)[0]
        clean["report"] = fallback_report(rules_raw)

        redactor = Redactor() if config.REDACT_BEFORE_LLM else NoRedaction()
        evidence = redactor.redact_obj(
            [annotate_evidence_item(item, collected, self.store) for item in selection.selected])
        buckets = {"current_this_server": [], "current_fleet_wide": [], "historical": [], "undated": []}
        for item in selection.selected:
            recency = recency_of(days_before(collected, item.last_seen))
            scope = scope_of(item.fleet_prevalence)
            if recency == "historical":
                buckets["historical"].append(item.key)
            elif recency == "undated":
                buckets["undated"].append(item.key)
            elif scope == "fleet_wide":
                buckets["current_fleet_wide"].append(item.key)
            else:
                buckets["current_this_server"].append(item.key)
        context = {"tsr_collected_at": collected.isoformat() if collected else None,
                   "evidence_items_considered": selection.considered,
                   "routine_events_excluded": selection.excluded_routine,
                   "selected_count": len(selection.selected),
                   **buckets}
        messages = [{"role": "user", "content": build_report_prompt(service_tag, tsr, evidence, context)}]

        llm_error = None
        raw = None
        self._llm_stats = {"attempts": 0, "seconds": 0.0}
        for attempt in range(1, config.LLM_MAX_ATTEMPTS + 1):
            self._llm_stats["attempts"] = attempt
            t0 = time.perf_counter()
            try:
                reply = call_llm(messages, system=REPORT_PROMPT, schema=REPORT_SCHEMA)
                self._llm_stats["seconds"] += time.perf_counter() - t0
            except LLMError as exc:
                self._llm_stats["seconds"] += time.perf_counter() - t0
                llm_error = str(exc)
                logger.error("LLM report failed (attempt %d): %s", attempt, exc)
                break
            raw = extract_json(reply)
            attempt_validator = CitationValidator(self.store, selection.by_key(), service_tag, tsr)
            report = validate_narrative_report(raw, attempt_validator)
            # Issue 3: require valid citations on every attempt including the last one,
            # when evidence items are present. The previous code skipped the check on
            # the final attempt ("attempt < config.LLM_MAX_ATTEMPTS"), allowing a report
            # with zero citations to be labelled as a successful LLM report.
            require_cites = bool(selection.selected)
            evidence_available = bool(selection.selected)
            if not report_needs_retry(raw, report, require_citations=require_cites, 
                                    evidence_available=evidence_available):
                validator.report = attempt_validator.report
                restored = dedupe_report_sections(redactor.restore(report))
                if not any(restored.values()):
                    break
                clean["report"] = restored
                clean["executive_summary"] = restored["initial_insights"]
                clean["limitations"] = [x for x in clean["limitations"]
                                        if "Rule-based summary:" not in x]
                
                # Issue 2 fix: Add section validation to report
                from app.citations import validate_narrative_sections
                section_val = validate_narrative_sections(restored, attempt_validator, evidence_available)
                validator.report.section_validation = section_val
                
                if selection.selected and attempt_validator.report.keys_valid == 0:
                    notes.append("The language model did not cite any selected evidence keys; "
                                 "citation_validation counts model citations only.")
                self._report_source = "llm"
                return clean, raw, None
            feedback = ("Your previous answer was not valid JSON with the four required fields."
                        if raw is None else
                        "Cite at least one provided evidence key (E01, E02, ...) in each section. "
                        "Use only keys from the evidence list.")
            logger.warning("Report attempt %d needs retry: %s", attempt, feedback)
            messages += [{"role": "assistant", "content": reply or ""},
                         {"role": "user", "content": feedback}]

        notes.append("The language model did not produce a usable report, so a rule-based "
                     "fallback summary was used. It was not generated by Qwen.")
        return clean, raw if raw is not None else rules_raw, llm_error or "LLM returned no usable report"

    def _add_suggestions(self, clean: dict, selection: SelectionResult, collected, service_tag, notes):
        """One LLM call for all rule findings; every suggestion passes the guard in
        app/suggestions.py or is removed. Returns (clean, raw, llm_error)."""
        self._suggestion_report = ai_suggestions.SuggestionReport()
        by_key = selection.by_key()
        # Measured: 6 of 7 rejected suggestions were on background signals seen on 80%+ of
        # servers (per-server causes for fleet-wide messages). Only server-specific findings
        # get suggestions; background findings already say "seen on nearly all servers".
        targets = [f for f in clean["findings"]
                   if not all(scope_of(by_key[k].fleet_prevalence) == "fleet_wide" for k in f["evidence_keys"])]
        if not targets:
            return clean, None, None
        redactor = Redactor() if config.REDACT_BEFORE_LLM else NoRedaction()
        prompt = ai_suggestions.build_prompt(service_tag, targets, by_key, collected, redactor)
        messages = [{"role": "user", "content": prompt}]
        raw, llm_error = None, None
        self._llm_stats = {"attempts": 0, "seconds": 0.0}
        for attempt in range(1, config.LLM_MAX_ATTEMPTS + 1):
            self._llm_stats["attempts"] = attempt
            t0 = time.perf_counter()
            try:
                reply = call_llm(messages, system=SUGGESTION_PROMPT, schema=SUGGESTION_SCHEMA)
            except LLMError as exc:
                llm_error = str(exc)
                logger.error("LLM suggestions failed: %s", exc)
                break
            finally:
                self._llm_stats["seconds"] += time.perf_counter() - t0
            raw = extract_json(reply)
            if raw is not None:
                break
            messages += [{"role": "assistant", "content": reply or ""},
                         {"role": "user", "content": "That was not valid JSON. Return the JSON object only."}]
        if llm_error or raw is None:
            notes.append("AI suggestions were unavailable; the rule-based findings are complete.")
            return clean, raw, llm_error or "LLM returned no valid JSON"
        kept, report = ai_suggestions.validate(raw, targets, by_key)
        self._suggestion_report = report
        self._suggestions_llm_succeeded = True   # LLM ran without connection error
        clean["probable_causes"] = redactor.restore(kept)
        clean["limitations"].append(
            "Possible causes are AI suggestions from a local language model and are NOT verified"
            + (f"; {len(report.removed)} suggestion(s) were removed by the safety guard." if report.removed else "."))
        return clean, raw, None

    def _ensure_coverage(self, clean: dict, selection: SelectionResult, collected, service_tag, tsr) -> dict:
        """Coverage guarantee for LLM mode (measured need: a 3B local model reported only
        1-2 findings per server and missed 4 of 11 verified facts). Every rule-based
        finding whose evidence the LLM did not cite at all is added, marked source="rules"."""
        for f in clean["findings"]:
            f["source"] = "llm"
        cited = {k for f in clean["findings"] for k in f["evidence_keys"]}
        # Check item by item: an LLM finding citing one item of a group does not
        # cover the other items in that group (e.g. "redundancy lost" vs "PSU 2 lost input").
        uncovered = [i for i in selection.selected if i.key not in cited]
        rules_raw = extractive_summary(uncovered, collected)
        rules_clean, _ = validate_model_output(
            rules_raw, CitationValidator(self.store, selection.by_key(), service_tag, tsr))
        added = []
        for f in rules_clean["findings"]:
            f["source"] = "rules"
            f["id"] = f"F{len(clean['findings']) + len(added) + 1}"
            added.append(f)
        if added:
            clean["findings"] += added
            covered_steps = {k for s in clean["recommended_next_steps"] for k in s["evidence_keys"]}
            for step in rules_clean["recommended_next_steps"]:
                if any(k in f["evidence_keys"] for f in added for k in step["evidence_keys"]) \
                        and not covered_steps.intersection(step["evidence_keys"]):
                    clean["recommended_next_steps"].append(step)
            clean["executive_summary"] = (clean["executive_summary"].rstrip()
                                          + " Also detected by the rule check - " + rules_raw["executive_summary"]).strip()
            clean["limitations"].append(f"{len(added)} finding(s) were added by the rule-based coverage "
                                        "check because the language model did not report them.")
        self._coverage_added = len(added)
        return clean

    @staticmethod
    def _timeline(cited_items) -> List[dict]:
        # Issue 3 fix: Only include evidence with valid timestamps in timeline
        events = []
        for item in cited_items:
            # Skip items without any date information
            if not item.first_seen and not item.last_seen:
                continue
            if item.first_seen:
                events.append({"timestamp": item.first_seen, "event": item.text.splitlines()[0][:160],
                               "evidence_key": item.key, "note": "first occurrence"})
            if item.last_seen and item.last_seen != item.first_seen and item.occurrences > 1:
                events.append({"timestamp": item.last_seen, "event": item.text.splitlines()[0][:160],
                               "evidence_key": item.key, "note": f"last of {item.occurrences}"})
        return sorted(events, key=lambda e: e["timestamp"])

    def _retrieve_semantic(self, service_tag: str, source_tsr: str, notes: List[str]) -> list:
        """Ticket-scoped embedding search.

        Production behavior (SEMANTIC_RETRIEVAL=true):
          - BGE unavailable → sets _semantic_status='unavailable', records reason, returns [].
            The caller (_investigate) checks this flag and raises InvestigationError so the
            AI job is marked failed rather than silently completing with rule-only evidence.
          - Zero hits after a successful search → valid; _semantic_status='used', returns [].

        Evaluation/test behavior (SEMANTIC_RETRIEVAL=false):
          - Returns [] with status 'disabled'. No failure is recorded or raised.
        """
        self._semantic_status = "disabled"
        self._semantic_chunks_added = 0
        if not config.SEMANTIC_RETRIEVAL:
            return []
        embedder = self.embedder
        err = None
        if embedder is None:
            from app.semantic import get_runtime_embedder
            embedder, err = get_runtime_embedder()
            self.embedder = embedder
        if embedder is None:
            self._semantic_status = "unavailable"
            reason = str(err) if err and err not in ("disabled",) else "BGE model could not be loaded"
            notes.append(f"Semantic retrieval failed — {reason}.")
            return []
        try:
            from app.semantic import INDEX_DIR, SemanticIndex
            # SEMANTIC_MAX_CHUNKS must be > 0 when SEMANTIC_RETRIEVAL=true.
            # Zero or negative means no search would ever run, which is a
            # configuration error — not a valid "disabled" state.
            if config.SEMANTIC_MAX_CHUNKS <= 0:
                self._semantic_status = "unavailable"
                reason = (
                    f"WECARE_SEMANTIC_MAX_CHUNKS={config.SEMANTIC_MAX_CHUNKS} — "
                    "must be > 0 when WECARE_SEMANTIC_RETRIEVAL=true"
                )
                notes.append(f"Semantic retrieval failed — {reason}.")
                return []
            index = SemanticIndex(self.store, embedder, self.index_dir or INDEX_DIR)
            hits = index.retrieve_for_tsr(service_tag, source_tsr)
            self._semantic_status = "used"
            return hits
        except Exception as exc:
            self._semantic_status = "unavailable"
            reason = f"{type(exc).__name__}: {exc}"
            logger.warning("Semantic retrieval failed: %s", reason)
            notes.append(f"Semantic retrieval failed ({reason}).")
            return []

    # --------------------------------------------------------------- public API
    def investigate(self, *args, **kwargs) -> dict:
        with self._lock:
            return self._investigate(*args, **kwargs)

    def _investigate(self, service_tag: str, source_tsr: Optional[str] = None,
                     ticket_number: Optional[str] = None, upload_id: Optional[str] = None,
                     save: bool = True) -> dict:
        started = time.perf_counter()
        service_tag = (service_tag or "").strip().upper()
        if not service_tag:
            raise InvestigationError("service_tag is required")
        tsr = self.resolve_tsr(service_tag, source_tsr)
        notes: List[str] = []
        if not source_tsr and len(self.store.tsrs_for(service_tag)) > 1:
            notes.append(f"Several TSRs exist for {service_tag}; the newest ({tsr}) was investigated.")

        chunks = self.store.chunks_for(service_tag, tsr)
        selection = select_evidence(chunks, self.baseline)
        hits = self._retrieve_semantic(service_tag, tsr, notes)

        # Issue 2: mandatory semantic — fail the AI job if BGE failed in production.
        if config.SEMANTIC_RETRIEVAL and self._semantic_status == "unavailable":
            raise InvestigationError(
                f"Semantic retrieval is mandatory but failed: {notes[-1] if notes else 'unknown reason'}. "
                "Fix the BGE model or set WECARE_SEMANTIC_RETRIEVAL=false for evaluation only.",
                status_code=503,
            )

        if hits:
            self._semantic_chunks_added = add_semantic_hits(
                selection, chunks, [h["chunk_id"] for h in hits])
        evidence_by_key = selection.by_key()
        validator = CitationValidator(self.store, evidence_by_key, service_tag, tsr)
        clean, _raw, llm_error = self._run_model(service_tag, tsr, selection, validator, notes)

        cited_keys = []
        for section in ("findings", "probable_causes", "recommended_next_steps"):
            for entry in clean[section]:
                cited_keys += [k for k in entry["evidence_keys"] if k not in cited_keys]
        for field in (clean.get("report") or {}):
            for key in KEY_IN_TEXT_RE.findall(str(clean["report"].get(field, ""))):
                if key in evidence_by_key and key not in cited_keys:
                    cited_keys.append(key)
        cited_items = [evidence_by_key[k] for k in sorted(cited_keys)]
        
        # Issue 2 fix: Check for sections without valid citations
        section_val = getattr(validator.report, 'section_validation', {})
        if section_val:
            uncited_sections = [
                field for field, val in section_val.items()
                if val.get('has_content') and not val.get('has_citation') and val.get('has_citation') is not None
            ]
            if uncited_sections:
                notes.append(
                    f"These narrative sections lack valid evidence citations: {', '.join(uncited_sections)}. "
                    "They may be speculative or unsupported."
                )

        collected = tsr_collected_at(tsr)
        evidence = []
        for item in cited_items:
            evidence.append({
                "key": item.key,
                "type": item.kind,
                "severity": item.severity,
                "area": item.dimension,
                "component": item.component,
                "message_id": item.message_id,
                "message": item.text,
                "occurrences": item.occurrences,
                "first_seen": item.first_seen,
                "last_seen": item.last_seen,
                "seen_on_other_servers_pct": round(item.fleet_prevalence * 100),
                # Issue 3 fix: Only include last_seen_days if we have a valid date
                # Missing dates must remain null, not defaulted to 0 or other misleading values
                "last_seen_days_before_tsr_collection": days_before(collected, item.last_seen) if item.last_seen else None,
                "references": validator.verified_chunks(item.key),
            })

        # llm_attempted: provider is ollama and we tried to call it (regardless of outcome)
        llm_attempted = config.LLM_PROVIDER != "extractive"
        # llm_used: attempted AND no connection/runtime error
        llm_used = llm_attempted and not llm_error
        # report_source is set by _run_model: "llm" only when a usable validated report was produced.
        report_source = getattr(self, "_report_source", "fallback")
        # A failed LLM must never produce a label that claims AI success.
        llm_report_succeeded = llm_used and report_source == "llm"
        summary_by_llm = llm_used and config.LLM_ROLE == "full"   # LLM wrote findings
        severity_raised: List[str] = []
        
        # Issue 3 fix: Track evidence items with unknown dates
        unknown_date_count = sum(1 for item in cited_items 
                                if not item.last_seen and not item.first_seen)
        if unknown_date_count > 0:
            notes.append(
                f"{unknown_date_count} evidence items lack timestamps and cannot be "
                "classified as historical or current. They appear as 'unknown date' in the report."
            )
        
        # Recency is computed from verified evidence dates, never taken from the model.
        for finding in clean["findings"]:
            labels = {recency_of(days_before(collected, evidence_by_key[k].last_seen))
                      for k in finding["evidence_keys"]}
            finding.setdefault("source", "llm" if summary_by_llm else "rules")
            # Severity is decided by the evidence, not the model: the validator already
            # caps overstatement; here an understated severity is raised to the evidence level.
            evidence_level = max((SEVERITY_ORDER.index(EVIDENCE_SEVERITY_MAP[evidence_by_key[k].severity])
                                  for k in finding["evidence_keys"]), default=0)
            if SEVERITY_ORDER.index(finding["severity"]) < evidence_level:
                severity_raised.append(f"{finding['title'][:60]}: {finding['severity']} -> "
                                       f"{SEVERITY_ORDER[evidence_level]}")
                finding["severity"] = SEVERITY_ORDER[evidence_level]
            finding["recency"] = ("current" if "current" in labels else
                                  "historical" if labels == {"historical"} else "undated")
            # fleet_wide only if EVERY cited item is common across servers
            finding["scope"] = ("fleet_wide" if all(scope_of(evidence_by_key[k].fleet_prevalence) == "fleet_wide"
                                                    for k in finding["evidence_keys"]) else "this_server")

        # Overall severity reflects CURRENT problems only; old events must not
        # make a server look critical today. History is reported separately.
        from app.citations import overall_severity as _max_severity
        clean["overall_severity"] = _max_severity([f for f in clean["findings"] if f["recency"] != "historical"])
        historical_severity = _max_severity([f for f in clean["findings"] if f["recency"] == "historical"])

        components = sorted({i.component for i in cited_items if i.component})
        status = "findings_identified" if clean["findings"] else "no_significant_findings"
        if not clean["executive_summary"]:
            clean["executive_summary"] = (
                "No significant fault evidence was found in this TSR."
                if status == "no_significant_findings" else
                f"{len(clean['findings'])} finding(s) identified; see findings for details.")
        report = clean.get("report") or fallback_report(clean)

        result = {
            "schema_version": SCHEMA_VERSION,
            "investigation_id": str(uuid.uuid4()),
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "service_tag": service_tag,
            "source_tsr": tsr,
            "tsr_collected_at": collected.isoformat() if collected else None,
            "ticket_number": ticket_number,
            "upload_id": upload_id,
            "status": status,
            "overall_severity": clean["overall_severity"],
            "historical_max_severity": historical_severity,
            "executive_summary": clean["executive_summary"],
            "report": report,
            "findings": clean["findings"],
            "probable_causes": clean["probable_causes"],
            "recommended_next_steps": clean["recommended_next_steps"],
            "timeline": self._timeline(cited_items),
            "affected_components": components,
            "evidence": evidence,
            "unclassified_events": [{
                "message_id": i.message_id, "message": i.text.splitlines()[0][:200],
                "occurrences": i.occurrences, "source_file": i.source_file,
                "chunk_ids": list(i.citations)[:2]} for i in selection.unclassified[:20]],
            "limitations": clean["limitations"] + notes + (
                [f"{len(selection.unclassified)} informational event type(s) are neither known-routine nor "
                 "notable; they are listed under unclassified_events for review."]
                if selection.unclassified else []) + (
                ["SEL record times carry no timezone; lifecycle-log times do. Timeline order across "
                 "the two sources is approximate to within a few hours."]
                if any(i.kind == "sel_record" for i in cited_items) else []),
            "method": {
                # Shown on the dashboard so a rule-based summary is never mistaken for AI text.
                "summary_generated_by": (
                    "Rule-based analysis (no LLM)" if not llm_attempted else
                    # Suggestions mode: separate label since report_source is always "fallback"
                    f"Rule-based findings + AI suggestions ({config.LLM_PROVIDER} / {model_name()})"
                    if config.LLM_ROLE == "suggestions" and getattr(self, "_suggestions_llm_succeeded", False) else
                    # LLM was attempted but failed — be explicit, never claim AI success
                    f"Rule-based analysis (Ollama/{model_name()} generation failed)"
                    if not llm_report_succeeded else
                    f"LLM: {config.LLM_PROVIDER} / {model_name()}"
                    + (" + rule-based coverage check" if self._coverage_added else "")
                    if config.LLM_ROLE == "full" else
                    f"LLM report: {config.LLM_PROVIDER} / {model_name()}"
                    + (" [semantic unavailable]" if self._semantic_status == "unavailable" else "")),
                "report_source": report_source if llm_report_succeeded else "fallback",
                "llm_role": config.LLM_ROLE if config.LLM_PROVIDER != "extractive" else None,
                "ai_suggestions": self._suggestion_report.to_dict() if self._suggestion_report else None,
                "llm_provider": config.LLM_PROVIDER,
                "model": model_name(),
                "llm_error": llm_error,
                "llm_attempts": (self._llm_stats or {}).get("attempts", 0),
                "llm_seconds": round((self._llm_stats or {}).get("seconds", 0.0), 1),
                "findings_added_by_rule_check": self._coverage_added,
                "semantic_retrieval": self._semantic_status,
                "semantic_chunks_added": self._semantic_chunks_added,
                "redaction_applied": config.LLM_PROVIDER != "extractive" and config.REDACT_BEFORE_LLM,
                "chunks_in_tsr": len(chunks),
                "evidence_items_built": selection.considered,
                "evidence_items_sent": len(selection.selected),
                "routine_events_excluded": selection.excluded_routine,
                "duration_seconds": round(time.perf_counter() - started, 2),
            },
            "citation_validation": {**validator.report.to_dict(),
                                    "severity_raised_to_evidence": severity_raised},
        }
        if save:
            self.save(result)
        return result

    def _path_for(self, service_tag: str, tsr: str) -> Path:
        return self.summaries_dir / f"{SAFE_NAME_RE.sub('_', service_tag)}__{SAFE_NAME_RE.sub('_', tsr)}.json"

    def save(self, result: dict) -> Path:
        path = self._path_for(result["service_tag"], result["source_tsr"])
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(result, indent=2), encoding="utf-8")
        tmp.replace(path)  # atomic: readers never see a half-written file
        return path

    def load_saved(self, service_tag: str, source_tsr: Optional[str] = None) -> Optional[dict]:
        service_tag = service_tag.strip().upper()
        tsr = self.resolve_tsr(service_tag, source_tsr)
        path = self._path_for(service_tag, tsr)
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))
