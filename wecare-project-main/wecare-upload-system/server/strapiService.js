// Mirrors rows from the local SQLite `service_uploads` table into a Strapi
// "Service Upload" collection, using Strapi's REST API + an API token.
//
// This is intentionally "best effort": if Strapi is unreachable or its
// token isn't configured, uploads still succeed against S3 + SQLite (the
// Phase 1 system) - we just log a warning instead of failing the request.
// SQLite stays the source of truth; Strapi is a mirror for the admin UI.

const STRAPI_URL = (process.env.STRAPI_URL || '').replace(/\/+$/, '');
const STRAPI_API_TOKEN = process.env.STRAPI_API_TOKEN || '';
const STRAPI_COLLECTION = 'service-uploads'; // matches pluralName in schema.json

function isConfigured() {
  return Boolean(STRAPI_URL && STRAPI_API_TOKEN);
}

async function strapiFetch(path, options = {}) {
  const res = await fetch(`${STRAPI_URL}${path}`, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${STRAPI_API_TOKEN}`,
      ...(options.headers || {}),
    },
  });
  if (!res.ok) {
    const body = await res.text().catch(() => '');
    throw new Error(`Strapi ${options.method || 'GET'} ${path} -> ${res.status}: ${body}`);
  }
  return res.status === 204 ? null : res.json();
}

// Maps a SQLite `service_uploads` row (snake_case columns) to the
// camelCase attributes on the Strapi content type.
function toStrapiData(row) {
  return {
    uploadId: row.upload_id,
    deviceSerialNumber: row.device_serial_number,
    customerNumber: row.customer_number,
    ticketNumber: row.ticket_number,
    description: row.description,
    fileName: row.file_name,
    mimeType: row.mime_type,
    fileSize: row.file_size,
    s3Key: row.s3_key,
    s3Bucket: row.s3_bucket,
    s3Url: row.s3_url,
    uploadStatus: row.upload_status,
    scanStatus: row.scan_status,
    uploadedAt: row.created_at,
  };
}

async function findEntryIdByUploadId(uploadId) {
  const query = new URLSearchParams({
    'filters[uploadId][$eq]': uploadId,
    'fields[0]': 'id',
  });
  const result = await strapiFetch(`/api/${STRAPI_COLLECTION}?${query.toString()}`);
  return result?.data?.[0]?.id ?? null;
}

/** Create (or update, if it already exists) the Strapi entry for a row. */
async function upsertUpload(row) {
  if (!isConfigured()) {
    console.warn('[strapi] STRAPI_URL / STRAPI_API_TOKEN not set - skipping mirror for', row.upload_id);
    return null;
  }
  try {
    const data = toStrapiData(row);
    const existingId = await findEntryIdByUploadId(row.upload_id);
    if (existingId) {
      return await strapiFetch(`/api/${STRAPI_COLLECTION}/${existingId}`, {
        method: 'PUT',
        body: JSON.stringify({ data }),
      });
    }
    return await strapiFetch(`/api/${STRAPI_COLLECTION}`, {
      method: 'POST',
      body: JSON.stringify({ data }),
    });
  } catch (err) {
    console.error('[strapi] upsert failed:', err.message);
    return null;
  }
}

/** Delete the Strapi entry that mirrors a given upload_id, if one exists. */
async function deleteUpload(uploadId) {
  if (!isConfigured()) return null;
  try {
    const existingId = await findEntryIdByUploadId(uploadId);
    if (!existingId) return null;
    return await strapiFetch(`/api/${STRAPI_COLLECTION}/${existingId}`, { method: 'DELETE' });
  } catch (err) {
    console.error('[strapi] delete failed:', err.message);
    return null;
  }
}

module.exports = { isConfigured, upsertUpload, deleteUpload };
