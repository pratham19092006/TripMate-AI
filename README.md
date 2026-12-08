# TripMate AI

TripMate AI is an end-to-end travel planning, modification, and personalization platform built with a **React + TypeScript + Vite** frontend and a **FastAPI + LangGraph** Python backend backed by persistent **SQLite** storage.

It combines deterministic travel validation, parallel multi-agent domain research, a cloud LLM fallback gateway (**Google Gemini → Groq → OpenRouter**), personalized preference scoring, and strict non-fabrication guardrails so unavailable provider data is always surfaced honestly rather than invented.

---

## Key Features

- **Structured & Conversational Trip Planning**: Plan trips via an interactive form or natural-language chat with multi-turn clarification sessions (`POST /api/trips/intent`, `/api/trips/clarification`, `/api/trips/plan`).
- **Parallel Multi-Agent LangGraph Orchestration**: Concurrent fan-out across flight, train, bus, and hotel research followed by destination activities, weather-aware itinerary synthesis, multi-currency budget analysis, validation, and final response assembly.
- **Natural-Language Trip Modifications & Version Lineage**: Preview field-level diffs, confirm modifications safely, and browse/reopen original and modified versions (`v1`, `v2`, ...) with full change audit history.
- **Persistent User Travel Profiles**: Save preferred travel types, destinations, budget ranges, currency, transport modes, accommodation preferences, interests, dietary/accessibility notes, pace, and travel style (`GET/POST/PATCH/DELETE /api/profiles*`).
- **Saved Trips Management & Interactive Dashboard**: Search, filter, sort, view version lineage drawers, resume unfinished clarification sessions, delete individual versions or whole lineages, and review trip statistics.
- **Deterministic Personalized Recommendations**: Explainable preference + history-based destination, activity, accommodation, and style-budget scoring (`POST /api/recommendations`) enhanced with live Geoapify POI/hotel discovery when configured.
- **Production Reliability, Caching & Security Hardening**: Bounded HTTP retries with exponential backoff + jitter, `Retry-After` handling, circuit breakers, single-flight read-only TTL caching, tiered sliding-window API rate limiting, structured JSON logging, liveness/readiness separation, and security HTTP headers.

---

## Technology Stack

| Layer | Technologies |
| --- | --- |
| **Frontend** | React 18, TypeScript 5, Vite 6, Lucide React icons |
| **Backend API** | Python 3.12+ (tested locally on 3.13), FastAPI, Uvicorn, Pydantic v2, `pydantic-settings` |
| **Workflow & AI** | LangGraph (`StateGraph`), `httpx`, cloud LLM gateway (Google Gemini API, Groq API, OpenRouter) |
| **Persistence** | SQLite 3 (WAL mode, schema migrations in `schema_migrations`, local `backend/data/tripmate.db` or `/var/data/tripmate.db` on Render) |
| **External APIs** | Geoapify Places/Geocode, Open-Meteo Forecast (keyless), HeiGIT / OpenRouteService, SerpApi, Duffel, OAG, Aviationstack, OpenSky, RailCore, RailRadar, redBus, Apify, Transitland |

---

## System Architecture

```mermaid
flowchart LR
  User["React + Vite Frontend (:5173 / Render Static)"] -->|"/api/* + X-Request-ID"| Sec["Observability & Security Middleware"]
  Sec --> CORS["CORSMiddleware"]
  CORS --> RL["Sliding-Window Rate Limiter"]
  RL --> Routes["FastAPI Routes (/trips, /profiles, /recommendations, /providers, /health)"]
  Routes --> LLM["LLMGateway (Gemini -> Groq -> OpenRouter)"]
  Routes --> Graph["LangGraph Trip Workflow (Parallel / Sequential)"]
  Routes --> Rec["PersonalizedRecommendationService"]
  Routes --> DB[("SQLite Storage (WAL + Migrations)")]
  Graph --> Agents["9 Operational Agents + Guardrails"]
  Agents --> Resilience["HTTP Resilience: Timeouts, Retries, Circuit Breakers, Single-Flight TTL Cache"]
  Resilience --> Providers["External Travel, Places, Routing & Weather APIs"]
```

Detailed architectural, agent, and API endpoint documentation is available in [docs/ARCHITECTURE_AND_API.md](docs/ARCHITECTURE_AND_API.md).

### Feature Availability Without vs. With External API Keys

- **Works locally without external API keys**:
  - Travel Profile CRUD, metadata options, Dashboard summaries, Saved Trips search/filter/sort/lineage/deletion.
  - Structured Trip Planning (`POST /api/trips/plan`): validation, deterministic budget calculations, itinerary structure, guardrails, and honest `unavailable`/`unconfigured` reporting.
  - Deterministic destination matching and style/budget scoring in **Explore** (`/api/recommendations`).
  - **Open-Meteo** weather forecasts (`open_meteo` is keyless; requires internet access).
- **Requires valid API credentials in `.env` (or Render environment)**:
  - Conversational intent extraction, clarification chat, and natural-language trip modifications (`GEMINI_API_KEY`, `GROQ_API_KEY`, or `OPENROUTER_API_KEY`).
  - Real-world POI & accommodation discovery and geocoding (`GEOAPIFY_API_KEY`).
  - Route geometry & distance matrices (`HEIGIT_API_KEY` or `OPENROUTESERVICE_API_KEY`).
  - Live flight, train, and bus queries (`SERPAPI_API_KEY`, `DUFFEL_API_TOKEN`, `OAG_*`, `AVIATIONSTACK_API_KEY`, `OPENSKY_*`, `RAILCORE_API_KEY`, `RAILRADAR_API_KEY`, `REDBUS_API_KEY`, `APIFY_API_TOKEN`, `TRANSITLAND_API_KEY`).

---

## Installation & Local Execution

### Prerequisites
- **Python** 3.11+ (verified locally with Python 3.13)
- **Node.js** 18+ (verified locally with Node.js 25 and Vite target Node 20+) and **npm**
- Windows PowerShell (for provided `.ps1` / `.bat` launch scripts; standard `uvicorn` and `npm` commands work on any OS)

### 1. Backend Setup
```powershell
cd "C:\Users\mishr\OneDrive\Desktop\TripMate AI\backend"
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
```

### 2. Frontend Setup
```powershell
cd "C:\Users\mishr\OneDrive\Desktop\TripMate AI\frontend"
npm install
```

### 3. Environment Configuration
Copy [.env.example](.env.example) to `.env` at the repository root (keep existing `.env` intact if already configured, and never commit `.env`):
```powershell
cd "C:\Users\mishr\OneDrive\Desktop\TripMate AI"
Copy-Item .env.example .env
```
Populate cloud LLM and provider keys as needed in `.env`. See [frontend/.env.example](frontend/.env.example) for `VITE_API_BASE_URL` (leave empty locally so Vite proxies `/api` to `http://127.0.0.1:8000`).

### 4. SQLite Initialization
SQLite initializes automatically via FastAPI `lifespan` on startup (`SQLiteDatabase` in [backend/app/services/db.py](backend/app/services/db.py)). By default, local runs use `backend/data/tripmate.db` with WAL mode and versioned migrations (`schema_migrations`), preserving existing records cleanly.

### 5. Local Startup & Shutdown Scripts (Windows)
From the repository root:
- **Start Backend + Frontend together** (launches two PowerShell windows and waits for `/api/health`):
  ```powershell
  .\start-tripmate.ps1
  # Or double-click start-tripmate.bat
  ```
- **Start Backend only** (pass `-Reload` during development):
  ```powershell
  .\start-backend.ps1
  # Equivalent direct command inside backend\: .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
  ```
- **Start Frontend only**:
  ```powershell
  .\start-frontend.ps1
  # Equivalent direct command inside frontend\: npm run dev -- --port 5173
  ```
- **Shutdown**: Press `Ctrl + C` in the respective backend and frontend terminal windows (or close the opened windows).

### 6. Local URLs
| Endpoint | URL | Notes |
| --- | --- | --- |
| **Frontend App** | `http://localhost:5173` | Proxies `/api/*` to `http://127.0.0.1:8000` |
| **Backend API** | `http://127.0.0.1:8000` | FastAPI HTTP server |
| **Swagger UI** | `http://127.0.0.1:8000/docs` | Enabled in `development`; disabled by default when `ENVIRONMENT=production` |
| **Liveness Health** | `http://127.0.0.1:8000/api/health` | Process liveness (`200 OK`) |
| **Readiness Health** | `http://127.0.0.1:8000/api/health/ready` | Verifies SQLite persistence + optional provider degradation status |
| **Provider Health** | `http://127.0.0.1:8000/api/providers/health` | Registered provider circuit-breaker states and response cache stats |
| **Monitoring Metrics** | `http://127.0.0.1:8000/api/metrics` | Request latency/error counters and LLM fallback telemetry (no secrets) |

---

## Production Deployment (Render)

A complete Render Blueprint is defined in [render.yaml](render.yaml):
- **Backend (`tripmate-ai-api`)**: Python Web Service (`rootDir: backend`), `uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1`, `/api/health` health check, `/var/data` persistent disk (`1 GB`, Starter plan+), and `DATABASE_URL=sqlite:////var/data/tripmate.db`.
- **Frontend (`tripmate-ai-web`)**: Render Static Site (`rootDir: frontend`), `npm ci && npm run build`, publishes `dist` with `/* -> /index.html` SPA rewrite and security headers.

> **Readiness status**: Deployment configuration, production CORS parsing, SQLite mount URL handling, backend startup, and Vite production builds have been **verified locally**. **No live Render deployment has been performed yet** (repository Git initialization/push and Render Dashboard secret entry are required user actions).

See the step-by-step Render checklist in [docs/DEPLOYMENT_RENDER.md](docs/DEPLOYMENT_RENDER.md).

---

## Testing & Security Documentation

- Detailed test commands, coverage breakdown, dependency security checks (`pip-audit` and `npm audit`), and known security limitations (such as unauthenticated single-user endpoints) are documented in [docs/TESTING_AND_SECURITY.md](docs/TESTING_AND_SECURITY.md).
- UI visual reference and design tokens live in [docs/DESIGN_SYSTEM.md](docs/DESIGN_SYSTEM.md).

