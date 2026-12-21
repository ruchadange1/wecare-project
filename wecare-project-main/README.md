# WeCare Service Data System

An internal system for collecting customer service uploads (device diagnostics, logs,
photos, etc.), storing them securely, and giving support agents an admin view and an
AI assistant to work with that data.

**Pipeline:** Customer upload form → AWS S3 (file) + SQLite (metadata) → mirrored into
Strapi (admin CMS) → Support Agent Dashboard with an AI chatbot, both reading from the
same data.

---

## Repo structure

```
wecare-project/
├── wecare-upload-system/     # Node/Express API + both frontend pages
│   ├── public/
│   │   ├── index.html        # Customer-facing upload form
│   │   └── dashboard.html    # Support Agent Dashboard + AI chat panel
│   └── server/
│       ├── index.js          # Express app entrypoint
│       ├── db.js             # SQLite setup (wecare.db, gitignored)
│       ├── s3Service.js      # Presigned S3 upload/delete helpers
│       ├── strapiService.js  # Mirrors SQLite rows into Strapi
│       ├── routes/
│       │   ├── uploads.js    # /api/uploads (create/list/delete)
│       │   └── chat.js       # /api/chat (AI assistant)
│       ├── scripts/
│       │   └── syncToStrapi.js  # One-off backfill into Strapi
│       └── .env.example
│
└── wecare-cms/                # Strapi admin CMS (mirror of the upload data)
    └── src/api/service-upload/  # Content type: schema + controller/route/service
```

---

## Prerequisites

Every collaborator needs, installed locally:

- **Node.js 18+** (check with `node -v` — native `fetch` is used, so anything older
  will break `strapiService.js` and `chat.js`)
- **npm** (comes with Node)
- **Git**
- Your own **AWS account** with an S3 bucket, or access to the shared one
- An **Anthropic API key** ([console.anthropic.com](https://console.anthropic.com)) for
  the AI chatbot

None of these are shared through git — see [Environment variables](#environment-variables) below.

---

## First-time setup

Clone the repo, then set up each of the three pieces below. You'll end up running
**three separate processes** in three terminals whenever you work on this locally.

### 1. Backend API (`wecare-upload-system/server`)

```bash
cd wecare-upload-system/server
npm install
cp .env.example .env
```

Open `.env` and fill in real values (see the table below), then:

```bash
npm run dev
```

You should see `WeCare Upload API running on http://localhost:4000`. Confirm it's
alive by opening `http://localhost:4000/health` in a browser — you should get
`{"ok":true}`.

### 2. Frontend (`wecare-upload-system/public`)

In a **second terminal**:

```bash
cd wecare-upload-system/public
npx serve . -p 5500
```

- Customer upload form: `http://localhost:5500`
- Support Agent Dashboard: `http://localhost:5500/dashboard.html`

**Always open these through `http://localhost:5500/...` in the address bar.** Do not
double-click `dashboard.html` or `index.html` in File Explorer — opening it as a local
`file://` path causes CORS errors, since the backend only trusts requests coming from
`http://localhost:5500`.

### 3. Strapi CMS (`wecare-cms`)

In a **third terminal**:

```bash
cd wecare-cms
npm install
npm run develop
```

This opens `http://localhost:1337/admin`. First time only: create your own admin
account (each collaborator has their own local Strapi instance and admin login — this
isn't shared).

The **Service Upload** content type should already exist under Content-Type Builder
(it's committed to the repo as JSON/TS files). If it's missing, see
[Troubleshooting](#troubleshooting) below.

You'll also need an API token for the backend to talk to Strapi:
**Settings → API Tokens → Create new API Token** → type **Full access** → copy it into
`server/.env` as `STRAPI_API_TOKEN`.

### 4. Backfill existing data into Strapi (optional, one-off)

If `wecare.db` already has rows from before Strapi was configured:

```bash
cd wecare-upload-system/server
node scripts/syncToStrapi.js
```

New uploads after that sync into Strapi automatically — no need to re-run this
regularly.

---

## Environment variables

`server/.env` (copy from `server/.env.example`, never commit the real file):

| Variable | Where to get it |
|---|---|
| `PORT` | Leave as `4000` unless it conflicts with something else on your machine |
| `CORS_ORIGIN` | Leave as `http://localhost:5500` unless you serve the frontend elsewhere |
| `AWS_REGION`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | From your AWS IAM user (ask the project owner if using a shared bucket) |
| `S3_BUCKET_NAME` | The bucket name — must have a CORS rule allowing `http://localhost:5500` |
| `STRAPI_URL` | `http://localhost:1337` (each collaborator runs their own local Strapi) |
| `STRAPI_API_TOKEN` | Generate your own from your local Strapi admin → Settings → API Tokens |
| `ANTHROPIC_API_KEY` | Your own key from console.anthropic.com |
| `ANTHROPIC_MODEL` | Defaults to a Claude Sonnet model — check [docs.claude.com/en/docs/about-claude/models](https://docs.claude.com/en/docs/about-claude/models) if it stops working |

**Never commit `.env`.** It's already in `.gitignore`. If you think a real key ever got
pushed, rotate it immediately (generate a new one) rather than just deleting it from a
later commit — it stays in git history otherwise.

---

## Troubleshooting

**Dashboard says "API not reachable" / CORS error in console mentioning `origin 'null'`**
You opened `dashboard.html` as a local file instead of through the server. Use
`http://localhost:5500/dashboard.html`, not a double-clicked file.

**`Cannot find module 'dotenv'` (or any other module) on `npm run dev`**
You skipped `npm install` in that folder, or it didn't finish. Run it again and wait
for it to complete before starting the server.

**New uploads aren't appearing in Strapi**
1. Check `STRAPI_URL` / `STRAPI_API_TOKEN` are set in `server/.env` and the backend was
   restarted after editing it.
2. Check the backend terminal for a line starting with `[strapi]` right when you
   upload — it'll say exactly what went wrong.
3. Test the route directly: open `http://localhost:1337/api/service-uploads` in a
   browser. `403 Forbidden` means the route exists (expected without a token — good).
   `404 Not Found` means the route isn't registered at all.

**`/api/service-uploads` returns 404 even though the content type shows up in Strapi's
Content Manager**
This is a Strapi TypeScript project — the controller/route/service files under
`wecare-cms/src/api/service-upload/{controllers,routes,services}/` must be `.ts`, not
`.js`. If you ever recreate this content type by hand, make sure those three files use:
```ts
import { factories } from '@strapi/strapi';
export default factories.createCoreController('api::service-upload.service-upload');
// (swap createCoreController for createCoreRouter / createCoreService as appropriate)
```

**AI chat panel shows an error**
Check `ANTHROPIC_API_KEY` is set in `server/.env` and the backend was restarted. Also
confirm your Anthropic account has billing/credits set up — API usage isn't covered by
a Claude.ai subscription.

---

## Contributing

- Don't push directly to `main` — branch off, open a Pull Request, get it reviewed by
  another collaborator.
- Never commit `.env`, `node_modules/`, `wecare.db`, or Strapi's `.tmp/`/`.cache/`
  folders — they're already gitignored, but double-check `git status` before your
  first commit on a new machine.
- If you add new environment variables, update `.env.example` (not `.env`) so everyone
  else knows they need to set it too, and add a row to the table above.
