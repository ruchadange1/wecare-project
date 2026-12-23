/**
 * Rendering regression tests for public/ai-investigation.js (v2 layout).
 *
 * Tests verify:
 *  - New structural elements (Diagnostic Overview, Key Findings, Recommended Checks, etc.)
 *  - Historical events are not presented as active faults
 *  - Blocked login attempts do not imply a confirmed breach
 *  - Invalid citations are absent (escaping correctness)
 *  - Existing saved reports still render (backward compatibility)
 *  - Empty / fallback reports render without crashing
 *  - Malicious HTML in log text is escaped
 *  - PDF export contains expected sections in correct order
 *  - Long descriptions wrap safely
 *  - All state transitions render correctly
 */
const test   = require('node:test');
const assert = require('node:assert');
const panel  = require('../../public/ai-investigation.js');
const fixture = require('./fixture-investigation.json');

// ─── A. Core render ──────────────────────────────────────────────────────────

test('completed investigation shows every required structural section', () => {
  const html = panel.renderState(fixture);

  // New layout structural elements
  assert.ok(html.includes('ai2-overview'),          'missing overview section');
  assert.ok(html.includes('Key Findings'),           'missing Key Findings heading');
  assert.ok(html.includes('Recommended Checks'),     'missing Recommended Checks heading');
  assert.ok(html.includes('Supporting Evidence'),    'missing Supporting Evidence section');
  assert.ok(html.includes('Timeline'),               'missing Timeline section');

  // Severity badge
  assert.ok(html.includes('ai2-sev-critical'),       'missing critical severity badge');

  // Finding cards
  assert.ok(html.includes('ai2-finding-card'),       'missing finding cards');
  assert.ok(html.includes('The watchdog timer reset the system'), 'missing watchdog finding');

  // Evidence section
  assert.ok(html.includes('View raw'),               'missing View raw button');
  assert.ok(html.includes('E01'),                    'missing evidence key E01');

  // PDF button
  assert.ok(html.includes('Download Summary (PDF)'), 'missing PDF download button');

  // Warnings
  assert.ok(html.includes('test warning'),           'missing warning text');

  // Method
  assert.ok(html.includes('LLM report: ollama / qwen2.5:3b'), 'missing method label');
});

// ─── B. Historical evidence handling ─────────────────────────────────────────

test('historical findings are labelled as historical — not active or ongoing', () => {
  const html = panel.renderState(fixture);

  // The raidpop crash dump is historical (589 days old)
  assert.ok(html.includes('Historical'),              'missing Historical group label');
  assert.ok(html.includes('ai2-hist-inline'),         'missing historical-event inline warning');
  // Must NOT present it as currently active
  assert.ok(!html.includes('currently crashing'),     'must not say "currently crashing"');
  assert.ok(!html.includes('is now active'),           'must not say "is now active"');
});

test('historical findings group is separate from current findings', () => {
  const html = panel.renderState(fixture);
  // Use group-label markers that are unique to the findings section
  // (the word "Historical" also appears in the overview hist-note banner)
  const iCurrent    = html.indexOf('Current — specific to this server');
  const iBackground = html.indexOf('Current — fleet-wide background');
  // Find "Historical" only inside a group-label div, not in the overview banner
  const groupLabelStart = html.indexOf('ai2-group-label');
  const iHistGroup  = groupLabelStart > -1 ? html.indexOf('Historical', groupLabelStart) : -1;

  assert.ok(iCurrent > -1,   'missing current group label');
  assert.ok(iHistGroup > -1, 'missing historical group label in findings section');
  // Both current and historical groups are inside the findings section
  assert.ok(iHistGroup > iCurrent, 'historical group must appear after current group in findings');
  // Background (fleet-wide) is between current-specific and historical
  if (iBackground > -1) {
    assert.ok(iBackground > iCurrent,  'background group must follow current-specific group');
    assert.ok(iHistGroup  > iBackground, 'historical group must follow background group');
  }
});

test('finding cards for historical events include the historical warning', () => {
  // Build an investigation with a historical-only finding
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  inv.findings = [{
    id: 'F1', title: 'Old crash', area: 'management', severity: 'warning',
    confidence: 'low', description: 'Happened 600 days ago.',
    evidence_keys: ['E03'], recency: 'historical', scope: 'this_server',
  }];
  const html = panel.renderState({ status: 'completed', investigation: inv });
  assert.ok(html.includes('HISTORICAL'), 'missing HISTORICAL label in finding card');
  assert.ok(html.includes('not confirmed as ongoing'), 'missing "not confirmed as ongoing" text');
});

// ─── C. Authentication / breach safety ───────────────────────────────────────

test('blocked login findings do not use breach or intrusion language', () => {
  const html = panel.renderState(fixture);
  const lower = html.toLowerCase();
  // The fixture contains a login-failure finding (F10 with USR0034 events)
  assert.ok(html.includes('Authentication'),          'missing Authentication finding');
  // These dangerous words must not appear in the rendered output
  assert.ok(!lower.includes('security breach'),       'must not say "security breach"');
  assert.ok(!lower.includes('intrusion'),             'must not say "intrusion"');
  assert.ok(!lower.includes('confirmed unauthorized'), 'must not say "confirmed unauthorized"');
  // The safe description should be present
  assert.ok(html.includes('authentication failures do not confirm unauthorized access')
         || html.includes('[USER_1]')
         || html.includes('[IP_1]'),                  'login failure should show placeholder text');
});

test('authentication finding description mentions verification, not breach', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  // Inject an auth finding that could be misread as a breach
  inv.findings = [{
    id: 'F1', title: 'Authentication: Repeated login failures',
    area: 'authentication', severity: 'warning', confidence: 'low',
    description: 'Login attempts blocked for [USER_1] from [IP_1] 138 times. Authentication failures do not confirm unauthorized access.',
    evidence_keys: ['E04'], recency: 'current', scope: 'fleet_wide',
  }];
  const html = panel.renderState({ status: 'completed', investigation: inv });
  // Safe language must be present
  assert.ok(html.includes('Authentication'), 'missing authentication label');
  // Dangerous inferences must not appear
  assert.ok(!html.toLowerCase().includes('breach'), 'must not contain "breach"');
  assert.ok(!html.toLowerCase().includes('intrusion'), 'must not contain "intrusion"');
});

// ─── D. HTML escaping / XSS safety ───────────────────────────────────────────

test('malicious HTML in finding title is escaped', () => {
  const html = panel.renderState(fixture);
  // Fixture F9 title contains <script>alert(1)</script>
  assert.ok(!html.includes('<script>alert(1)</script>'), 'raw script tag must not appear');
  assert.ok(html.includes('&lt;script&gt;'),             'script tag must be HTML-escaped');
});

test('malicious HTML in evidence message is escaped', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  inv.evidence[0].message = '<img src=x onerror=alert(2)>';
  const html = panel.renderState({ status: 'completed', investigation: inv });
  assert.ok(!html.includes('<img src=x'),          'raw img tag must not appear');
  assert.ok(html.includes('&lt;img'),               'img tag must be HTML-escaped');
});

test('log excerpt with script tag is safely rendered', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  inv.evidence[0].references[0].excerpt = '<script>steal(cookie)</script>\nDate: 2026-07-25';
  const html = panel.renderState({ status: 'completed', investigation: inv });
  assert.ok(!html.includes('<script>steal'), 'raw script in excerpt must not appear');
  assert.ok(html.includes('&lt;script&gt;'), 'script in excerpt must be escaped');
});

// ─── E. All state messages ────────────────────────────────────────────────────

test('every non-completed state renders a message', () => {
  const states = ['scan_pending', 'not_applicable', 'not_started', 'queued', 'parsing', 'ai_unavailable'];
  for (const status of states) {
    assert.ok(panel.renderState({ status }).includes('ai2-state'), `missing ai2-state for: ${status}`);
  }
  assert.ok(panel.renderState({ status: 'failed', error: { code: 'invalid_zip', message: 'bad' } }).includes('invalid_zip'));
  assert.ok(panel.renderState(null).includes('Loading'));
  assert.ok(panel.renderState({ status: 'ai_unavailable' }).includes('Retry'));
});

test('device fallback is clearly labelled', () => {
  const html = panel.renderState({ ...fixture, matched_by: 'device_serial_number' });
  assert.ok(html.includes('latest one for the same device'));
});

// ─── F. Fallback / rule-based report ─────────────────────────────────────────

test('rule-based fallback report is clearly labelled', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  inv.method.summary_generated_by = 'Rule-based analysis (no LLM)';
  inv.method.report_source = 'fallback';
  inv.report = {
    initial_insights: 'Specific to this server: CRITICAL The watchdog timer reset the system.',
    change_event_analysis: '',
    entity_analysis: '',
    final_report: 'This is a rule-based fallback report; it was not generated by the language model.',
  };
  const html = panel.renderState({ status: 'completed', investigation: inv });
  assert.ok(html.includes('ai2-fallback-banner'),       'missing fallback banner');
  assert.ok(html.includes('not generated by the language model'), 'missing fallback label text');
  assert.ok(html.includes('Rule-based'),                 'missing Rule-based text');
});

test('failed generation with no findings renders "No significant fault evidence"', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  inv.findings = [];
  inv.executive_summary = '';
  const html = panel.renderState({ status: 'completed', investigation: inv });
  assert.ok(html.includes('No significant fault evidence'), 'missing no-findings message');
});

test('empty report sections do not crash', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  inv.report = { initial_insights: '', change_event_analysis: '', entity_analysis: '', final_report: '' };
  inv.recommended_next_steps = [];
  inv.timeline = [];
  inv.affected_components = [];
  assert.doesNotThrow(() => panel.renderState({ status: 'completed', investigation: inv }));
});

// ─── G. Findings added by rule check ─────────────────────────────────────────

test('findings added by rule check are shown in finding cards', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  inv.method.summary_generated_by = 'LLM: ollama / qwen2.5:3b + rule-based coverage check';
  inv.findings[0].source = 'rules';
  const html = panel.renderState({ status: 'completed', investigation: inv });
  // Rule-tagged finding cards must render
  assert.ok(html.includes('ai2-finding-card'), 'missing finding cards');
  // The method label should reflect the coverage check
  assert.ok(html.includes('rule-based coverage check'), 'missing rule-based coverage label');
});

// ─── H. AI suggestions ───────────────────────────────────────────────────────

test('AI suggestions are shown in a clearly labelled, unexpanded section', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  inv.method.summary_generated_by = 'Rule-based findings + AI suggestions (ollama / qwen2.5:3b)';
  inv.probable_causes = [{
    finding_id: 'F1',
    cause: 'A loose cable <b>may</b> cause this.',
    suggested_check: 'Reseat it.',
    confidence: 'low',
    evidence_keys: ['E01'],
    label: 'AI suggestion - not verified',
    verified: false,
  }];
  const html = panel.renderState({ status: 'completed', investigation: inv });
  assert.ok(html.includes('AI suggestions — not verified'), 'missing AI suggestions label');
  assert.ok(html.includes('Suggested check: Reseat it.'),   'missing suggested check text');
  assert.ok(html.includes('&lt;b&gt;may&lt;/b&gt;'),         'HTML in suggestion must be escaped');
});

// ─── I. PDF export ────────────────────────────────────────────────────────────

test('PDF contains all required sections in correct order', () => {
  const pdf = panel.buildInvestigationPdf(fixture.investigation);
  assert.ok(pdf.startsWith('%PDF-1.4'), 'PDF must start with %PDF-1.4 header');
  assert.ok(pdf.includes('%%EOF'),      'PDF must end with %%EOF');

  // All major sections
  for (const section of ['Diagnostic Overview', 'Key Findings', 'Recommended Checks', 'Evidence References']) {
    assert.ok(pdf.includes(section), `PDF missing section: ${section}`);
  }
  // Content
  assert.ok(pdf.includes('watchdog reset'), 'PDF must contain watchdog reset content');
  // Service tag is now masked for privacy (Issue 1 fix)
  assert.ok(pdf.includes('[REDACTED]'),     'PDF must mask service tags');

  // Historical label
  assert.ok(pdf.includes('HISTORICAL'), 'PDF must label historical findings');

  // Order: Diagnostic Overview before Key Findings before Recommended Checks
  assert.ok(pdf.indexOf('Diagnostic Overview') < pdf.indexOf('Key Findings'),     'Overview must precede Findings');
  assert.ok(pdf.indexOf('Key Findings')        < pdf.indexOf('Recommended Checks'), 'Findings must precede Checks');
});

test('PDF plain text does not contain raw HTML tags', () => {
  const text = panel.reportPlainText(fixture.investigation);
  assert.ok(!/<[a-z]/.test(text), 'plain text for PDF must not contain HTML tags');
});

test('PDF handles special characters safely', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  inv.executive_summary = 'Test (parentheses) and \\backslash and "quotes"';
  const pdf = panel.buildInvestigationPdf(inv);
  assert.ok(pdf.startsWith('%PDF-1.4'), 'PDF must remain valid with special characters');
  assert.ok(pdf.includes('%%EOF'),       'PDF must end with %%EOF');
});

// ─── J. Deduplication of recommended checks ──────────────────────────────────

test('identical recommended checks are deduplicated in the display', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  inv.recommended_next_steps = [
    { step: 'Check cabling for NIC Port 3.',   evidence_keys: ['E02'] },
    { step: 'Check cabling for NIC Port 3.',   evidence_keys: ['E02'] },  // duplicate
    { step: 'Review OS logs at reset time.',    evidence_keys: ['E01'] },
  ];
  const html = panel.renderState({ status: 'completed', investigation: inv });
  // Count occurrences of the step text
  const matches = html.split('Check cabling for NIC Port 3.').length - 1;
  assert.ok(matches === 1, `duplicate step should appear once, got ${matches}`);
});

// ─── K. Responsiveness / long text ───────────────────────────────────────────

test('very long finding descriptions do not contain bare HTML', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  inv.findings[0].description = 'A'.repeat(500) + ' <script>x</script>';
  const html = panel.renderState({ status: 'completed', investigation: inv });
  assert.ok(!html.includes('<script>x</script>'), 'long description with XSS must be escaped');
});

test('missing optional fields do not crash render', () => {
  const minimal = {
    status: 'completed',
    investigation: {
      schema_version: '1.0',
      investigation_id: 'test-id',
      service_tag: 'TEST001',
      source_tsr: 'TSR20260101000000_TEST001.pl.zip',
      overall_severity: 'none',
      executive_summary: 'No issues found.',
      status: 'no_significant_findings',
      findings: [],
      evidence: [],
      recommended_next_steps: [],
      timeline: [],
      affected_components: [],
      limitations: [],
      probable_causes: [],
      method: { summary_generated_by: 'Rule-based analysis (no LLM)', report_source: 'fallback' },
      citation_validation: {},
    },
  };
  assert.doesNotThrow(() => panel.renderState(minimal), 'minimal investigation must not crash');
});

// ─── L. Issue 1: citation validation per factual section ─────────────────────

test('LLM narrative sections without evidence citations show a warning badge', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  // Set report_source to llm so the narrative sections are rendered
  inv.method.report_source = 'llm';
  // Provide a section with no evidence keys cited
  inv.report = {
    initial_insights: 'The server had a watchdog reset (E01).',
    change_event_analysis: 'Events happened over several days with no citation here.',
    entity_analysis: 'The CPU path is implicated (E01).',
    final_report: 'No evidence key cited in this section.',
  };
  const html = panel.renderState({ status: 'completed', investigation: inv });
  // The uncited sections must show the warning badge
  assert.ok(html.includes('ai2-cite-warn'),     'missing citation warning badge for uncited section');
  assert.ok(html.includes('no evidence cited'), 'missing "no evidence cited" label');
  // The cited sections must NOT show the warning
  const countWarn = (html.match(/no evidence cited/g) || []).length;
  // change_event_analysis and final_report have no keys; initial_insights and entity_analysis do
  assert.ok(countWarn >= 2, `expected at least 2 uncited-section warnings, got ${countWarn}`);
});

test('LLM narrative section with valid citation does not show warning badge', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  inv.method.report_source = 'llm';
  inv.report = {
    initial_insights: 'The watchdog reset is confirmed (E01).',
    change_event_analysis: 'Network link down event (E02) followed the reset.',
    entity_analysis: 'CPU path (E01) and NIC (E02).',
    final_report: 'Investigate reset trigger (E01) and NIC cabling (E02).',
  };
  const html = panel.renderState({ status: 'completed', investigation: inv });
  // All sections cite valid keys — no warning should appear
  assert.ok(!html.includes('no evidence cited'), 'must not show citation warning when all sections are cited');
});

test('narrative sections not shown for rule-based fallback report', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  inv.method.report_source = 'fallback';
  inv.report = {
    initial_insights: 'Rule summary.',
    change_event_analysis: '',
    entity_analysis: '',
    final_report: 'This is a rule-based fallback report.',
  };
  const html = panel.renderState({ status: 'completed', investigation: inv });
  // No LLM Narrative Report collapsible for fallback
  assert.ok(!html.includes('LLM Narrative Report'), 'must not show LLM narrative for fallback report');
});

// ─── M. Issue 2: evidence classification uses own fields ─────────────────────

test('old evidence (>180 days) goes to historical group not recent', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  // Add an evidence item that is 589 days old (should be historical)
  // and not referenced by any finding
  inv.findings = []; // clear findings so none influence classification
  const html = panel.renderState({ status: 'completed', investigation: inv });
  // E03 has last_seen_days_before_tsr_collection = 589 — must be in historical group
  const iHistGroup  = html.indexOf('Historical (older than 180 days)');
  const iRecent     = html.indexOf('Recent &amp; server-specific');
  assert.ok(iHistGroup > -1, 'missing "Historical (older than 180 days)" group');
  // E03 must appear after the historical group label, not before it
  const iE03  = html.lastIndexOf('E03');
  assert.ok(iE03 > iHistGroup, 'E03 (589 days old) must appear in historical group');
  // E03 must NOT appear only in the recent group
  const iRecentEnd  = iHistGroup; // everything before the historical heading
  const e03BeforeHist = html.slice(iRecent, iRecentEnd).includes('E03');
  assert.ok(!e03BeforeHist, 'E03 must not be classified as recent evidence');
});

test('fleet-wide evidence (>=80% of servers) goes to fleet-wide group', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  inv.findings = []; // classification must not depend on findings
  const html = panel.renderState({ status: 'completed', investigation: inv });
  // E04 has seen_on_other_servers_pct = 91 — must be fleet-wide
  const iFleet = html.indexOf('Fleet-wide background');
  assert.ok(iFleet > -1, 'missing "Fleet-wide background" group');
  const iE04   = html.lastIndexOf('E04');
  assert.ok(iE04 > iFleet, 'E04 (91% fleet prevalence) must appear in fleet-wide group');
});

test('evidence with null first_seen and no days goes to unknown-date group', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  inv.findings = [];
  // Inject an evidence item with no date signals
  inv.evidence = [{
    key: 'E99', type: 'log_line', severity: 'warning', area: 'other',
    component: null, message_id: null,
    message: 'Undated log entry with no timestamps.',
    occurrences: 1,
    first_seen: null, last_seen: null,
    seen_on_other_servers_pct: 0,
    last_seen_days_before_tsr_collection: null,
    references: [],
  }];
  const html = panel.renderState({ status: 'completed', investigation: inv });
  const iUnknown = html.indexOf('Unknown date');
  assert.ok(iUnknown > -1, 'missing "Unknown date" group for undated evidence');
  const iE99 = html.indexOf('E99');
  assert.ok(iE99 > iUnknown, 'E99 (no dates) must appear in unknown-date group');
});

test('recent evidence stays in the recent group not mixed with historical', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  inv.findings = [];
  const html = panel.renderState({ status: 'completed', investigation: inv });
  // E01: 32 days old, 0% fleet — must be recent
  // E02: 5 days old, 0% fleet — must be recent
  const iRecent = html.indexOf('Recent &amp; server-specific');
  assert.ok(iRecent > -1, 'missing recent group');
  const afterRecent = html.slice(iRecent);
  assert.ok(afterRecent.includes('E01'), 'E01 (32 days, 0% fleet) must be in recent group');
  assert.ok(afterRecent.includes('E02'), 'E02 (5 days, 0% fleet) must be in recent group');
});

// ─── N. Issue 3: severity CSS class allowlist ─────────────────────────────────

test('arbitrary severity value does not inject CSS class name', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  inv.findings[0].severity = 'critical; color: red; --x: 1';
  const html = panel.renderState({ status: 'completed', investigation: inv });
  // The raw string must not appear as a CSS class
  assert.ok(!html.includes('ai2-sev-border-critical; color'), 'severity injection must be blocked');
  // Allowlisted fallback must be used instead
  assert.ok(html.includes('ai2-sev-border-informational'), 'unknown severity must fall back to informational');
});

test('valid severity values produce correct CSS class names', () => {
  for (const [sev, cls] of [
    ['critical',      'ai2-sev-border-critical'],
    ['warning',       'ai2-sev-border-warning'],
    ['informational', 'ai2-sev-border-informational'],
  ]) {
    const inv = JSON.parse(JSON.stringify(fixture.investigation));
    inv.findings = [{ id:'F1', title:'T', area:'other', severity: sev,
      confidence:'low', description:'d', evidence_keys:[], recency:'current', scope:'this_server' }];
    const html = panel.renderState({ status: 'completed', investigation: inv });
    assert.ok(html.includes(cls), `severity '${sev}' must produce class '${cls}'`);
  }
});

test('missing severity defaults to informational CSS class', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  inv.findings[0].severity = undefined;
  const html = panel.renderState({ status: 'completed', investigation: inv });
  assert.ok(html.includes('ai2-sev-border-informational'), 'undefined severity must default to informational');
});

// ─── O. Issue 4: PDF special characters, masking, evidence keys ──────────────

test('PDF section headers use ASCII dashes not box-drawing characters', () => {
  const text = panel.reportPlainText(fixture.investigation);
  // The box-drawing '─' character should NOT appear (it was used in old headers)
  assert.ok(!text.includes('\u2500'), 'box-drawing character must not appear in PDF plain text');
  // The ASCII section headers must still be present
  assert.ok(text.includes('--- Diagnostic Overview ---'), 'ASCII section header must be present');
  assert.ok(text.includes('--- Key Findings ---'),         'Key Findings header must be present');
});

test('em dash and other readable non-ASCII are transliterated in the PDF stream', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  inv.executive_summary = 'Server \u2014 watchdog reset \u2192 check OS logs \u00d7 2';
  // reportPlainText keeps Unicode intact for readability
  const text = panel.reportPlainText(inv);
  assert.ok(text.includes('Server'), 'executive summary must appear in plain text');
  // buildInvestigationPdf converts to PDF stream — no raw Unicode should remain in final bytes
  const pdf = panel.buildInvestigationPdf(inv);
  assert.ok(pdf.startsWith('%PDF-1.4'), 'PDF must start with valid header');
  assert.ok(pdf.includes('%%EOF'),       'PDF must end with %%EOF');
  // The PDF stream must not contain raw Unicode code points above 0x7E
  // (all non-ASCII should have been transliterated or replaced)
  const streamMatch = pdf.match(/stream\n([\s\S]*?)\nendstream/);
  assert.ok(streamMatch, 'PDF must contain at least one content stream');
  const streamContent = streamMatch[1];
  // Check no high-byte characters leaked through (pdfEscape should have handled them)
  assert.ok(!/[\u0080-\uFFFF]/.test(streamContent), 'PDF stream must contain only ASCII bytes');
});

test('PDF plain text masks redacted user and IP identifiers', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  // E04 message contains [USER_1] and [IP_1]
  const text = panel.reportPlainText(inv);
  // Raw numbered placeholders should be masked
  assert.ok(!text.includes('[USER_1]'),     'raw [USER_1] must be masked in PDF');
  assert.ok(!text.includes('[IP_1]'),       'raw [IP_1] must be masked in PDF');
  assert.ok(text.includes('[USER-REDACTED]'), 'USER placeholder must become [USER-REDACTED]');
  assert.ok(text.includes('[IP-REDACTED]'),   'IP placeholder must become [IP-REDACTED]');
});

test('evidence reference keys are retained in PDF plain text', () => {
  const text = panel.reportPlainText(fixture.investigation);
  // All evidence keys must appear in the Evidence References section
  for (const key of ['E01', 'E02', 'E03', 'E04']) {
    assert.ok(text.includes(key), `evidence key ${key} must appear in PDF text`);
  }
  assert.ok(text.includes('--- Evidence References ---'), 'Evidence References section must be present');
});

test('PDF buildInvestigationPdf produces valid structure after transliteration', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  inv.executive_summary = 'Reset event \u2014 32 days before TSR \u2192 check logs';
  const pdf = panel.buildInvestigationPdf(inv);
  assert.ok(pdf.startsWith('%PDF-1.4'), 'PDF must start with valid header');
  assert.ok(pdf.includes('%%EOF'),       'PDF must end with %%EOF');
  // Transliterated content must appear
  assert.ok(pdf.includes('--'),          'em dash must be transliterated in PDF');
});

test('PDF does not expose raw numbered sensitive placeholders', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  const pdf = panel.buildInvestigationPdf(inv);
  // The fixture has [USER_1] and [IP_1] in E04 — must be masked
  assert.ok(!pdf.includes('[USER_1]'), 'raw [USER_1] must not appear in PDF output');
  assert.ok(!pdf.includes('[IP_1]'),   'raw [IP_1] must not appear in PDF output');
});

// ── Fix 5: PDF privacy - mask sensitive filenames ───────────────────────────

test('PDF masks TSR filenames but preserves evidence keys and line ranges', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  // Add a reference with TSR filename
  inv.evidence[0].references[0].source_file = 'TSR20260731161146_3CLDMP2.pl.zip';
  inv.evidence[0].references[0].line_range = '100-120';
  const text = panel.reportPlainText(inv);
  
  // Service tag in filename must be masked
  assert.ok(!text.includes('3CLDMP2'), 'service tag in TSR filename must be masked');
  assert.ok(text.includes('TSR...[REDACTED].pl.zip'), 'masked TSR filename must appear');
  
  // Evidence keys and line ranges must be preserved
  assert.ok(text.includes('E01'), 'evidence key must be preserved');
  assert.ok(text.includes('lines 100-120'), 'line range must be preserved');
});

test('PDF masks directory paths in source filenames', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  inv.evidence[0].references[0].source_file = '/var/log/customer-acme/idrac.log';
  const text = panel.reportPlainText(inv);
  
  // Customer identifier in path must be masked
  assert.ok(!text.includes('customer-acme'), 'customer identifier in path must be masked');
  assert.ok(text.includes('/.../idrac.log'), 'generic path with basename must appear');
});

test('maskFilename handles various path formats', () => {
  // TSR filenames (standalone)
  assert.strictEqual(
    panel.maskFilename('TSR20260731161146_3CLDMP2.pl.zip'),
    'TSR...[REDACTED].pl.zip'
  );
  
  // TSR filenames within paths
  assert.strictEqual(
    panel.maskFilename('/data/uploads/TSR20260731161146_3CLDMP2.pl.zip'),
    '/data/uploads/TSR...[REDACTED].pl.zip'
  );
  
  // Unix paths with service tags
  assert.strictEqual(
    panel.maskFilename('/var/log/3CLDMP2/idrac/file.txt'),
    '/var/.../file.txt'
  );
  
  // Windows paths with service tags (expect backslash separators)
  assert.strictEqual(
    panel.maskFilename('C:\\Logs\\3CLDMP2\\Debug\\file.txt'),
    'C:\\Logs\\...\\file.txt'
  );
  
  // Simple filenames (no path) are not over-masked
  assert.ok(
    panel.maskFilename('curr_lclog.xml').includes('curr_lclog.xml'),
    'simple filename should be preserved'
  );
});

test('PDF completely masks service tags in all contexts', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  inv.service_tag = '3CLDMP2';
  inv.source_tsr = 'TSR20260731161146_3CLDMP2.pl.zip';
  inv.executive_summary = 'Server 3CLDMP2 experienced issues.';
  inv.findings[0].description = 'On device 3CLDMP2 we found errors.';
  
  const text = panel.reportPlainText(inv);
  
  // Service tag must not appear anywhere in PDF
  const tagCount = (text.match(/3CLDMP2/g) || []).length;
  assert.strictEqual(tagCount, 0, 'service tag must be completely redacted from PDF');
  
  // Should contain redaction markers
  assert.ok(text.includes('[REDACTED]'), 'PDF should contain redaction markers');
});

test('PDF preserves evidence keys while masking other identifiers', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  inv.findings[0].description = 'Error on 3CLDMP2. See E01 and E02.';
  
  const text = panel.reportPlainText(inv);
  
  // Evidence keys must be preserved
  assert.ok(text.includes('E01'), 'E01 must be preserved');
  assert.ok(text.includes('E02'), 'E02 must be preserved');
  
  // Service tag must be masked
  assert.ok(!text.includes('3CLDMP2'), 'service tag must be masked');
});
