/**
 * Client for the WeCare AI Service (Python/FastAPI).
 *
 * The AI service investigates TSR diagnostic bundles automatically; this module
 * is the only place the backend talks to it. Every call sends the shared
 * X-API-Key and has a timeout, and no call ever throws into the upload flow.
 * Presigned S3 URLs are temporary credentials: they are never logged.
 */
const AI_URL = (process.env.AI_SERVICE_URL || 'http://127.0.0.1:8000').replace(/\/+$/, '');
const AI_KEY = process.env.AI_SERVICE_API_KEY || '';
const TIMEOUT_MS = Number(process.env.AI_SERVICE_TIMEOUT_MS) || 15000;
const ENABLED = (process.env.AI_INVESTIGATION_ENABLED || 'true').toLowerCase() !== 'false';

// Same rule the AI service applies: TSR bundles are named TSR<14 digits>_<SERVICETAG>.pl.zip
const TSR_NAME = /^TSR\d{14}_[A-Za-z0-9]+\.pl\.zip$/i;
const CHUNK_ID = /^[A-Za-z0-9_.-]{1,200}$/;

function isTsrFile(fileName) {
  return TSR_NAME.test(String(fileName || ''));
}

async function call(path, { method = 'GET', body } = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), TIMEOUT_MS);
  try {
    const res = await fetch(AI_URL + path, {
      method,
      headers: { 'Content-Type': 'application/json', ...(AI_KEY ? { 'X-API-Key': AI_KEY } : {}) },
      body: body ? JSON.stringify(body) : undefined,
      signal: controller.signal,
    });
    let data = null;
    try { data = await res.json(); } catch { data = null; }
    return { ok: res.ok, status: res.status, data };
  } catch (err) {
    // Network error or timeout: the AI service is unavailable.
    return { ok: false, status: 503, data: { error: 'AI service unavailable' }, unavailable: true };
  } finally {
    clearTimeout(timer);
  }
}

/** Ask the AI service to download, parse and investigate one uploaded TSR. */
async function requestIngestion({ uploadId, fileName, downloadUrl, ticketNumber, deviceSerialNumber }) {
  return call('/ingest/url', {
    method: 'POST',
    body: {
      upload_id: uploadId,
      file_name: fileName,
      download_url: downloadUrl,
      ticket_number: ticketNumber || null,
      expected_service_tag: deviceSerialNumber || null,
    },
  });
}

/** Local storage mode: send the stored file itself (multipart) instead of a URL. */
async function uploadForIngestion({ uploadId, fileName, filePath, ticketNumber, deviceSerialNumber }) {
  const fs = require('fs');
  const form = new FormData();
  form.append('file', new Blob([fs.readFileSync(filePath)], { type: 'application/zip' }), fileName);
  form.append('upload_id', uploadId);
  if (ticketNumber) form.append('ticket_number', ticketNumber);
  if (deviceSerialNumber) form.append('expected_service_tag', deviceSerialNumber);
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), Math.max(TIMEOUT_MS, 120000));
  try {
    const res = await fetch(AI_URL + '/ingest/upload', {
      method: 'POST', body: form, signal: controller.signal,
      headers: AI_KEY ? { 'X-API-Key': AI_KEY } : {},
    });
    let data = null;
    try { data = await res.json(); } catch { data = null; }
    return { ok: res.ok, status: res.status, data };
  } catch (err) {
    return { ok: false, status: 503, data: { error: 'AI service unavailable' }, unavailable: true };
  } finally {
    clearTimeout(timer);
  }
}

const getJob = (uploadId) => call(`/jobs/${encodeURIComponent(uploadId)}`);
const getInvestigationByTag = (tag) => call(`/investigations/${encodeURIComponent(tag)}`);

function getEvidence(chunkId) {
  if (!CHUNK_ID.test(String(chunkId || ''))) {
    return Promise.resolve({ ok: false, status: 400, data: { error: 'Invalid chunk id' } });
  }
  return call(`/evidence/${encodeURIComponent(chunkId)}`);
}

module.exports = { ENABLED, isTsrFile, requestIngestion, uploadForIngestion, getJob, getInvestigationByTag, getEvidence };
