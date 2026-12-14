
Document Link: https://docs.google.com/document/d/1kq4s-aTu5uaNBzlnWBdwYAYztNlqw4L6/edit?usp=sharing&ouid=117702326001442773130&rtpof=true&sd=true
Video Link: https://drive.google.com/file/d/1NQXjLDx0oAzPJMxCbNqOjBhhzA5KfhqM/view?usp=sharing


#  TripMate AI

TripMate AI is an end-to-end travel planning, modification, and personalization platform built with a **React + TypeScript + Vite** frontend and a **FastAPI + LangGraph** Python backend backed by persistent **SQLite** storage.

It combines deterministic travel validation, parallel multi-agent domain research, a cloud LLM fallback gateway (**OpenRouter → Google Gemini → Groq**), personalized preference scoring, and non-fabrication guardrails so unavailable provider data is surfaced honestly rather than invented.

The platform supports both structured form-based planning and natural-language conversations, allowing users to create, modify, save, and revisit personalized travel plans.

---

## Key Features

- **Structured & Conversational Trip Planning**: Plan trips using an interactive form or natural-language chat with multi-turn clarification sessions (`POST /api/trips/intent`, `/api/trips/clarification`, `/api/trips/plan`).
- **Parallel Multi-Agent LangGraph Orchestration**: Coordinates nine specialised agents covering transport, accommodation, destination activities, itinerary generation, budget optimisation, validation, and final response generation.
- **Natural-Language Trip Modifications & Version Lineage**: Preview field-level changes, validate modifications, execute them, and browse original and modified trip versions (`v1`, `v2`, etc.) with audit history.
- **Persistent User Travel Profiles**: Store preferred travel styles, destinations, budgets, currency, transport modes, accommodation preferences, interests, dietary/accessibility notes, and trip pace.
- **Saved Trips Management & Interactive Dashboard**: Search, filter, sort, reopen saved trips, view version history, resume clarification sessions, delete trips, and review trip statistics.
- **Deterministic Personalized Recommendations**: Uses profile and trip history to score destination, activity, accommodation, and travel-style suitability (`POST /api/recommendations`), with Geoapify discovery when configured.
- **Weather & Route Integration**: Uses Open-Meteo forecasts and HeiGIT / OpenRouteService routing adapters to support itinerary planning.
- **Production Reliability & Security**: Bounded HTTP retries with exponential backoff and jitter, `Retry-After` handling, circuit breakers, single-flight TTL caching, sliding-window rate limiting, structured JSON logging, health checks, and security headers.

---

## Technology Stack

| Layer | Technologies |
| --- | --- |
| **Frontend** | React 18, TypeScript 5, Vite 6, Lucide React icons |
| **Backend API** | Python 3.12+, FastAPI, Uvicorn, Pydantic v2, `pydantic-settings` |
| **Workflow & AI** | LangGraph (`StateGraph`), `httpx`, OpenRouter, Google Gemini, Groq |
| **Persistence** | SQLite 3, WAL mode, schema migrations |
| **External APIs** | Geoapify, Open-Meteo, HeiGIT / OpenRouteService, SerpApi, Duffel, OAG, Aviationstack, OpenSky, RailCore, RailRadar, redBus, Apify, Transitland |

---

## System Architecture

```mermaid
flowchart LR
    User["React + Vite Frontend"] --> Sec["Security & Observability Middleware"]
    Sec --> CORS["CORS Middleware"]
    CORS --> RL["Sliding-Window Rate Limiter"]
    RL --> Routes["FastAPI Routes"]
    Routes --> LLM["LLM Gateway"]
    Routes --> Graph["LangGraph Trip Workflow"]
    Routes --> Rec["Personalized Recommendation Service"]
    Routes --> DB[("SQLite Database")]
    Graph --> Agents["9 Specialised Agents + Guardrails"]
    Agents --> Resilience["Retries, Circuit Breakers & TTL Cache"]
    Resilience --> Providers["External Travel, Places, Routing & Weather APIs"]
```

### Nine Specialised Agents

| Agent | Responsibility |
| --- | --- |
| **Flight Research Agent** | Queries configured flight providers for available flight information. |
| **Train Research Agent** | Retrieves train schedules, fares, station boards, or status where supported. |
| **Bus Research Agent** | Queries bus and transit adapters according to provider capabilities. |
| **Hotel Research Agent** | Geocodes destinations and discovers accommodation points of interest. |
| **Destination Activities Agent** | Finds attractions, sights, and activities based on destination and preferences. |
| **Itinerary Agent** | Creates a day-wise schedule using available places, weather information, and route geometry. |
| **Budget Optimisation Agent** | Calculates expense categories, budget fit, and cost guidance while respecting currency boundaries. |
| **Validation & Consistency Agent** | Checks dates, transport consistency, itinerary constraints, and validation findings. |
| **Final Response Agent** | Builds the final structured response and applies final guardrails. |

### How Trip Planning Works

1. The user enters travel requirements through a structured form or natural-language assistant.
2. For conversational input, the LLM gateway extracts trip details into structured fields.
3. Pydantic validates the request, including required fields, data types, dates, traveller count, and supported values.
4. Missing or ambiguous information is handled through multi-turn clarification sessions.
5. FastAPI invokes the LangGraph workflow, which initialises shared `TripState` and selects eligible research branches.
6. Flight, train, bus, and hotel research agents run in parallel where applicable.
7. Their results are combined with destination activities, weather, and route information.
8. The itinerary and budget agents generate the travel schedule and expense summaries.
9. Validation and final response stages check consistency and apply guardrails.
10. The completed trip is stored in SQLite and returned to the frontend.

### LangGraph Workflow & Failure Handling

The workflow supports `INITIALIZE_ONLY`, `SEQUENTIAL`, and `PARALLEL` execution modes. The planning API uses **PARALLEL** mode for independent research branches.

Optional research agents can fail without necessarily stopping the entire workflow. The system can continue with available results and report warnings. Critical stages such as itinerary generation, budget optimisation, and validation are handled more strictly; critical failures can prevent normal completion.

### Pydantic Validation

Pydantic v2 validates incoming requests using typed models such as `TravelPlanRequest`.

The request schema includes origin, destination, departure and return dates, traveller count, optional budget, currency, transport preference, travel interests, and must-visit places. Validators also normalise selected values, trim location text, and remove duplicate must-visit entries.

This ensures that structured data is validated before it enters the planning workflow. External provider results are handled separately through provider adapters and application-level consistency checks.

### LLM Gateway & Intent Processing

The provider-agnostic LLM gateway supports three adapters in the following implementation order:

**OpenRouter → Google Gemini → Groq**

It supports natural-language intent extraction, clarification, intent mapping, and trip modification services.

Intent extraction requests structured JSON containing field statuses such as `extracted`, `missing`, `unresolved`, and `unspecified`. The system avoids silently guessing missing trip information and asks for clarification when necessary.

### Personalized Recommendation Logic

The recommendation service uses deterministic suitability scoring based on travel profiles and trip context. It considers user preferences, travel style, budget, destinations, and interests.

Geoapify can enrich recommendations with real-world place and accommodation discovery when configured.

Detailed architectural, agent, and API endpoint documentation is available in [docs/ARCHITECTURE_AND_API.md](docs/ARCHITECTURE_AND_API.md).

---

## Feature Availability Without vs. With External API Keys

- **Works locally without external API keys**:
  - Travel Profile CRUD, metadata options, dashboard summaries, saved trips search/filter/sort/lineage/deletion.
  - Structured trip planning (`POST /api/trips/plan`): validation, deterministic budget calculations, itinerary structure, and guardrails.
  - Deterministic destination matching and style/budget scoring in Explore (`/api/recommendations`).
  - Open-Meteo weather forecasts (keyless adapter; requires internet access).

- **Requires valid API credentials in `.env` or deployment environment**:
  - Conversational intent extraction, clarification, and natural-language modifications (`OPENROUTER_API_KEY`, `GEMINI_API_KEY`, or `GROQ_API_KEY`).
  - Real-world POI discovery, accommodation discovery, and geocoding (`GEOAPIFY_API_KEY`).
  - Route geometry and distance matrices (`HEIGIT_API_KEY` or `OPENROUTESERVICE_API_KEY`).
  - Live flight, train, and bus queries depending on configured providers (`SERPAPI_API_KEY`, `DUFFEL_API_TOKEN`, `OAG_*`, `AVIATIONSTACK_API_KEY`, `OPENSKY_*`, `RAILCORE_API_KEY`, `RAILRADAR_API_KEY`, `REDBUS_API_KEY`, `APIFY_API_TOKEN`, `TRANSITLAND_API_KEY`).

**Provider limitations:** Hotel discovery does not guarantee live room availability or live hotel rates. Transitland may provide static GTFS schedule data rather than live ticketing. Transport capabilities depend on the individual provider, credentials, and account permissions.

---

## Installation & Local Execution

### Prerequisites

- **Python** 3.12.8 (Python 3.13 was also tested locally).
- **Node.js** 20+ and npm.
- Git and a code editor such as VS Code.
- Optional API credentials for LLM, places, transport, and routing integrations.

### 1. Backend Setup

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
```

### 2. Frontend Setup

Open another terminal:

```powershell
cd frontend
npm install
```

### 3. Environment Configuration

Copy the root `.env.example` to `.env`:

```powershell
Copy-Item .env.example .env
```

Configure the required provider credentials in `.env`. Keep existing environment configuration intact and never commit `.env` or API secrets.

See [frontend/.env.example](frontend/.env.example) for `VITE_API_BASE_URL`. Leave it empty locally so Vite can proxy `/api` requests to the backend.

### 4. SQLite Initialization

SQLite initialises automatically through the FastAPI application lifespan on startup.

The database uses WAL mode for file-backed storage and versioned schema migrations tracked through `schema_migrations`. Local data is stored in `backend/data/tripmate.db` by default.

### 5. Local Startup & Shutdown Scripts (Windows)

From the repository root:

- **Start Backend + Frontend together:**

  ```powershell
  .\start-tripmate.ps1
  # Or double-click start-tripmate.bat
  ```

- **Start Backend only:**

  ```powershell
  .\start-backend.ps1
  ```

- **Start Frontend only:**

  ```powershell
  .\start-frontend.ps1
  ```

- **Shutdown:** Press `Ctrl + C` in the respective terminal windows.

### 6. Local URLs

| Endpoint | URL | Notes |
| --- | --- | --- |
| **Frontend App** | `http://localhost:5173` | React application |
| **Backend API** | `http://127.0.0.1:8000` | FastAPI server |
| **Swagger UI** | `http://127.0.0.1:8000/docs` | Development API documentation |
| **Liveness Health** | `http://127.0.0.1:8000/api/health` | Process liveness |
| **Readiness Health** | `http://127.0.0.1:8000/api/health/ready` | Database and readiness checks |
| **Provider Health** | `http://127.0.0.1:8000/api/providers/health` | Provider health and circuit-breaker states |
| **Monitoring Metrics** | `http://127.0.0.1:8000/api/metrics` | Request and LLM telemetry |

---

## API Endpoints

| Method | Endpoint | Purpose |
| --- | --- | --- |
| GET | `/api/health`, `/api/health/ready` | Liveness and readiness checks |
| GET | `/api/metrics`, `/api/providers`, `/api/providers/health` | Metrics and provider health |
| POST | `/api/trips/intent`, `/api/trips/intent/preview` | Natural-language intent extraction and preview |
| POST / GET | `/api/trips/clarification...` | Manage clarification sessions |
| POST | `/api/trips/plan` | Generate and persist a trip plan |
| GET / DELETE | `/api/trips/{request_id}` | Retrieve or delete a saved trip |
| POST | `/api/trips/{request_id}/modify/preview`, `/modify` | Preview and execute modifications |
| GET | `/api/trips/{request_id}/versions`, `/modifications` | Retrieve version lineage and modification history |
| GET / POST / PATCH / DELETE | `/api/profiles...` | Manage travel profiles |
| GET / POST | `/api/recommendations...` | Generate and retrieve recommendations |

---

## Database & Persistence

SQLite persistence is managed through `SQLiteDatabase`. It uses WAL mode for file-backed databases, foreign-key enforcement, and schema migration tracking.

The documented database schema includes:

- **`travel_profiles`**: Profile identifiers, display name, preferred currency, trip pace, travel style, profile data, and version.
- **`trip_records`**: Trip request identifiers, profile linkage, version lineage, status, dates, budget, response data, and state summary.
- **`trip_modification_history`**: Ordered modification records linked to the original request and resulting trip version.
- **`clarification_sessions`**: Accumulated intent and conversation history with an expiry timestamp.

---

## Production Deployment (Render)

A Render Blueprint is defined in [render.yaml](render.yaml):

- **Backend (`tripmate-ai-api`)**: Python Web Service with Uvicorn, health check, and persistent storage at `/var/data`.
- **Frontend (`tripmate-ai-web`)**: Render Static Site with Vite production build, published `dist` directory, SPA rewrite, and security headers.

> **Deployment status:** Render configuration, backend startup, production CORS configuration, SQLite mount handling, and Vite production builds have been verified locally. A live Render deployment has not yet been performed.

See [docs/DEPLOYMENT_RENDER.md](docs/DEPLOYMENT_RENDER.md) for deployment instructions.

---

## Testing, Reliability & Security

The project includes a backend test suite with **37 Python test modules** and a frontend test runner.

The repository testing guide describes coverage for agents, provider adapters, workflow routing, intent extraction, clarification, recommendations, API contracts, rate limiting, guardrails, and trip modifications.

Reliability and security mechanisms include:

- Bounded HTTP retries with exponential backoff and jitter.
- `Retry-After` handling and circuit breakers.
- Single-flight read-only TTL caching.
- Tiered sliding-window rate limiting.
- Structured JSON logging and request IDs.
- Liveness and readiness health checks.
- Security headers and sanitised errors.
- Non-fabrication guardrails for unavailable provider information.

**Verification note:** The project report confirms that tests and build commands were not rerun while preparing the report. It also records that frontend security audit results were documented as zero reported vulnerabilities, while a Python dependency audit was pending. Do not interpret the presence of test modules as proof that all tests currently pass.

See [docs/TESTING_AND_SECURITY.md](docs/TESTING_AND_SECURITY.md) for detailed testing and security information.

---

## Current Limitations

- The current profile and trip endpoints do not have a complete user authentication layer.
- Rate limiting, metrics counters, and provider response caches are in-memory and assume a single Uvicorn worker.
- Live external data depends on provider credentials, quotas, permissions, and adapter capabilities.
- Hotel discovery does not guarantee live room availability or live rates.
- Some transit providers supply static schedule information rather than live ticketing.
- Live Render deployment has not yet been performed.

UI visual references and design tokens are available in [docs/DESIGN_SYSTEM.md](docs/DESIGN_SYSTEM.md).

---

## Future Scope

Potential future enhancements include:

- Voice-based trip planning.
- Human-in-the-loop itinerary review and approval.
- Emergency assistance and nearby emergency-service discovery.
- Redis-based shared caching and improved database scalability.
- Dynamic budget-based itinerary optimisation.
- PDF itinerary export and shareable trip links.
- Group preference optimisation for multiple travellers.

---

## Conclusion

TripMate AI demonstrates an agentic approach to intelligent travel planning by combining natural-language intent extraction, Pydantic validation, LangGraph orchestration, external travel data integrations, itinerary generation, budget optimisation, and consistency checks.

Its persistent profiles, saved trips, clarification sessions, personalised recommendations, and versioned modifications extend the experience beyond one-time itinerary generation.

The project emphasises modular agent coordination, structured validation, reliability, and transparent handling of unavailable external data.

