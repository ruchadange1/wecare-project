const Database = require('better-sqlite3');
const path = require('path');

// Local metadata database. In the next phase this table's data is what
// gets mirrored into Strapi's "Service Upload" collection type.
const db = new Database(path.join(__dirname, 'wecare.db'));

db.exec(`
  CREATE TABLE IF NOT EXISTS service_uploads (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    upload_id             TEXT UNIQUE NOT NULL,
    device_serial_number  TEXT NOT NULL,
    customer_number        TEXT,
    ticket_number         TEXT,
    description           TEXT,
    file_name             TEXT NOT NULL,
    mime_type             TEXT,
    file_size             INTEGER,
    s3_key                TEXT NOT NULL,
    s3_bucket             TEXT NOT NULL,
    s3_url                TEXT NOT NULL,
    upload_status         TEXT DEFAULT 'clean',
    scan_status            TEXT DEFAULT 'pending',
    created_at             TEXT DEFAULT CURRENT_TIMESTAMP
  );
`);

module.exports = db;
