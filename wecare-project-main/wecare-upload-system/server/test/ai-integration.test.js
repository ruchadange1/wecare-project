/**
 * Tests for the AI-service integration. Uses only Node's built-in test runner:
 *   cd server && node --test test/
 * Express, the database, S3 and Strapi are replaced by small stand-ins, and a
 * fake AI service runs on a local port, so no credentials or network are needed.
 */
const test = require('node:test');
const assert = require('node:assert');
const http = require('node:http');
const Module = require('node:module');

// ---------- fake AI service ----------
const ai = { requests: [], jobs: {}, byTag: {}, evidence: {} };
const aiServer = http.createServer((req, res) => {
  let body = '';
  req.on('data', (c) => { body += c; });
  req.on('end', () => {
    ai.requests.push({ method: req.method, url: req.url, key: req.headers['x-api-key'], body: body ? JSON.parse(body) : null });
    const send = (code, data) => { res.writeHead(code, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(data)); };
    const [, kind, id] = req.url.split('/');
    if (req.method === 'POST' && req.url === '/ingest/url') return send(202, { job_id: JSON.parse(body).upload_id, status: 'queued' });
    if (kind === 'jobs') return ai.jobs[id] ? send(200, ai.jobs[id]) : send(404, { detail: 'Unknown job' });
    if (kind === 'investigations') return ai.byTag[id] ? send(200, ai.byTag[id]) : send(404, { detail: 'none' });
    if (kind === 'evidence') return ai.evidence[id] ? send(200, ai.evidence[id]) : send(404, { detail: 'none' });
    send(404, {});
  });
});

// ---------- stand-ins for express / db / s3 / strapi ----------
const routes = {};
const rows = {};
const stubs = {
  express: { Router: () => {
    const r = {};
    for (const m of ['get', 'post', 'delete']) r[m] = (path, handler) => { routes[`${m.toUpperCase()} ${path}`] = handler; };
    return r;
  } },
  uuid: { v4: () => 'uuid-1' },
  '../db': { prepare: () => ({ get: (id) => rows[id], run: () => {}, all: () => Object.values(rows) }) },
  '../s3Service': {
    createPresignedUploadUrl: async () => 'https://put',
    createPresignedDownloadUrl: async (key) => `https://bucket.s3.ap-south-1.amazonaws.com/${key}?X-Amz-Signature=SECRET`,
    deleteObject: async () => {}, publicUrlFor: (k) => k,
  },
  '../strapiService': { upsertUpload: () => {}, deleteUpload: async () => {} },
};
const originalLoad = Module._load;
Module._load = function (request, ...rest) {
  return Object.prototype.hasOwnProperty.call(stubs, request) ? stubs[request] : originalLoad.call(this, request, ...rest);
};

function fakeRes() {
  return { code: 200, body: null, status(c) { this.code = c; return this; }, json(b) { this.body = b; return this; } };
}
async function callRoute(key, params) {
  const res = fakeRes();
  await routes[key]({ params, body: {} }, res);
  return res;
}

const TSR = 'TSR20260731160128_4PK5MP2.pl.zip';
let uploads;

test.before(async () => {
  await new Promise((r) => aiServer.listen(0, '127.0.0.1', r));
  process.env.AI_SERVICE_URL = `http://127.0.0.1:${aiServer.address().port}`;
  process.env.AI_SERVICE_API_KEY = 'shared-secret';
  uploads = require('../routes/uploads');
  Object.assign(rows, {
    tsr: { upload_id: 'tsr', file_name: TSR, s3_key: 'service-uploads/4PK5MP2/tsr-file', scan_status: 'clean',
           device_serial_number: '4PK5MP2', ticket_number: 'T-1' },
    pdf: { upload_id: 'pdf', file_name: 'manual.pdf', scan_status: 'clean', device_serial_number: '4PK5MP2' },
    pending: { upload_id: 'pending', file_name: TSR, scan_status: 'pending', device_serial_number: '4PK5MP2' },
    old: { upload_id: 'old', file_name: TSR, scan_status: 'clean', device_serial_number: '3CM7MP2' },
    none: { upload_id: 'none', file_name: TSR, scan_status: 'clean', device_serial_number: 'ZZZ0000' },
  });
});
test.after(() => { aiServer.close(); Module._load = originalLoad; });

test('clean TSR triggers ingestion with a presigned URL and the API key', async () => {
  const errors = [];
  const origError = console.error;
  console.error = (...a) => errors.push(a.join(' '));
  try {
    const result = await uploads.triggerAiInvestigation(rows.tsr);
    assert.strictEqual(result.status, 202);
  } finally { console.error = origError; }
  const req = ai.requests.find((r) => r.url === '/ingest/url');
  assert.strictEqual(req.key, 'shared-secret');
  assert.strictEqual(req.body.file_name, TSR);
  assert.strictEqual(req.body.expected_service_tag, '4PK5MP2');
  assert.match(req.body.download_url, /^https:\/\/bucket\.s3\./);
  assert.ok(!errors.join('').includes('SECRET'), 'presigned URL must never be logged');
});

test('non-TSR files are not sent to the AI service', async () => {
  const before = ai.requests.length;
  assert.strictEqual(await uploads.triggerAiInvestigation(rows.pdf), null);
  assert.strictEqual(ai.requests.length, before);
  assert.strictEqual((await callRoute('GET /:uploadId/investigation', { uploadId: 'pdf' })).body.status, 'not_applicable');
});

test('investigation route: scan pending, completed job, fallback by device, not started', async () => {
  assert.strictEqual((await callRoute('GET /:uploadId/investigation', { uploadId: 'pending' })).body.status, 'scan_pending');
  ai.jobs.tsr = { status: 'completed', investigation: { service_tag: '4PK5MP2' } };
  assert.strictEqual((await callRoute('GET /:uploadId/investigation', { uploadId: 'tsr' })).body.status, 'completed');
  ai.byTag['3CM7MP2'] = { service_tag: '3CM7MP2' };
  const fallback = (await callRoute('GET /:uploadId/investigation', { uploadId: 'old' })).body;
  assert.strictEqual(fallback.matched_by, 'device_serial_number');
  assert.strictEqual((await callRoute('GET /:uploadId/investigation', { uploadId: 'none' })).body.status, 'not_started');
  assert.strictEqual((await callRoute('GET /:uploadId/investigation', { uploadId: 'missing' })).code, 404);
});

test('evidence route only returns evidence for the same device', async () => {
  ai.evidence.chunk_1 = { chunk_id: 'chunk_1', service_tag: '4PK5MP2', content: 'x' };
  ai.evidence.chunk_2 = { chunk_id: 'chunk_2', service_tag: '3CM7MP2', content: 'y' };
  assert.strictEqual((await callRoute('GET /:uploadId/evidence/:chunkId', { uploadId: 'tsr', chunkId: 'chunk_1' })).code, 200);
  assert.strictEqual((await callRoute('GET /:uploadId/evidence/:chunkId', { uploadId: 'tsr', chunkId: 'chunk_2' })).code, 403);
  assert.strictEqual((await callRoute('GET /:uploadId/evidence/:chunkId', { uploadId: 'tsr', chunkId: '../../x' })).code, 400);
});

test('AI service down is reported, not thrown', async () => {
  const saved = process.env.AI_SERVICE_URL;
  aiServer.close();
  const res = await callRoute('GET /:uploadId/investigation', { uploadId: 'tsr' });
  assert.strictEqual(res.body.status, 'ai_unavailable');
  process.env.AI_SERVICE_URL = saved;
});
