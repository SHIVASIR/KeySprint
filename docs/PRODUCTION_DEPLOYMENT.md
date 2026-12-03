# KeySprint Production Deployment Guide

This guide covers deploying **KeySprint — Type Faster. Go Further.** safely into a free-tier-friendly production environment (Render Blueprint recommended, or self-hosted Docker Compose + HTTPS reverse proxy).

---

## 1. Required Accounts and Services

### Recommended Free-Tier Cloud Stack (Render Blueprint)
- **GitHub Account** (`https://github.com/SHIVASIR/KeySprint`) for CI/CD via `.github/workflows/ci.yml` and Render auto-deploy integration.
- **Render Account** (`https://render.com`) for:
  - **Static Site (`keysprint-web`)**: React + Vite + TypeScript bundle served globally over HTTPS.
  - **Web Service (`keysprint-api`)**: Python 3.12 FastAPI + Uvicorn backend (`--workers 1`).
  - **Managed PostgreSQL (`keysprint-db`)** *(or external permanent free PostgreSQL on **Neon** or **Supabase**, recommended if you want to avoid Render Free PostgreSQL's 30-day DB expiry)*.
- **Optional Free Redis** (**Upstash Redis** or Render Key Value) if you need distributed rate-limit counters across container restarts (`REDIS_URL`).
- **Optional Custom Domain + DNS (e.g., Cloudflare)** if you want `app.<domain>` and `api.<domain>` under the same parent site (recommended to avoid third-party cookie restrictions in strict browsers).

### Alternative Self-Hosted Stack (VPS / Homelab)
- Any Linux host running **Docker Engine + Docker Compose**, behind **Caddy**, **Nginx**, or **Traefik** terminating TLS (`HTTPS`).

---

## 2. Database Setup

### Option A: Render Managed PostgreSQL (`render.yaml` default)
1. `render.yaml` provisions `keysprint-db` (`databaseName: keysprint`, `user: keysprint`, `plan: free`) and injects `DATABASE_URL` automatically into `keysprint-api`.
2. `backend/app/core/database.py` automatically normalizes `postgres://` and `postgresql://` connection strings to `postgresql+psycopg://` with `pool_pre_ping=True`.

> **Render Free Database Warning:** Render's free PostgreSQL tier expires 30 days after creation unless upgraded, or recreated with restored backups. For long-lived free production data without 30-day resets, use Option B below.

### Option B: External Permanent Free PostgreSQL (Neon / Supabase)
1. Create a PostgreSQL 16 database in Neon or Supabase and copy the TLS-enabled connection string (`postgresql://...sslmode=require`).
2. In Render (`keysprint-api` -> **Environment**), set `DATABASE_URL` to that connection string instead of a Render Free DB.

### Backups
- Schedule logical backups regularly:
  ```bash
  pg_dump "$DATABASE_URL" --format=custom --no-owner -f keysprint_backup.dump
  ```

---

## 3. Backend Deployment (`keysprint-api`)

`render.yaml` defines the backend service in `backend/`:
- **Runtime:** Python (`PYTHON_VERSION=3.12.8`)
- **Build Command:** `pip install -r requirements.txt`
- **Start Command:** `alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- **Health Check Path:** `/health` (verifies FastAPI + `SELECT 1` database connectivity; returns `200 OK` or `503 Service Unavailable`)

> **Important Concurrency Rule:** Keep Uvicorn on a single worker process (`--workers 1`, the default in `uvicorn app.main:app`). `RaceConnectionManager` tracks active WebSocket connections and room countdown tasks in process memory; multi-worker Uvicorn without Redis Pub/Sub will split room broadcasts across processes.

### Generating a Cryptographically Strong `SECRET_KEY`
Never use any placeholder key in production (`Settings.validate_production_security` rejects known placeholder keys or keys shorter than 32 characters at startup). Generate a fresh secret:
```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```
On Render Blueprint, `SECRET_KEY` uses `generateValue: true` automatically.

---

## 4. Frontend Deployment (`keysprint-web`)

`render.yaml` defines the frontend Static Site in `frontend/`:
- **Build Command:** `npm ci && npm run build`
- **Publish Directory:** `dist`
- **Rewrite Rule:** `/*` -> `/index.html` (ensures React Router deep links such as `/arena`, `/leaderboard`, `/u/alice` work on page reload)

### Build-Time API Origin
Set `VITE_API_BASE_URL` on the frontend service to your deployed backend origin with **no trailing slash**, e.g.:
```text
https://keysprint-api.onrender.com
```
In Docker Compose (`docker-compose.yml`), leave `VITE_API_BASE_URL=` empty so `frontend/nginx.conf` proxies `/api/*`, WebSockets, and `/health` under the same origin.

> Because `VITE_API_BASE_URL` is embedded at Vite build time, **trigger a manual rebuild of `keysprint-web` after changing `VITE_API_BASE_URL`**. Never place private secrets in `VITE_*` variables.

---

## 5. Environment Variable Configuration

### Backend (`keysprint-api`)
| Variable | Required in Prod | Example / Value | Notes |
| --- | --- | --- | --- |
| `ENVIRONMENT` | Yes | `production` | Enforces strong `SECRET_KEY` and `COOKIE_SECURE=true` at startup |
| `SECRET_KEY` | Yes | `<48+ char random secret>` | Signs `HttpOnly` session cookies, CSRF tokens, and challenge tokens |
| `DATABASE_URL` | Yes | `postgresql://...` | PostgreSQL 16 connection URI (`postgres://` auto-normalized to `postgresql+psycopg://`) |
| `CORS_ORIGINS` | Yes | `https://keysprint-web.onrender.com` | Comma-separated exact allowed frontend origins (**never `*`**) |
| `COOKIE_SECURE` | Yes | `true` | Mandatory `true` in production (`https://`) |
| `COOKIE_SAMESITE` | Yes | `none` (split-origin) or `lax` (same-site) | Use `none` when frontend and API are on different `.onrender.com` domains |
| `COOKIE_DOMAIN` | Optional | `.yourdomain.com` | Only set when frontend & API share a custom parent domain |
| `TRUSTED_PROXY_CIDRS` | Yes | `10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,127.0.0.1/32,::1/128` | Only peers inside these CIDRs may supply `X-Forwarded-For` |
| `REDIS_URL` | Optional | `rediss://...` | Distributed rate limiting; falls back cleanly to in-memory if omitted |
| `PYTHON_VERSION` | Recommended | `3.12.8` | Matches GitHub Actions CI runtime |
| `RATE_LIMIT_REQUESTS` | Optional | `120` | Default per-window limit ceiling |
| `RATE_LIMIT_WINDOW_SECONDS` | Optional | `60` | Sliding window duration in seconds |

### Frontend (`keysprint-web`)
| Variable | Value | Notes |
| --- | --- | --- |
| `VITE_API_BASE_URL` | `https://keysprint-api.onrender.com` (Render) or empty `""` (Nginx proxy) | Rebuild frontend whenever changed |

---

## 6. GitHub Integration & CI/CD

1. `.github/workflows/ci.yml` runs three jobs on every push and pull request targeting `main`:
   - `frontend`: `npm ci`, `npm run lint`, `npm test`, `npm run build`
   - `backend-sqlite`: `pytest -v` + full SQLite `alembic upgrade head -> downgrade base -> upgrade head`
   - `backend-postgres`: starts `postgres:16-alpine` and `redis:7-alpine`, verifies PostgreSQL `alembic upgrade head -> downgrade base -> upgrade head`, and runs `python -m pytest -v`
2. In Render (**Blueprint** or individual service **Settings -> Build & Deploy**):
   - Connect `https://github.com/SHIVASIR/KeySprint`
   - Branch: `main`
   - Enable **Auto-Deploy: After CI Checks Pass** (if available on your Render plan) or deploy manually after green GitHub Actions checks.

---

## 7. Migration Instructions

Schema migrations live in `backend/alembic/versions/` (`0001_initial_schema` through `0008_widen_client_record_id`).

- **Automatic deploy migration:** `render.yaml` and `backend/Dockerfile` execute `alembic upgrade head` before launching `uvicorn`.
- **Manual verification / execution against PostgreSQL:**
  ```bash
  cd backend
  export DATABASE_URL="postgresql+psycopg://<user>:<pass>@<host>:5432/<db>?sslmode=require"
  alembic current
  alembic upgrade head
  ```
- Expected head revision: `0008_widen_client_record_id`.
- Never rely on `Base.metadata.create_all` for PostgreSQL production; `app/main.py` restricts `create_all` to SQLite dev/test runs only.

---

## 8. WebSocket & Cross-Origin CSRF Configuration

1. **WebSocket transport (`wss://`):**
   - `ArenaPage.tsx` derives `wss://` automatically from `https://` `VITE_API_BASE_URL` (or `window.location.host` when empty).
   - Render natively upgrades `wss://` requests to FastAPI `/api/v1/ws/races/{room_id}`.
   - Self-hosted Nginx (`frontend/nginx.conf`) forwards `Upgrade`, `Connection "upgrade"`, `Host`, `X-Real-IP`, `X-Forwarded-For`, `X-Forwarded-Proto`, and sets `proxy_read_timeout 86400s`.
2. **Origin & Session Cookies:**
   - `is_allowed_ws_origin` checks the browser `Origin` header against `CORS_ORIGINS`. Ensure `CORS_ORIGINS` matches the exact `https://` scheme and host of `keysprint-web` with no trailing slash.
   - Cross-origin credentialed fetches expose `X-CSRF-Token` (`expose_headers=["X-CSRF-Token"]`), storing the signed session-bound CSRF token in memory (`frontend/src/api/client.ts`) without reading `HttpOnly` `ks_session` cookies via `document.cookie`.

---

## 9. Troubleshooting

| Symptom | Likely Cause | Fix |
| --- | --- | --- |
| Backend fails startup with `ValidationError` | `SECRET_KEY` < 32 chars/placeholder, `COOKIE_SECURE=false`, `*` in `CORS_ORIGINS`, or invalid `TRUSTED_PROXY_CIDRS` | Set a 48+ char random `SECRET_KEY`, `COOKIE_SECURE=true`, exact `https://...` origins, and valid CIDRs |
| API requests return `403 Untrusted request origin` or CORS block | `CORS_ORIGINS` has trailing `/`, wrong scheme (`http` vs `https`), or old frontend domain | Set `CORS_ORIGINS` to exact `https://your-frontend` origin and restart backend |
| Login succeeds (`200`), then reload logs user out | Browser blocks third-party cookies across `.onrender.com` origins | Host frontend & API under subdomains of one domain (`app.example.com` + `api.example.com`), set `COOKIE_DOMAIN=.example.com`, or proxy `/api` same-origin via Nginx/Cloudflare |
| WebSocket closes immediately (`4403` / `4401`) | `Origin` missing from `CORS_ORIGINS`, missing `COOKIE_SAMESITE=none`, or unauthenticated session | Match `CORS_ORIGINS` exactly and verify `COOKIE_SAMESITE=none` + `COOKIE_SECURE=true` |
| First request after idle takes 30–50s | Render Free Web Service cold start after 15m inactivity | Expected on free tier; Guest Mode practice works client-side immediately while backend wakes |
| `/health` returns `503 {"status": "degraded", "database": "error"}` | PostgreSQL unreachable or paused/expired | Check `DATABASE_URL`, network allowlist/SSL mode, and PostgreSQL instance health |
| Unexpected `429 Too many requests` for unrelated users | Reverse proxy not matched by `TRUSTED_PROXY_CIDRS`, collapsing traffic into proxy IP | Inspect direct peer IP ranges and include your ingress proxy subnet in `TRUSTED_PROXY_CIDRS` |

---

## 10. Rollback Procedure

1. **Application Rollback (No Schema Breakage):**
   - In Render Dashboard -> `keysprint-api` / `keysprint-web` -> **Events**, click **Rollback to this deploy** on the last known-good commit.
2. **Database Rollback (Only If Needed):**
   - Take a `pg_dump` backup first.
   - Note: `0008_widen_client_record_id` narrows `VARCHAR(160)` back to `VARCHAR(64)` on `downgrade` — **do not run `alembic downgrade 0007_unique_race_placement` if race or challenge rows > 64 chars already exist in `test_results`**, or PostgreSQL will reject narrowing existing values. Restore from backup or keep the widened column instead.
   - To roll back a schema revision safely on an empty/compatible table:
     ```bash
     cd backend
     alembic downgrade -1
     ```

---

## 11. Free-Tier Limitations

- **Render Free Web Service:** Spins down after 15 minutes without inbound traffic (causing ~30–50s cold starts on wakeup); capped monthly free instance hours (750 hrs/month).
- **Render Free PostgreSQL:** Expires 30 days after provisioning unless upgraded (or hosted on Neon/Supabase free tier instead).
- **Render Free Static Site:** 100 GB/month bandwidth allowance.
- **Single-Worker Race Coordinator:** In-memory WebSocket state requires `--workers 1` until Redis Pub/Sub room coordination is introduced.
- **In-Memory Rate Limiting (When `REDIS_URL` Is Unset):** Rate-limit windows reset on service restart/spin-down unless `REDIS_URL` points to Redis (e.g., Upstash free tier).
- **Offline Guest Resilience:** KeySprint's typing engine, IndexedDB history, Smart Coach, and preferences continue functioning seamlessly in the browser even during API cold starts.
