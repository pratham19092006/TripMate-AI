# Architecture & API Documentation

This document describes the implemented system architecture, LangGraph workflow orchestration, cloud LLM fallback gateway, provider integrations, SQLite persistence schema, and FastAPI endpoints in TripMate AI.

---

## 1. Repository & Component Responsibilities

| Path | Responsibility |
| --- | --- |
| [backend/app/main.py](../backend/app/main.py) | FastAPI application assembly, `lifespan` SQLite startup init, middleware stack, health/metrics endpoints, exception handlers |
| [backend/app/core/config.py](../backend/app/core/config.py) | `Settings` via `pydantic-settings` (environment-driven DB URL, CORS normalization, LLM/provider reliability bounds, rate limits, debug/docs guards) |
| [backend/app/core/logging_config.py](../backend/app/core/logging_config.py) | `StructuredJsonFormatter`, `contextvars` correlation (`request_id`, `endpoint`, `workflow_id`), credential/prompt redaction, `httpx` INFO log silencing |
| [backend/app/core/monitoring.py](../backend/app/core/monitoring.py) | `ApiMetricsCollector` tracking HTTP latency/errors and LLM provider attempt/fallback/timeout/rate-limit counters |
| [backend/app/core/security.py](../backend/app/core/security.py) | `ObservabilityAndSecurityMiddleware` enforcing `X-Request-ID`, payload byte limits (`413`), security HTTP headers, telemetry, and sanitized `500` handling |
| [backend/app/core/rate_limit.py](../backend/app/core/rate_limit.py) | `SlidingWindowRateLimiter` and `RateLimitMiddleware` (`plan`, `llm`, `recommendations`, `default` tiers) |
| [backend/app/graph/](../backend/app/graph) | LangGraph `StateGraph` definitions, parallel fan-out/fan-in routing, state schemas, and sanitized node execution wrappers |
| [backend/app/agents/](../backend/app/agents) | Operational domain agents and `AgentRegistry` |
| [backend/app/services/llm/](../backend/app/services/llm) | Provider-agnostic `LLMGateway`, Gemini/Groq/OpenRouter adapters, intent extraction, clarification, intent mapping, and trip modification services |
| [backend/app/services/providers/](../backend/app/services/providers) | Central `ProviderRegistry`, `ProviderHealthTracker` circuit breakers, `execute_resilient_http_json` retry/timeout/Retry-After engine, and `ProviderResponseCache` |
| [backend/app/services/guardrails.py](../backend/app/services/guardrails.py) | Deterministic post-processing guardrails: non-fabrication, multi-currency totals separation, credential scrubbing, and SSRF-safe external URL checks |
| [backend/app/services/recommendations.py](../backend/app/services/recommendations.py) | Deterministic preference/history scoring engine + concurrent Geoapify activity/accommodation discovery |
| [backend/app/services/db.py](../backend/app/services/db.py) | SQLite connection manager, WAL setup, and idempotent schema migrations |
| [frontend/src/](../frontend/src) | React UI (`HeroLanding`, `Navbar`, `TravelDashboard`, lazy-loaded `TravelPlanningForm`, `TravelProfilePanel`, `SavedTripsPanel`, `ExploreRecommendationsPanel`) and `api.ts` |

---

## 2. Multi-Agent & LangGraph Workflow

Registered operational agents in [backend/app/agents/registry.py](../backend/app/agents/registry.py):

1. `flight_research_agent` ([flight_research.py](../backend/app/agents/flight_research.py)) — Queries flight providers (`serpapi`, `duffel`, `oag`, `oag_connections`, `aviationstack`, `opensky`) in fallback order when `transport_preference` includes `flight` or `any`.
2. `train_research_agent` ([train_research.py](../backend/app/agents/train_research.py)) — Queries `railcore` / `railradar` when `transport_preference` includes `train` or `any`.
3. `bus_research_agent` ([bus_research.py](../backend/app/agents/bus_research.py)) — Queries `redbus` / `apify` / `transitland` when `transport_preference` includes `bus` or `any`.
4. `hotel_research_agent` ([hotel_research.py](../backend/app/agents/hotel_research.py)) — Geocodes destination and discovers lodging POIs via Geoapify when `include_hotel_recommendations` is `True` (strictly without fabricated live room rates).
5. `destination_activities_agent` ([destination_activities.py](../backend/app/agents/destination_activities.py)) — Reuses resolved coordinates where available and fetches categorized activities/sights via Geoapify.
6. `itinerary_agent` ([itinerary.py](../backend/app/agents/itinerary.py)) — Builds day-wise schedule from verified discoveries, weather forecasts (Open-Meteo), and routing geometry (HeiGIT / OpenRouteService).
7. `budget_optimization_agent` ([budget_optimization.py](../backend/app/agents/budget_optimization.py)) — Computes deterministic per-currency totals and budget deltas without summing mismatched currencies implicitly.
8. `validation_consistency_agent` ([validation_consistency.py](../backend/app/agents/validation_consistency.py)) — Verifies itinerary date ranges, transport consistency, and guardrail compliance.
9. `final_response_agent` ([final_response.py](../backend/app/agents/final_response.py)) — Synthesizes `FinalTripResponse` and runs final guardrails.

### Execution Modes & Failure Handling
Defined in [backend/app/graph/workflow.py](../backend/app/graph/workflow.py) and [backend/app/graph/routing.py](../backend/app/graph/routing.py):
- `WorkflowMode.PARALLEL` (used by `POST /api/trips/plan`):
  - `initialize_request` → conditional fan-out to eligible research branches (`flight`, `train`, `bus`, `hotel`) → joins into sequential synthesis (`destination_activities` → `itinerary` → `budget_optimization` → `validation_consistency` → `final_response`) → `finalize_workflow`.
- `WorkflowMode.SEQUENTIAL` and `WorkflowMode.INITIALIZE_ONLY` remain available and tested for compatibility.
- **Failure Isolation**:
  - Research agents (`flight`, `train`, `bus`, `hotel`, `destination_activities`) are classified as optional (`OPTIONAL_RESEARCH_AGENT_IDS`); provider errors/unconfigured keys degrade the run to `completed_with_warnings` rather than aborting sibling branches.
  - Critical stages (`itinerary_agent`, `budget_optimization_agent`, `validation_consistency_agent`) classify failures as critical (`has_critical_workflow_failure()`), short-circuiting to `finalize_workflow` and returning sanitized `500` responses when fatal.

---

## 3. Cloud LLM Gateway (`Gemini → Groq → OpenRouter`)

Implemented in [backend/app/services/llm/gateway.py](../backend/app/services/llm/gateway.py) and [backend/app/services/llm/providers.py](../backend/app/services/llm/providers.py):
- Strictly invokes cloud LLM providers in priority order:
  1. **Google Gemini API** (`gemini-2.5-flash` default via `GEMINI_API_KEY`, `x-goog-api-key` header)
  2. **Groq API** (`llama-3.3-70b-versatile` default via `GROQ_API_KEY`, Bearer token; strict `groq` naming with `GROK_API_KEY` ignored)
  3. **OpenRouter** (`meta-llama/llama-3.3-70b-instruct` default via `OPENROUTER_API_KEY`)
- Handles disabled flags (`PROVIDER_<ID>_ENABLED=false`), missing credentials, open circuit breakers (`circuit_open`), HTTP `429 Retry-After`, timeouts, network errors, non-JSON output, and Pydantic validation failures (`IntentModelOutputError`).
- Configurable connection/read timeouts (`LLM_CONNECT_TIMEOUT_SECONDS`, `LLM_TIMEOUT_SECONDS`) and optional bounded per-provider retries (`LLM_MAX_RETRIES`, default `0` so fallback triggers immediately unless configured).

---

## 4. External Provider Integrations & Honest Limitations

| Domain | Providers | Implemented Capabilities & Limitations |
| --- | --- | --- |
| **Places & Hotels** | `geoapify` | Geocoding, attractions/POIs, place details, accommodation discovery. Does **not** claim live hotel room pricing or availability; cached up to 900s (places) / 3600s (geocode). |
| **Weather** | `open_meteo` | Keyless current/hourly/daily forecasts with WMO descriptions; cached 600s (HTTP 200 error payloads rejected prior to caching). |
| **Routing** | `heigit`, `openrouteservice` | Directions, distance matrix, Pelias geocoding; cached up to 1800s / 3600s. |
| **Flights** | `serpapi`, `duffel`, `oag`, `oag_connections`, `aviationstack`, `opensky` | Commercial flight offers/schedules/live aircraft tracking per provider capability boundaries. Live availability/fares are **never cached** (`cache_ttl_seconds=0`). |
| **Trains** | `railcore`, `railradar` | Rail schedules, station boards, and live train status. Never cached (`cache_ttl_seconds=0`). |
| **Buses / Transit** | `redbus`, `apify`, `transitland` | `redbus` documents closed-partner access limitations; `apify` normalizes bus actor datasets; `transitland` provides static GTFS transit stops/routes/departures without live ticketing. |

---

## 5. SQLite Persistence Architecture

Managed by `SQLiteDatabase` ([backend/app/services/db.py](../backend/app/services/db.py)) with WAL mode (`PRAGMA journal_mode = WAL;`), `PRAGMA synchronous = NORMAL;`, `PRAGMA foreign_keys = ON;`, and schema migration tracking (`schema_migrations`, version `1`):

- `travel_profiles`: Persistent user profile JSON (`profile_id`, `display_name`, `preferred_currency`, `preferred_trip_pace`, `travel_style`, `version`).
- `trip_records`: Planned and modified trip versions (`request_id`, `original_request_id`, `parent_request_id`, `profile_id`, `version`, `response_json`, `state_summary_json`), queried using `SQLiteTripStore.list_summaries_by_profile()` (`json_extract` projections without decoding full itinerary blobs) and single-connection `get_lineage()`.
- `trip_modification_history`: Ordered per-field modification audit logs linked to `original_request_id`.
- `clarification_sessions`: Stateful multi-turn LLM intent clarification sessions with `expires_at` TTL enforcement.

---

## 6. FastAPI API Endpoints

### Health, Monitoring & Metadata
- `GET /api/health` — Fast process liveness probe (`200 OK`; exempt from rate limiting).
- `GET /api/health/ready` — Readiness probe checking SQLite connectivity/schema (`503` if DB unavailable) while reporting optional provider outages gracefully; exempt from rate limiting.
- `GET /api/metrics` — Sanitized telemetry snapshot (HTTP error rates, avg/p95 latency, LLM fallback/failure metrics, cache hits/misses/coalescing).
- `GET /api/providers` — Registered provider summaries & missing credential status (secret-free).
- `GET /api/providers/health` — Per-provider health state, circuit-breaker status (`closed`/`open`/`half_open`), request/failure counters, and response cache stats; exempt from rate limiting.
- `GET /api/trips/metadata/options` — Travel form dropdown options.
- `GET /api/profiles/metadata/options` — Travel profile control options.

### Travel Planning, Intent, Clarification & Modifications
- `POST /api/trips/intent` — Natural-language intent extraction (`llm` rate-limit tier).
- `POST /api/trips/intent/preview` — Maps extracted intent + optional saved profile into a validated `TravelPlanRequest` preview (`llm` tier).
- `POST /api/trips/clarification` — Starts multi-turn clarification session (`llm` tier).
- `POST /api/trips/clarification/{session_id}/reply` — Appends clarification reply and updates accumulated intent (`llm` tier).
- `GET /api/trips/clarification/{session_id}` — Retrieves clarification session state (checks expiration and optional `profile_id` ownership).
- `POST /api/trips/plan` — Executes `WorkflowMode.PARALLEL` LangGraph workflow and persists result (`plan` rate-limit tier).
- `GET /api/trips/{request_id}` — Retrieves saved trip plan.
- `DELETE /api/trips/{request_id}` — Deletes a single trip version or full lineage (`delete_lineage`).
- `POST /api/trips/{request_id}/modify/preview` — Extracts and validates proposed modifications without mutating history (`llm` tier).
- `POST /api/trips/{request_id}/modify` — Executes confirmed modification creating a linked new version (`plan` tier).
- `GET /api/trips/{request_id}/modifications` — Lists modification history entries for a trip lineage.
- `GET /api/trips/{request_id}/versions` — Returns ordered version lineage (`TripLineageResponse`).

### Travel Profiles & Recommendations
- `POST /api/profiles` — Creates a travel profile.
- `GET /api/profiles/{profile_id}` — Retrieves a travel profile.
- `PATCH /api/profiles/{profile_id}` — Partially updates profile fields and increments `version`.
- `DELETE /api/profiles/{profile_id}` — Deletes a profile.
- `GET /api/profiles/{profile_id}/trips` — Lists saved trip summaries (`list_summaries_by_profile`) for `profile_id`.
- `GET /api/profiles/{profile_id}/trips/{request_id}` — Retrieves trip version lineage verifying profile ownership (`403` on cross-profile access).
- `DELETE /api/profiles/{profile_id}/trips/{request_id}` — Deletes saved trip/lineage verifying profile ownership.
- `GET /api/profiles/{profile_id}/clarifications` — Lists clarification sessions linked to `profile_id`.
- `POST /api/recommendations` — Deterministic destination/suitability scoring + concurrent Geoapify place/accommodation discovery (`recommendations` rate-limit tier).
- `GET /api/recommendations/profile/{profile_id}` — Profile-anchored personalized recommendations (`recommendations` tier).

