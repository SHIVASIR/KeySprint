# Self-Hosting & Deployment Guide

## Option 1: Docker Compose (Recommended for Self-Hosting)

1. Copy `.env.example` to `.env` and set strong values for `POSTGRES_PASSWORD` and `BACKEND_SECRET_KEY` (at least 32 random characters).
2. For local HTTP testing (`http://localhost:8080`), keep `ENVIRONMENT=development`, `COOKIE_SECURE=false`, `COOKIE_SAMESITE=lax`, and `VITE_API_BASE_URL=` (empty). Nginx in the `frontend` container proxies `/api/*` and WebSockets cleanly to `backend:8000` under the same origin.
3. For HTTPS reverse-proxy production deployment, set `ENVIRONMENT=production`, `COOKIE_SECURE=true`, `BACKEND_CORS_ORIGINS=https://your-domain.example`, and configure `TRUSTED_PROXY_CIDRS` to match only your ingress proxy network.
4. Start all services (PostgreSQL, Redis, FastAPI backend, Nginx static + proxy frontend):
   ```bash
   docker compose up -d --build
   ```
5. Access KeySprint at `http://localhost:8080` (API also reachable directly on `:8000` for health/debug).

---

## Option 2: Render Deployment (Split-Origin HTTPS)

A ready-to-use `render.yaml` blueprint is included at the repository root.

### Frontend (Render Static Site)
- **Root Directory**: `frontend`
- **Build Command**: `npm install && npm run build`
- **Publish Directory**: `dist`
- **Rewrite Rule**: `/*` -> `/index.html` (SPA routing)
- **Env Var**: `VITE_API_BASE_URL` = your Render backend URL (e.g. `https://keysprint-api.onrender.com`, no trailing slash)

### Backend (Render Web Service)
- **Root Directory**: `backend`
- **Build Command**: `pip install -r requirements.txt`
- **Start Command**: `alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- **Health Check Path**: `/health`
- **Required Env Vars**:
  - `ENVIRONMENT=production`
  - `DATABASE_URL` (from Render PostgreSQL)
  - `SECRET_KEY` (auto-generated 32+ char secret)
  - `CORS_ORIGINS=https://your-frontend.onrender.com` (exact frontend origin, never `*`)
  - `COOKIE_SECURE=true`
  - `COOKIE_SAMESITE=none` (required for cross-origin credentials + WebSocket cookies across `keysprint-web` and `keysprint-api`)
  - `TRUSTED_PROXY_CIDRS=10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,127.0.0.1/32,::1/128`

### Reverse Proxy & Concurrency Notes
- **Trusted Proxy Headers**: KeySprint only honors `X-Forwarded-For` (walking right-to-left past trusted proxy hops) when `request.client.host` falls within `TRUSTED_PROXY_CIDRS`. Never pass `--forwarded-allow-ips "*"` to Uvicorn, or arbitrary clients can spoof rate-limit IPs.
- **Single-Worker WebSocket Coordination**: Live race room state (`RaceConnectionManager`) runs in-process. Keep Uvicorn on a single worker process per race coordinator instance (`--workers 1`, the default) until Redis Pub/Sub room fan-out is introduced.

### Free-Tier Caveats (Render)
- Render Free Web Services spin down after 15 minutes of inactivity (causing ~30–50s cold starts on the first request).
- Render Free PostgreSQL databases have storage and retention limits depending on current Render plan terms; verify plan limits and maintain backups for production data.
- Because KeySprint's typing engine and guest storage run in the browser, core typing practice works smoothly even during API cold starts.
