/**
 * Tests for STORAGE_MODE=local (uploads stored on this machine instead of S3).
 * Real s3Service, localStorage and aiClient code runs; only express/db/uuid/strapi and the
 * AWS SDK are stand-ins, and a fake AI service listens on a local port.
 */
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const http = require('node:http');
const Module = require('node:module');

const storageDir = fs.mkdtempSync(path.join(os.tmpdir(), 'wecare-local-'));
process.env.STORAGE_MODE = 'local';
process.env.LOCAL_STORAGE_DIR = storageDir;
process.env.PUBLIC_API_BASE = 'http://localhost:4000';
process.env.AI_SERVICE_API_KEY = 'shared-secret';

const received = [];
const aiServer = http.createServer((req, res) => {
  const chunks = [];
  req.on('data', (c) => chunks.push(c));
  req.on('end', () => {
    received.push({ url: req.url, key: req.headers['x-api-key'], type: req.headers['content-type'] || '',
                    body: Buffer.concat(chunks).toString('latin1') });
    res.writeHead(202, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ job_id: 'x', status: 'queued' }));
  });
});

const routes = {};
const stubs = {
  express: { Router: () => {
    const r = {};
    for (const m of ['get', 'post', 'delete']) r[m] = (p, h) => { routes[`${m.toUpperCase()} ${p}`] = h; };
    return r;
  } },
  uuid: { v4: () => 'upload-uuid-1' },
  '../db': { prepare: () => ({ get: () => undefined, run: () => {}, all: () => [] }) },
  '../strapiService': { upsertUpload: () => {}, deleteUpload: async () => {} },
  '@aws-sdk/client-s3': { S3Client: class { async send() { throw new Error('S3 must not be called in local mode'); } },
                          PutObjectCommand: class {}, GetObjectCommand: class {}, DeleteObjectCommand: class {} },
  '@aws-sdk/s3-request-presigner': { getSignedUrl: async () => { throw new Error('S3 must not be called in local mode'); } },
};
const originalLoad = Module._load;
Module._load = function (request, ...rest) {
  return Object.prototype.hasOwnProperty.call(stubs, request) ? stubs[request] : originalLoad.call(this, request, ...rest);
};

let uploads, local;
const TSR = 'TSR20260731160128_4PK5MP2.pl.zip';

test.before(async () => {
  await new Promise((r) => aiServer.listen(0, '127.0.0.1', r));
  process.env.AI_SERVICE_URL = `http://127.0.0.1:${aiServer.address().port}`;
  local = require('../localStorage');
  uploads = require('../routes/uploads');
});
test.after(() => { aiServer.close(); Module._load = originalLoad; fs.rmSync(storageDir, { recursive: true, force: true }); });

const fakeRes = () => ({ code: 200, body: null, status(c) { this.code = c; return this; }, json(b) { this.body = b; return this; }, end() { return this; } });

test('presign returns a signed local URL and never calls S3', async () => {
  const res = fakeRes();
  await routes['POST /presign']({ body: { deviceSerialNumber: '4PK5MP2', fileName: TSR, fileType: 'application/zip', fileSize: 1000 } }, res);
  assert.strictEqual(res.code, 200);
  assert.match(res.body.uploadUrl, /^http:\/\/localhost:4000\/api\/local-storage\?key=.+&expires=\d+&signature=[0-9a-f]{64}$/);
  assert.strictEqual(res.body.key, `service-uploads/4PK5MP2/upload-uuid-1-${TSR}`);
});

test('a valid signed upload is stored; tampered, expired and unsigned uploads are refused', () => {
  const url = new URL(local.createUploadUrl('service-uploads/X1/a-file.zip'));
  const q = Object.fromEntries(url.searchParams);
  const body = Buffer.from('zipbytes');
  const ok = fakeRes(); local.handleUpload({ query: q, body }, ok);
  assert.strictEqual(ok.code, 200);
  assert.strictEqual(fs.readFileSync(path.join(storageDir, 'service-uploads/X1/a-file.zip')).toString(), 'zipbytes');

  const bad = (query, b = body) => { const r = fakeRes(); local.handleUpload({ query, body: b }, r); return r.code; };
  assert.strictEqual(bad({ ...q, key: 'service-uploads/X1/other.zip' }), 403);           // key tampered
  assert.strictEqual(bad({ ...q, signature: 'a'.repeat(64) }), 403);                       // wrong signature
  assert.strictEqual(bad({ ...q, expires: String(Math.floor(Date.now() / 1000) - 10) }), 403); // expired
  assert.strictEqual(bad({}), 403);                                                        // unsigned
  assert.strictEqual(bad(q, Buffer.alloc(0)), 400);                                        // empty body
});

test('storage keys cannot escape the storage folder', () => {
  for (const key of ['../evil.zip', 'a/../../evil.zip', '/etc/passwd', 'a\\b.zip', '', null]) {
    assert.strictEqual(local.resolveKey(key), null, String(key));
  }
  assert.ok(local.resolveKey('service-uploads/X/ok.zip').startsWith(storageDir));
});

test('a clean TSR is sent to the AI service as a multipart file with the API key', async () => {
  const key = `service-uploads/4PK5MP2/up-1-${TSR}`;
  const full = local.resolveKey(key);
  fs.mkdirSync(path.dirname(full), { recursive: true });
  fs.writeFileSync(full, 'PK-fake-zip-bytes');
  const result = await uploads.triggerAiInvestigation({
    upload_id: 'up-1', file_name: TSR, s3_key: key, ticket_number: 'T-5', device_serial_number: '4PK5MP2' });
  assert.strictEqual(result.status, 202);
  const req = received.find((r) => r.url === '/ingest/upload');
  assert.strictEqual(req.key, 'shared-secret');
  assert.match(req.type, /^multipart\/form-data/);
  for (const piece of [`filename="${TSR}"`, 'PK-fake-zip-bytes', 'name="upload_id"', 'up-1', 'name="expected_service_tag"', '4PK5MP2']) {
    assert.ok(req.body.includes(piece), `missing ${piece}`);
  }
});

test('a stored-path problem is logged, not thrown', async () => {
  const errors = []; const orig = console.error; console.error = (...a) => errors.push(a.join(' '));
  try {
    const r = await uploads.triggerAiInvestigation({ upload_id: 'up-2', file_name: TSR, s3_key: '../escape.zip', device_serial_number: 'X' });
    assert.strictEqual(r, null);
  } finally { console.error = orig; }
  assert.ok(errors.some((e) => e.includes('stored file path is invalid')));
});
