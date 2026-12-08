# Render Production Deployment Guide

This guide covers deploying **TripMate AI** to **Render** using the repository Blueprint [render.yaml](../render.yaml):
- `tripmate-ai-api`: FastAPI Web Service (`runtime: python`, `rootDir: backend`)
- `tripmate-ai-web`: React/Vite Static Site (`runtime: static`, `rootDir: frontend`)

> **Deployment verification notice**: All configuration files, production CORS rules, SQLite mount URL resolution, backend startup, and Vite static builds are **verified locally**. Actual provisioning on Render (`render.yaml` Blueprint import, Starter disk attachment, and secret entry) has **not** yet been run.

---

## 1. Prerequisites & Git Preparation

The workspace `.gitignore` excludes `.env`, `backend/data/*.db*`, `backend/.venv/`, `frontend/node_modules/`, and `frontend/dist/`.

Before connecting Render:
```powershell
cd "C:\Users\mishr\OneDrive\Desktop\TripMate AI"
git init
git add .
git status   # Confirm .env and backend/data/tripmate.db are NOT listed
git commit -m "Prepare TripMate AI for Render deployment"
git remote add origin <your-github-or-gitlab-repository-url>
git push -u origin main
```

---

## 2. Blueprint Deployment (`render.yaml`)

1. In the Render Dashboard, select **New + → Blueprint**.
2. Connect your Git repository containing [render.yaml](../render.yaml).
3. Render automatically reads two services:

### Backend Service (`tripmate-ai-api`)
- **Type / Runtime**: Web Service / Python (`PYTHON_VERSION: "3.12.8"`)
- **Root Directory**: `backend`
- **Build Command**: `pip install -r requirements.txt`
- **Start Command**:
  ```bash
  uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1
  ```
  `--workers 1` is required so SQLite WAL writes, the in-memory `SlidingWindowRateLimiter`, and `ProviderResponseCache` operate consistently within a single process.
- **Health Check Path**: `/api/health`
- **Persistent Disk**:
  - Name: `tripmate-sqlite-data`
  - Mount Path: `/var/data`
  - Size: `1 GB`
  - `DATABASE_URL`: `sqlite:////var/data/tripmate.db` (4 slashes after `sqlite:` for absolute POSIX path `/var/data/tripmate.db`)

> **Plan constraint**: Render Persistent Disks require at least the **Starter** Web Service plan (`plan: starter` in `render.yaml`). If you wish to deploy temporarily on Render's **Free** tier without billing: remove/comment out the `disk:` section in `render.yaml` and set `DATABASE_URL=sqlite:////tmp/tripmate.db` (note: Free-tier filesystem is ephemeral and resets on restarts/redeploys).

### Frontend Static Site (`tripmate-ai-web`)
- **Type / Runtime**: Web Service / Static Site (`NODE_VERSION: "20"`)
- **Root Directory**: `frontend`
- **Build Command**: `npm ci && npm run build`
- **Publish Directory**: `dist`
- **SPA Routing Fallback**: Rewrite rule `/*` → `/index.html`
- **Security Headers**: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`

---

## 3. Environment Variables & Secrets Checklist

### Auto-configured by `render.yaml`
| Service | Variable | Value / Source |
| --- | --- | --- |
| `tripmate-ai-api` | `ENVIRONMENT` | `production` (forces `debug=False`, disables `DEBUG` logs and `/docs` by default, enables HSTS) |
| `tripmate-ai-api` | `LOG_LEVEL` | `INFO` |
| `tripmate-ai-api` | `DATABASE_URL` | `sqlite:////var/data/tripmate.db` |
| `tripmate-ai-api` | `FRONTEND_URL` | Linked via `fromService` (`tripmate-ai-web.host`), auto-normalized to `https://<host>` |
| `tripmate-ai-api` | `CORS_ORIGINS` | `[]` (rely on `FRONTEND_URL`; add extra comma-separated origins or JSON list if using a custom domain) |
| `tripmate-ai-web` | `VITE_API_BASE_URL` | Linked via `fromService` (`tripmate-ai-api.host`), normalized at runtime by `normalizeApiBaseUrl()` to `https://<host>` |

### Enter Manually in Render (`sync: false`)
Enter secrets on **`tripmate-ai-api` → Environment** (never commit values to Git):
- **Required for Conversational AI & Modifications** (at least primary recommended):
  - `GEMINI_API_KEY` (primary)
  - `GROQ_API_KEY` (fallback)
  - `OPENROUTER_API_KEY` (backup)
- **Required for Live Place/Hotel Discovery & Geocoding**:
  - `GEOAPIFY_API_KEY`
- **Optional Routing & Transport Providers**:
  - `HEIGIT_API_KEY`, `OPENROUTESERVICE_API_KEY`
  - `SERPAPI_API_KEY`, `DUFFEL_API_TOKEN`, `OAG_API_KEY`, `OAG_CONNECTION_MASTERDATA_API_KEY`, `AVIATIONSTACK_API_KEY`, `OPENSKY_CLIENT_ID`, `OPENSKY_CLIENT_SECRET`
  - `RAILCORE_API_KEY`, `RAILRADAR_API_KEY`, `REDBUS_API_KEY`, `APIFY_API_TOKEN`, `TRANSITLAND_API_KEY`

> Whenever you modify `VITE_API_BASE_URL` on `tripmate-ai-web`, trigger **Manual Deploy → Clear build cache & deploy** because Vite bakes `VITE_*` variables into the static bundle at build time.

---

## 4. Verification & Troubleshooting After Live Deploy

1. **Backend Liveness**: `GET https://<tripmate-ai-api-host>/api/health` → expect `200 OK` (`status: "ok"`, `environment: "production"`).
2. **Backend Readiness & SQLite Disk**: `GET https://<tripmate-ai-api-host>/api/health/ready` → expect `200 OK` (`database.status: "ok"`, `schema_version: 1`).
   - *If `503`*: confirm Persistent Disk `/var/data` is mounted and `DATABASE_URL=sqlite:////var/data/tripmate.db`.
3. **Provider Readiness**: `GET https://<tripmate-ai-api-host>/api/providers/health` → confirm expected providers show `credentials_configured: true` without exposing keys.
4. **Frontend Connectivity & CORS**: Open `https://<tripmate-ai-web-host>` in browser DevTools → confirm requests target `https://<tripmate-ai-api-host>/api/...` cleanly without CORS failures.
   - *If CORS blocked*: check `FRONTEND_URL` or `CORS_ORIGINS` on `tripmate-ai-api` includes the exact browser origin (including custom domain if configured) with no path suffix.
5. **SPA Deep Links**: Refresh directly on any view or navigate client routes to confirm `/* -> /index.html` rewrite serves the app cleanly.

