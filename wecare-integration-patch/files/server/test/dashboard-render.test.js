/** Rendering tests for public/ai-investigation.js (fixture built from a synthetic TSR). */
const test = require('node:test');
const assert = require('node:assert');
const panel = require('../../public/ai-investigation.js');
const fixture = require('./fixture-investigation.json');

test('completed investigation shows every required part', () => {
  const html = panel.renderState(fixture);
  for (const text of ['Rule-based analysis (no LLM)', 'Current — specific to this server', 'Current — background',
    'Historical', 'Recommended next steps', 'Timeline', 'Limitations', 'Affected components',
    'View source', 'Citations verified', 'test warning', 'The watchdog timer reset the system']) {
    assert.ok(html.includes(text), `missing: ${text}`);
  }
});

test('all API text is escaped (no HTML injection)', () => {
  const html = panel.renderState(fixture);
  assert.ok(!html.includes('<script>alert(1)</script>'));
  assert.ok(html.includes('&lt;script&gt;alert(1)&lt;/script&gt;'));
});

test('every non-completed state renders a message', () => {
  const states = ['scan_pending', 'not_applicable', 'not_started', 'queued', 'parsing', 'ai_unavailable'];
  for (const status of states) assert.ok(panel.renderState({ status }).includes('ai-state'), status);
  assert.ok(panel.renderState({ status: 'failed', error: { code: 'invalid_zip', message: 'bad' } }).includes('invalid_zip'));
  assert.ok(panel.renderState(null).includes('Loading'));
  assert.ok(panel.renderState({ status: 'ai_unavailable' }).includes('Retry'));
});

test('device fallback is clearly labelled', () => {
  const html = panel.renderState({ ...fixture, matched_by: 'device_serial_number' });
  assert.ok(html.includes('latest one for the same device'));
});

test('in LLM mode, findings added by the rule check are tagged', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  inv.method.summary_generated_by = 'LLM: ollama / qwen2.5:3b + rule-based coverage check';
  inv.findings[0].source = 'rules';
  const html = panel.renderState({ status: 'completed', investigation: inv });
  assert.ok(html.includes('added by rule check'));
  assert.ok(html.includes('LLM: ollama / qwen2.5:3b'));
});

test('AI suggestions are shown in their own, clearly labelled section', () => {
  const inv = JSON.parse(JSON.stringify(fixture.investigation));
  inv.method.summary_generated_by = 'Rule-based findings + AI suggestions (ollama / qwen2.5:3b)';
  inv.probable_causes = [{ finding_id: 'F1', cause: 'A loose cable <b>may</b> cause this.', suggested_check: 'Reseat it.',
    confidence: 'low', evidence_keys: ['E01'], label: 'AI suggestion - not verified', verified: false }];
  const html = panel.renderState({ status: 'completed', investigation: inv });
  assert.ok(html.includes('AI suggestions — not verified'));
  assert.ok(html.includes('Suggested check: Reseat it.'));
  assert.ok(html.includes('&lt;b&gt;may&lt;/b&gt;'));  // escaped
});
