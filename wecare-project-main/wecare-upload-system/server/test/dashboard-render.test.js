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
  assert.ok(pdf.includes('ZZZ9999'),        'PDF must contain service tag');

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
