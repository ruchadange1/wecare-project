const express = require('express');
const { v4: uuidv4 } = require('uuid');
const router = express.Router();
const db = require('../db');
const { createPresignedUploadUrl, createPresignedDownloadUrl, deleteObject, publicUrlFor } = require('../s3Service');
const strapiService = require('../strapiService');
const aiClient = require('../aiClient');
const localStorage = require('../localStorage');

const MAX_SIZE_BYTES = (Number(process.env.MAX_FILE_SIZE_MB) || 10) * 1024 * 1024;

/**
 * AI investigation trigger. Runs after the scan marks a file clean; only TSR
 * bundles are sent. Failures are logged and never affect the upload itself.
 */
async function triggerAiInvestigation(record) {
  if (!aiClient.ENABLED || !record || !aiClient.isTsrFile(record.file_name)) return null;
  try {
    if (localStorage.isLocalMode()) {
      const filePath = localStorage.resolveKey(record.s3_key);
      if (!filePath) throw new Error('stored file path is invalid');
      const result = await aiClient.uploadForIngestion({
        uploadId: record.upload_id,
        fileName: record.file_name,
        filePath,
        ticketNumber: record.ticket_number,
        deviceSerialNumber: record.device_serial_number,
      });
      if (!result.ok) console.error(`AI investigation request failed for ${record.upload_id}: HTTP ${result.status}`);
      return result;
    }
    const downloadUrl = await createPresignedDownloadUrl(record.s3_key);
    const result = await aiClient.requestIngestion({
      uploadId: record.upload_id,
      fileName: record.file_name,
      downloadUrl,
      ticketNumber: record.ticket_number,
      deviceSerialNumber: record.device_serial_number,
    });
    if (!result.ok) console.error(`AI investigation request failed for ${record.upload_id}: HTTP ${result.status}`);
    return result;
  } catch (err) {
    console.error(`AI investigation request failed for ${record.upload_id}: ${err.message}`);
    return null;
  }
}

// Derives a customer number from the device serial number.
// Replace this with a real lookup (device registry / CRM) when available.
function customerNumberFor(serial) {
  let hash = 0;
  for (const ch of serial) hash = (hash * 31 + ch.charCodeAt(0)) % 900;
  return `IND-ENT-${hash + 100}`;
}

/**
 * STEP 1 — Request a presigned S3 upload URL.
 * Body: { deviceSerialNumber, fileName, fileType, fileSize }
 */
router.post('/presign', async (req, res) => {
  try {
    const { deviceSerialNumber, fileName, fileType, fileSize } = req.body;

    if (!deviceSerialNumber || !deviceSerialNumber.trim()) {
      return res.status(400).json({ error: 'Device serial number is required.' });
    }
    if (!fileName) {
      return res.status(400).json({ error: 'A file is required.' });
    }
    if (fileSize && fileSize > MAX_SIZE_BYTES) {
      return res.status(400).json({
        error: `File exceeds the ${process.env.MAX_FILE_SIZE_MB || 10}MB limit.`,
      });
    }

    const uploadId = uuidv4();
    const safeName = fileName.replace(/[^a-zA-Z0-9._-]/g, '_');
    const key = `${process.env.S3_UPLOAD_PREFIX || 'service-uploads'}/${deviceSerialNumber}/${uploadId}-${safeName}`;

    const uploadUrl = await createPresignedUploadUrl({
      key,
      contentType: fileType || 'application/octet-stream',
    });

    res.json({ uploadId, key, uploadUrl, bucket: process.env.S3_BUCKET_NAME });
  } catch (err) {
    console.error('presign error:', err);
    res.status(500).json({ error: 'Could not create an upload URL. Check AWS credentials and bucket configuration.' });
  }
});

/**
 * STEP 2 — Confirm the browser finished uploading to S3, and save metadata.
 * Body: { uploadId, key, deviceSerialNumber, ticketNumber, description, fileName, mimeType, fileSize }
 */
router.post('/confirm', (req, res) => {
  try {
    const {
      uploadId, key, deviceSerialNumber, ticketNumber, description,
      fileName, mimeType, fileSize,
    } = req.body;

    if (!uploadId || !key || !deviceSerialNumber || !fileName) {
      return res.status(400).json({ error: 'Missing required fields to confirm the upload.' });
    }

    const s3Url = publicUrlFor(key);
    const customerNumber = customerNumberFor(deviceSerialNumber);

    db.prepare(`
      INSERT INTO service_uploads
        (upload_id, device_serial_number, customer_number, ticket_number, description,
         file_name, mime_type, file_size, s3_key, s3_bucket, s3_url, upload_status, scan_status)
      VALUES
        (@uploadId, @deviceSerialNumber, @customerNumber, @ticketNumber, @description,
         @fileName, @mimeType, @fileSize, @key, @bucket, @s3Url, 'clean', 'pending')
    `).run({
      uploadId,
      deviceSerialNumber,
      customerNumber,
      ticketNumber: ticketNumber || null,
      description: description || null,
      fileName,
      mimeType: mimeType || null,
      fileSize: fileSize || null,
      key,
      bucket: process.env.S3_BUCKET_NAME,
      s3Url,
    });

    const record = db.prepare('SELECT * FROM service_uploads WHERE upload_id = ?').get(uploadId);
    res.status(201).json(record);

    // Mirror into Strapi (Phase 2). Fire-and-forget: SQLite already has the
    // record and the response has already gone out, so a Strapi hiccup here
    // never blocks or fails the upload itself.
    strapiService.upsertUpload(record);

    // Simulated async malware scan. Swap this for a real pipeline
    // (e.g. S3 event -> Lambda -> ClamAV/GuardDuty Malware Protection) in production.
    setTimeout(() => {
      db.prepare(`UPDATE service_uploads SET scan_status = 'clean' WHERE upload_id = ?`).run(uploadId);
      const updated = db.prepare('SELECT * FROM service_uploads WHERE upload_id = ?').get(uploadId);
      strapiService.upsertUpload(updated);
      // Automatic AI investigation of clean TSR bundles (no user question needed).
      triggerAiInvestigation(updated);
    }, 4000);
  } catch (err) {
    console.error('confirm error:', err);
    res.status(500).json({ error: 'Could not save the upload record.' });
  }
});

/** List all uploads — used by the Admin Panel and Agent Dashboard in the next phase. */
router.get('/', (req, res) => {
  const rows = db.prepare('SELECT * FROM service_uploads ORDER BY created_at DESC').all();
  res.json(rows);
});

/**
 * AI investigation for one upload, for the dashboard drawer.
 * Always answers 200 with a `status` the dashboard can render:
 *   not_applicable | scan_pending | not_started | queued/downloading/validating/
 *   parsing/investigating | completed | failed | ai_unavailable
 */
router.get('/:uploadId/investigation', async (req, res) => {
  const record = db.prepare('SELECT * FROM service_uploads WHERE upload_id = ?').get(req.params.uploadId);
  if (!record) return res.status(404).json({ error: 'Not found.' });
  if (!aiClient.isTsrFile(record.file_name)) {
    return res.json({ status: 'not_applicable', message: 'AI investigation runs on TSR bundles (TSR<date>_<tag>.pl.zip).' });
  }
  if (record.scan_status !== 'clean') return res.json({ status: 'scan_pending' });

  const job = await aiClient.getJob(record.upload_id);
  if (job.unavailable) return res.json({ status: 'ai_unavailable' });
  if (job.ok) return res.json(job.data);

  // No job for this upload (e.g. uploaded before the AI service existed): fall back
  // to the latest investigation for the same device, clearly labelled as such.
  const byTag = await aiClient.getInvestigationByTag(record.device_serial_number);
  if (byTag.ok) {
    return res.json({ status: 'completed', matched_by: 'device_serial_number', investigation: byTag.data });
  }
  return res.json({ status: 'not_started' });
});

/** Re-request the investigation (e.g. the AI service was down at upload time). */
router.post('/:uploadId/investigation/retry', async (req, res) => {
  const record = db.prepare('SELECT * FROM service_uploads WHERE upload_id = ?').get(req.params.uploadId);
  if (!record) return res.status(404).json({ error: 'Not found.' });
  if (!aiClient.isTsrFile(record.file_name)) return res.status(400).json({ error: 'Not a TSR bundle.' });
  const result = await triggerAiInvestigation(record);
  if (!result || !result.ok) return res.status(502).json({ error: 'Could not reach the AI service.' });
  res.status(202).json(result.data);
});

/**
 * Source record behind a citation ("view source"). Only evidence from this
 * upload's own TSR is returned, so one ticket cannot read another's data.
 */
router.get('/:uploadId/evidence/:chunkId', async (req, res) => {
  const record = db.prepare('SELECT * FROM service_uploads WHERE upload_id = ?').get(req.params.uploadId);
  if (!record) return res.status(404).json({ error: 'Not found.' });
  const evidence = await aiClient.getEvidence(req.params.chunkId);
  if (evidence.unavailable) return res.status(503).json({ error: 'AI service unavailable.' });
  if (!evidence.ok) return res.status(evidence.status === 400 ? 400 : 404).json({ error: 'Evidence not found.' });
  if (String(evidence.data.service_tag).toUpperCase() !== String(record.device_serial_number).toUpperCase()) {
    return res.status(403).json({ error: 'Evidence does not belong to this upload.' });
  }
  res.json(evidence.data);
});

/** Delete an upload: removes the S3 object and the database row. */
router.delete('/:uploadId', async (req, res) => {
  try {
    const record = db.prepare('SELECT * FROM service_uploads WHERE upload_id = ?').get(req.params.uploadId);
    if (!record) return res.status(404).json({ error: 'Not found.' });

    await deleteObject(record.s3_key);
    db.prepare('DELETE FROM service_uploads WHERE upload_id = ?').run(req.params.uploadId);
    await strapiService.deleteUpload(req.params.uploadId);
    res.json({ deleted: true });
  } catch (err) {
    console.error('delete error:', err);
    res.status(500).json({ error: 'Could not delete the upload.' });
  }
});

module.exports = router;
module.exports.triggerAiInvestigation = triggerAiInvestigation; // exported for tests
