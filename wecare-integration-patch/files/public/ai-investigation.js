/**
 * AI Investigation panel for the dashboard drawer.
 * Shows the automatic investigation of a TSR upload: no question is typed.
 * All text from the API is HTML-escaped before display.
 */
(function (root) {
  const PROCESSING = ['queued', 'downloading', 'validating', 'parsing', 'investigating'];
  const SEV_CLASS = { critical: 'ai-sev-critical', warning: 'ai-sev-warning', informational: 'ai-sev-info', none: 'ai-sev-none' };

  function esc(v) {
    return String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }
  const sev = (s) => `<span class="ai-sev ${SEV_CLASS[s] || 'ai-sev-info'}">${esc(s || 'unknown')}</span>`;
  const day = (t) => (t ? esc(String(t).slice(0, 10)) : '');

  function message(kind, text, retry) {
    return `<div class="ai-state ai-state-${kind}">${esc(text)}${retry ? ' <button class="ai-retry" data-ai-retry="1">Retry</button>' : ''}</div>`;
  }

  function renderState(payload) {
    const s = payload && payload.status;
    if (!payload) return message('loading', 'Loading AI investigation…');
    if (s === 'not_applicable') return message('muted', payload.message || 'AI investigation applies to TSR bundles only.');
    if (s === 'scan_pending') return message('loading', 'Waiting for the security scan to finish…');
    if (s === 'ai_unavailable') return message('error', 'The AI service is not reachable right now.', true);
    if (s === 'not_started') return message('muted', 'No AI investigation exists for this upload yet.', true);
    if (PROCESSING.includes(s)) return message('loading', `Investigating automatically… (${s})`);
    if (s === 'failed') {
      const err = payload.error || {};
      return message('error', `Investigation failed: ${err.message || 'unknown error'}${err.code ? ` [${err.code}]` : ''}`, true);
    }
    if (s === 'completed' && payload.investigation) return renderInvestigation(payload.investigation, payload);
    return message('error', 'Unexpected response from the AI service.');
  }

  function renderEvidence(inv, keys) {
    const byKey = Object.fromEntries((inv.evidence || []).map((e) => [e.key, e]));
    return keys.map((k) => byKey[k]).filter(Boolean).map((e) => `
      <div class="ai-evidence">
        <div class="ai-evidence-head">${esc(e.key)} · ${esc(e.type)} · ${esc(e.occurrences)}×
          ${e.first_seen ? ` · ${day(e.first_seen)}${e.last_seen && e.last_seen !== e.first_seen ? ` → ${day(e.last_seen)}` : ''}` : ''}
          ${e.seen_on_other_servers_pct != null ? ` · on ${esc(e.seen_on_other_servers_pct)}% of other servers` : ''}</div>
        <div class="ai-evidence-msg">${esc(e.message)}</div>
        ${(e.references || []).map((r) => `
          <div class="ai-ref">
            <div class="ai-ref-meta mono">${esc(r.source_file)} · lines ${esc(r.line_range)}${r.timestamp ? ` · ${esc(r.timestamp)}` : ''}</div>
            <pre class="ai-excerpt">${esc(r.excerpt)}</pre>
            <button class="ai-source" data-ai-source="${esc(r.chunk_id)}">View source (${esc(r.chunk_id)})</button>
            <pre class="ai-source-body" data-ai-source-body="${esc(r.chunk_id)}" hidden></pre>
          </div>`).join('')}
      </div>`).join('');
  }

  function renderFinding(inv, f) {
    const llmMode = String(((inv.method || {}).summary_generated_by) || '').startsWith('LLM');
    return `
      <details class="ai-finding">
        <summary>${sev(f.severity)} <span class="ai-finding-title">${esc(f.title)}</span>${f.source === 'rules' && llmMode ? ' <span class="ai-tag">added by rule check</span>' : ''}</summary>
        <div class="ai-finding-body">
          <div>${esc(f.description)}</div>
          <div class="ai-meta">Confidence: <b>${esc(f.confidence)}</b> · ${esc(f.recency)} · ${f.scope === 'fleet_wide' ? 'seen on nearly all servers' : 'specific to this server'} · evidence ${esc((f.evidence_keys || []).join(', '))}</div>
          ${renderEvidence(inv, f.evidence_keys || [])}
        </div>
      </details>`;
  }

  function section(title, findings, inv, hint) {
    if (!findings.length) return '';
    return `<div class="ai-section"><div class="ai-section-title">${esc(title)}${hint ? ` <span class="ai-hint">${esc(hint)}</span>` : ''}</div>
      ${findings.map((f) => renderFinding(inv, f)).join('')}</div>`;
  }

  function renderInvestigation(inv, payload) {
    const findings = inv.findings || [];
    const current = findings.filter((f) => f.recency !== 'historical' && f.scope !== 'fleet_wide');
    const background = findings.filter((f) => f.recency !== 'historical' && f.scope === 'fleet_wide');
    const historical = findings.filter((f) => f.recency === 'historical');
    const method = (inv.method || {}).summary_generated_by || 'unknown method';
    const warnings = [...((payload && payload.warnings) || [])];
    if (payload && payload.matched_by === 'device_serial_number') {
      warnings.push('No investigation exists for this specific upload; showing the latest one for the same device.');
    }
    return `
      <div class="ai-panel">
        <div class="ai-header">
          ${sev(inv.overall_severity)}
          <span class="ai-method">${esc(method)}</span>
        </div>
        ${inv.historical_max_severity && inv.historical_max_severity !== 'none' ? `<div class="ai-meta">Current severity shown above; historical events reached ${sev(inv.historical_max_severity)}</div>` : ''}
        <div class="ai-meta">TSR ${esc(inv.source_tsr)} · collected ${day(inv.tsr_collected_at)} · generated ${day(inv.generated_at)}</div>
        ${warnings.map((w) => `<div class="ai-warning">${esc(w)}</div>`).join('')}
        <div class="ai-summary">${esc(inv.executive_summary)}</div>
        ${findings.length ? '' : '<div class="ai-state ai-state-muted">No significant fault evidence found.</div>'}
        ${section('Current — specific to this server', current, inv)}
        ${section('Current — background', background, inv, 'seen on nearly all servers; weak evidence alone')}
        ${section('Historical', historical, inv, 'older than 180 days')}
        ${(inv.affected_components || []).length ? `<div class="ai-section"><div class="ai-section-title">Affected components</div>
          <div>${inv.affected_components.map((c) => `<span class="ai-chip mono">${esc(c)}</span>`).join(' ')}</div></div>` : ''}
        ${(inv.probable_causes || []).length ? `<div class="ai-section ai-suggestions"><div class="ai-section-title">AI suggestions — not verified
          <span class="ai-hint">possible causes from a local language model; check before acting</span></div>
          <ul class="ai-steps">${inv.probable_causes.map((c) => `<li><b>${esc(c.finding_id || '')}</b> ${esc(c.cause)}
            ${c.suggested_check ? `<div class="ai-meta">Suggested check: ${esc(c.suggested_check)}</div>` : ''}
            <span class="ai-hint">confidence ${esc(c.confidence)} · evidence ${esc((c.evidence_keys || []).join(', '))}</span></li>`).join('')}</ul></div>` : ''}
        ${(inv.recommended_next_steps || []).length ? `<div class="ai-section"><div class="ai-section-title">Recommended next steps</div>
          <ol class="ai-steps">${inv.recommended_next_steps.map((s) => `<li>${esc(s.step)} <span class="ai-hint">${esc((s.evidence_keys || []).join(', '))}</span></li>`).join('')}</ol></div>` : ''}
        ${(inv.timeline || []).length ? `<details class="ai-section"><summary class="ai-section-title">Timeline (${inv.timeline.length})</summary>
          <ul class="ai-timeline">${inv.timeline.map((t) => `<li><span class="mono">${esc(t.timestamp)}</span> ${esc(t.event)} <span class="ai-hint">${esc(t.note)} · ${esc(t.evidence_key)}</span></li>`).join('')}</ul></details>` : ''}
        <details class="ai-section"><summary class="ai-section-title">Limitations &amp; validation</summary>
          <ul>${(inv.limitations || []).map((l) => `<li>${esc(l)}</li>`).join('')}</ul>
          <div class="ai-meta">Citations verified: ${esc((inv.citation_validation || {}).keys_valid)} of ${esc((inv.citation_validation || {}).keys_cited_by_model)} ·
          evidence items: ${esc((inv.method || {}).evidence_items_sent)} from ${esc((inv.method || {}).chunks_in_tsr)} records</div>
        </details>
      </div>`;
  }

  /** Loads, renders and (while processing) polls the investigation for one upload. */
  function load(container, upload, apiBase) {
    container.dataset.uploadId = upload.upload_id;
    const base = `${apiBase}/api/uploads/${encodeURIComponent(upload.upload_id)}`;
    const stillShown = () => container.isConnected && container.dataset.uploadId === upload.upload_id;

    async function refresh() {
      if (!stillShown()) return;
      let payload;
      try {
        const res = await fetch(`${base}/investigation`);
        payload = res.ok ? await res.json() : { status: 'failed', error: { message: `HTTP ${res.status}` } };
      } catch (e) {
        payload = { status: 'ai_unavailable' };
      }
      if (!stillShown()) return;
      container.innerHTML = renderState(payload);
      if (PROCESSING.includes(payload.status) || payload.status === 'scan_pending') setTimeout(refresh, 4000);
    }

    container.onclick = async (event) => {
      const retry = event.target.closest('[data-ai-retry]');
      if (retry) {
        container.innerHTML = renderState({ status: 'queued' });
        await fetch(`${base}/investigation/retry`, { method: 'POST' }).catch(() => {});
        setTimeout(refresh, 1500);
        return;
      }
      const btn = event.target.closest('[data-ai-source]');
      if (!btn) return;
      const id = btn.getAttribute('data-ai-source');
      const body = btn.parentElement.querySelector('[data-ai-source-body]');
      if (!body.hidden) { body.hidden = true; return; }
      body.hidden = false;
      body.textContent = 'Loading source…';
      try {
        const res = await fetch(`${base}/evidence/${encodeURIComponent(id)}`);
        const data = await res.json();
        body.textContent = res.ok ? `${data.file} (lines ${data.line_range})\n\n${data.content}` : (data.error || 'Not available');
      } catch (e) {
        body.textContent = 'Could not load the source record.';
      }
    };

    container.innerHTML = renderState(null);
    refresh();
  }

  const api = { load, renderState, renderInvestigation, escapeHtml: esc };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.AIInvestigation = api;
})(typeof window !== 'undefined' ? window : globalThis);
