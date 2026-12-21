# WeCare Service Data Upload — Phase 1 (connected to AWS S3)

This is the first piece of the WeCare system: the **upload portal** wired to a
real **Node.js/Express backend**, which stores files in **AWS S3** and saves
metadata in a local **SQLite** database (`server/wecare.db`).

Architecture:

```
Browser (public/index.html)
   │  1. POST /api/uploads/presign   →  ask backend for a presigned S3 URL
   │  2. PUT file directly to S3     →  browser uploads straight to S3 (fast, no size limit through your server)
   │  3. POST /api/uploads/confirm   →  backend saves metadata to SQLite
   ▼
Express API (server/)  ──────────────►  AWS S3 bucket
   │
   ▼
SQLite (server/wecare.db)   ← this table is what gets mirrored into
                                Strapi in Phase 2, and read by the
                                Support Agent dashboard in Phase 3
```

Credentials never touch the browser — only the backend holds your AWS keys,
and it only ever hands out short-lived (5 minute) signed URLs.

---

## 1. Create the S3 bucket

1. In the AWS Console → S3 → **Create bucket**.
   - Name: e.g. `wecare-service-uploads` (must be globally unique — adjust if taken)
   - Region: pick one close to you, e.g. `ap-south-1` (Mumbai)
   - Keep "Block all public access" **ON** — the app never needs the bucket to be public; it uses presigned URLs.

2. Open the bucket → **Permissions → CORS** → paste this (adjust `AllowedOrigins`
   to wherever you serve `public/index.html` from):

```json
[
  {
    "AllowedHeaders": ["*"],
    "AllowedMethods": ["PUT", "GET"],
    "AllowedOrigins": ["http://localhost:5500"],
    "ExposeHeaders": ["ETag"],
    "MaxAgeSeconds": 3000
  }
]
```

## 2. Create an IAM user for the backend

Create an IAM user with **programmatic access only** (no console login), and
attach a policy scoped to just this bucket:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["s3:PutObject", "s3:GetObject", "s3:DeleteObject"],
      "Resource": "arn:aws:s3:::wecare-service-uploads/*"
    }
  ]
}
```

Save the generated **Access Key ID** and **Secret Access Key** — you'll need them next.

## 3. Configure the backend

```bash
cd server
cp .env.example .env
```

Edit `server/.env`:

```
PORT=4000
CORS_ORIGIN=http://localhost:5500

AWS_REGION=ap-south-1
AWS_ACCESS_KEY_ID=<your access key>
AWS_SECRET_ACCESS_KEY=<your secret key>
S3_BUCKET_NAME=wecare-service-uploads
S3_UPLOAD_PREFIX=service-uploads

MAX_FILE_SIZE_MB=10
```

## 4. Run it

```bash
cd server
npm install
npm run dev
```

You should see:
```
WeCare Upload API running on http://localhost:4000
```

The SQLite file `server/wecare.db` is created automatically on first run —
that's your local database.

## 5. Serve the upload form

Any static file server works. From the `public/` folder:

```bash
npx serve . -p 5500
```

Open `http://localhost:5500`. You should see a green **"API connected"**
badge in the top right. If it's red, check that the backend is running and
`CORS_ORIGIN` in `.env` matches the URL you're loading the page from.

## 6. Test it

Fill in a device serial number, attach a small file, and submit. You'll see:
- an upload progress bar (real S3 upload progress)
- a success message with the file's live S3 URL

Check your S3 bucket console — the file will be there under
`service-uploads/<serial-number>/...`.

---

## API reference

| Method | Path                        | Purpose                                   |
|--------|------------------------------|--------------------------------------------|
| POST   | `/api/uploads/presign`       | Get a presigned S3 upload URL              |
| POST   | `/api/uploads/confirm`       | Save metadata after a successful S3 upload |
| GET    | `/api/uploads`               | List all uploads (used by later phases)    |
| DELETE | `/api/uploads/:uploadId`     | Delete the S3 object + database row        |
| GET    | `/health`                    | Health check                               |

---

## Phase 2 — mirror into Strapi

SQLite stays the source of truth (Phase 1 keeps working exactly as before,
even if Strapi is down). Every time `/api/uploads/confirm` writes a row, the
backend now also pushes it into a Strapi **Service Upload** collection type,
so you get the same data browsable in Strapi's Content Manager.

### 1. Create the Strapi project (needs internet - run this yourself)

```bash
npx create-strapi-app@latest wecare-cms --quickstart
```

This opens `http://localhost:1337/admin` and has you create an admin
account.

### 2. Add the Service Upload content type

The easiest way is with the **Content-Type Builder** in the Strapi admin:
create a collection type called `Service Upload` with these fields (see
`strapi-content-type/.../schema.json` in this project for the exact spec):

| Field | Type | Notes |
|---|---|---|
| `uploadId` | Text | Required, **Unique** |
| `deviceSerialNumber` | Text | Required |
| `customerNumber` | Text | |
| `ticketNumber` | Text | |
| `description` | Long text | |
| `fileName` | Text | Required |
| `mimeType` | Text | |
| `fileSize` | Number (integer) | |
| `s3Key` | Text | Required |
| `s3Bucket` | Text | Required |
| `s3Url` | Text | Required |
| `uploadStatus` | Enumeration | `clean`, `flagged`, `quarantined` — default `clean` |
| `scanStatus` | Enumeration | `pending`, `clean`, `infected` — default `pending` |
| `uploadedAt` | Datetime | |

Alternatively, skip the UI: stop Strapi, copy this project's
`strapi-content-type/src/api/service-upload/` folder into your Strapi
project's `src/api/service-upload/`, then `npm run develop` again - Strapi
will pick up the content type on boot.

Either way, open **Settings → Users & Permissions → Roles → Public** (or
just use the API token below) and make sure the collection is reachable.

### 3. Create an API token

In the Strapi admin: **Settings → API Tokens → Create new API Token**.
- Name: `wecare-backend`
- Token type: **Full access**
- Copy the token - Strapi only shows it once.

### 4. Configure the backend

Add to `server/.env` (see `.env.example`):

```
STRAPI_URL=http://localhost:1337
STRAPI_API_TOKEN=<the token you just copied>
```

Restart the backend (`npm run dev`). No new dependencies needed - it uses
Node's built-in `fetch`.

### 5. Backfill anything uploaded before Strapi existed

```bash
cd server
node scripts/syncToStrapi.js
```

This pushes every existing row from `wecare.db` into Strapi (updating
instead of duplicating if a row with that `uploadId` is already there).

### 6. Try it

Upload a file through `public/index.html` as before, then check Strapi's
**Content Manager → Service Upload** - the entry should appear within a
second or two. Deleting an upload from the Admin Panel API also deletes the
mirrored Strapi entry.

If `STRAPI_URL`/`STRAPI_API_TOKEN` aren't set, or Strapi isn't running,
uploads still succeed against S3 + SQLite exactly as in Phase 1 - the
backend just logs a `[strapi] ...` warning and moves on.

## What's next

Phase 1–3 are all built. There's nothing queued up next — if you want
something else added (auth on the dashboard, email notifications, a
different chatbot provider, etc.), just ask.

---

## Phase 3 — Support Agent dashboard + AI chatbot

`public/dashboard.html` is a second page (separate from the customer-facing
upload form) for support agents: a searchable/filterable table of every
upload, a detail drawer per record, delete, and an AI chat panel that
answers questions using the same data.

### 1. Get an Anthropic API key

Sign up / log in at [console.anthropic.com](https://console.anthropic.com) →
**Settings → API Keys → Create Key**.

### 2. Configure the backend

Add to `server/.env` (see `.env.example`):

```
ANTHROPIC_API_KEY=<your key>
ANTHROPIC_MODEL=claude-sonnet-4-5-20250929
```

`ANTHROPIC_MODEL` defaults to a Claude Sonnet model - if your account has
access to a different/newer model, check
[docs.claude.com/en/docs/about-claude/models](https://docs.claude.com/en/docs/about-claude/models)
and swap the model string. No new npm packages are needed - it calls the
Anthropic API directly with Node's built-in `fetch`.

Restart the backend (`npm run dev`) after saving `.env`.

### 3. Open the dashboard

With the backend (`:4000`) already running from Phase 1, serve `public/`
the same way you did for the upload form:

```bash
cd public
npx serve . -p 5500
```

Open `http://localhost:5500/dashboard.html`.

### 4. How it works

- The table reads from `GET /api/uploads` (same endpoint as before) and
  filters/searches entirely client-side.
- Clicking a row opens a detail drawer with the full record, a link to the
  file in S3, and an **"Ask AI about this"** button.
- The chat panel posts to `POST /api/chat` with your message, a short
  history, and (if you clicked "Ask AI about this" or otherwise have a
  record focused) an `uploadId`. The backend pulls the matching row(s)
  straight from `wecare.db`, hands them to Claude as context, and returns
  the reply - the model never invents data outside what's in SQLite.
- With nothing focused, the assistant is given the 30 most recent uploads,
  so general questions like *"anything still pending scan?"* work too.
- If `ANTHROPIC_API_KEY` isn't set, the dashboard and table still work fine
  - only the chat panel shows an error.

Note: `public/dashboard.html` has no login of its own - it's meant to sit
behind whatever internal auth/VPN your support team already uses before you
put it anywhere agents outside your team can reach.
