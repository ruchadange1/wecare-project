// One-off backfill: pushes every existing row in server/wecare.db into
// Strapi. Run this once after you've set STRAPI_URL / STRAPI_API_TOKEN in
// .env, to bring over anything uploaded before Strapi existed. New uploads
// after that mirror automatically (see routes/uploads.js).
//
// Usage:  cd server && node scripts/syncToStrapi.js

require('dotenv').config();
const db = require('../db');
const strapiService = require('../strapiService');

async function main() {
  if (!strapiService.isConfigured()) {
    console.error('STRAPI_URL and/or STRAPI_API_TOKEN are not set in server/.env - aborting.');
    process.exit(1);
  }

  const rows = db.prepare('SELECT * FROM service_uploads ORDER BY created_at ASC').all();
  console.log(`Found ${rows.length} row(s) in wecare.db. Syncing to Strapi...`);

  let ok = 0;
  let failed = 0;
  for (const row of rows) {
    const result = await strapiService.upsertUpload(row);
    if (result) {
      ok += 1;
      process.stdout.write('.');
    } else {
      failed += 1;
      process.stdout.write('x');
    }
  }

  console.log(`\nDone. ${ok} synced, ${failed} failed.`);
  if (failed > 0) {
    console.log('Failed rows were logged above with [strapi] error messages - check STRAPI_URL/STRAPI_API_TOKEN and that the Service Upload content type exists.');
  }
}

main();
