/**
 * Local storage mode (STORAGE_MODE=local): stores uploads in a folder on this
 * machine instead of S3, so the full upload -> AI investigation -> dashboard flow
 * runs on one laptop without AWS credentials (demo / development).
 *
 * The upload page is unchanged: /presign returns a signed local URL instead of an
 * S3 URL, and the browser PUTs the file there exactly as it would to S3.
 * Upload URLs are HMAC-signed and expire after 5 minutes. Keys are confined to
 * LOCAL_STORAGE_DIR (no path traversal). Downloads are disabled in this mode.
 */
const crypto = require('crypto');
const fs = require('fs');
const path = require('path');

const STORAGE_DIR = path.resolve(process.env.LOCAL_STORAGE_DIR || path.join(__dirname, 'local-uploads'));
const PUBLIC_BASE = (process.env.PUBLIC_API_BASE || `http://localhost:${process.env.PORT || 4000}`).replace(/\/+$/, '');
// A fresh random secret per server start is fine: upload URLs only live 5 minutes.
const SECRET = process.env.LOCAL_STORAGE_SECRET || crypto.randomBytes(32).toString('hex');
const URL_TTL_SECONDS = 300;

function isLocalMode() {
  return (process.env.STORAGE_MODE || 's3').toLowerCase() === 'local';
}

function sign(key, expires) {
  return crypto.createHmac('sha256', SECRET).update(`${key}\n${expires}`).digest('hex');
}

function verify(key, expires, signature) {
  if (!key || !expires || !signature || Number(expires) < Math.floor(Date.now() / 1000)) return false;
  const expected = Buffer.from(sign(key, expires));
  const given = Buffer.from(String(signature));
  return expected.length === given.length && crypto.timingSafeEqual(expected, given);
}

/** Absolute path for a storage key, or null if the key tries to leave the folder. */
function resolveKey(key) {
  if (typeof key !== 'string' || !key || key.includes('..') || key.includes('\\') || key.startsWith('/')) return null;
  const full = path.resolve(STORAGE_DIR, key);
  return full.startsWith(STORAGE_DIR + path.sep) ? full : null;
}

function createUploadUrl(key) {
  const expires = Math.floor(Date.now() / 1000) + URL_TTL_SECONDS;
  const query = `key=${encodeURIComponent(key)}&expires=${expires}&signature=${sign(key, expires)}`;
  return `${PUBLIC_BASE}/api/local-storage?${query}`;
}

function publicUrlFor(key) {
  // Shown in the dashboard; downloads are deliberately disabled in local mode.
  return `local://${key}`;
}

function deleteFile(key) {
  const full = resolveKey(key);
  if (full && fs.existsSync(full)) fs.unlinkSync(full);
}

/** Express handler for PUT /api/local-storage (body = raw file bytes). */
function handleUpload(req, res) {
  const { key, expires, signature } = req.query || {};
  if (!verify(key, expires, signature)) return res.status(403).json({ error: 'Upload URL is invalid or expired.' });
  const full = resolveKey(key);
  if (!full) return res.status(400).json({ error: 'Invalid storage key.' });
  if (!Buffer.isBuffer(req.body) || req.body.length === 0) return res.status(400).json({ error: 'Empty upload.' });
  fs.mkdirSync(path.dirname(full), { recursive: true });
  fs.writeFileSync(full, req.body);
  res.status(200).end();
}

module.exports = { isLocalMode, createUploadUrl, publicUrlFor, deleteFile, resolveKey, verify, handleUpload, STORAGE_DIR };
