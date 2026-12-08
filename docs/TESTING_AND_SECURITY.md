# Testing, Reliability & Security Guide

This guide documents automated test execution, dependency security audit status, observability features, and known limitations in TripMate AI.

---

## 1. Automated Test Execution

### Backend Tests (Pytest)
Run all backend tests (35 test files under [backend/tests/](../backend/tests)):
```powershell
cd "C:\Users\mishr\OneDrive\Desktop\TripMate AI\backend"
.\.venv\Scripts\pytest.exe -v
```

Run targeted verification groups:
- **Deployment, Monitoring, Security & Reliability** (53 tests):
  ```powershell
  .\.venv\Scripts\pytest.exe -v tests/test_monitoring_logging_security.py tests/test_reliability_caching_rate_limit.py tests/test_deployment_config.py tests/test_provider_registry.py tests/test_guardrails.py tests/test_trips_api.py tests/test_parallel_workflow.py
  ```
- **Persistent SQLite Memory, Recommendations & Performance**:
  ```powershell
  .\.venv\Scripts\pytest.exe -v tests/test_performance_optimizations.py tests/test_persistent_memory.py tests/test_personalized_recommendations.py tests/test_travel_profile.py
  ```
- **Cloud LLM Fallback & Intent / Modification Flows**:
  ```powershell
  .\.venv\Scripts\pytest.exe -v tests/test_llm_gateway_fallback.py tests/test_intent_extraction.py tests/test_intent_mapping_and_preview.py tests/test_clarification_flow.py tests/test_trip_modification.py
  ```

### Frontend Verification
From [frontend/](../frontend):
```powershell
cd "C:\Users\mishr\OneDrive\Desktop\TripMate AI\frontend"
npx tsc --noEmit     # TypeScript strict typecheck
npm test             # 21 unit & SSR render tests (node tests/run-tests.mjs)
npm run build        # Production TypeScript + Vite build into frontend/dist
```

---

## 2. Dependency Security Audit Status

| Layer | Command | Observed Result |
| --- | --- | --- |
| **Frontend (`frontend/`)** | `npm audit --omit=dev` and `npm audit` | **`found 0 vulnerabilities`** |
| **Backend (`backend/`)** | `pip show pip-audit` / `pip-audit` | **`pip-audit` is not installed** in `backend/.venv` — external Python CVE database scanning was not run locally |

To run a Python dependency audit in an environment with `pip-audit` installed:
```powershell
pip install pip-audit
pip-audit -r backend/requirements.txt
```

---

## 3. Implemented Reliability, Observability & Security Controls

- **Structured JSON Logging & Request Correlation**: Every request tracks `X-Request-ID`, endpoint, execution `duration_ms`, and LangGraph `workflow_id` via `contextvars` ([logging_config.py](../backend/app/core/logging_config.py)); secrets, tokens, auth headers, and prompts are redacted, and `httpx`/`httpcore` loggers are clamped to `WARNING` so query-string API keys are not logged.
- **Health vs. Readiness Separation**: `/api/health` checks process liveness (`200 OK` regardless of optional external provider outages); `/api/health/ready` checks SQLite persistence; `/api/metrics` and `/api/providers/health` expose telemetry without credentials.
- **API Reliability & Rate Limiting**: Bounded retries with exponential backoff + jitter, `Retry-After` cooldowns, circuit breakers (`closed` / `open` / `half_open`), read-only single-flight TTL caching, and sliding-window rate limits per endpoint tier (`plan`, `llm`, `recommendations`, `default`).
- **HTTP & Input Hardening**: Security HTTP headers (`nosniff`, `DENY`, `Referrer-Policy`, `Permissions-Policy`, `Cache-Control: no-store`, API CSP, and production HSTS), `1 MiB` request body size guard (`413`), narrowed CORS methods/headers, SSRF/private-IP URL filtering in guardrails, disabled `debug`/OpenAPI docs in production by default, sanitized `500` error handling without tracebacks, and `0o600` POSIX SQLite file permissions.

---

## 4. Known Limitations

1. **No User Authentication Layer**: Profile, trip history, modification, `/api/metrics`, and `/api/providers*` endpoints currently operate without bearer tokens or user sign-in (cross-profile checks verify supplied `profile_id` ownership). Add signed authentication and restrict diagnostic endpoints before exposing multi-tenant public accounts.
2. **Single-Process In-Memory Rate Limit & Cache**: Rate limiting, metrics counters, and TTL caches run in memory and assume `--workers 1` for Uvicorn. Horizontal multi-instance scaling would require an external shared store (e.g., Redis) and a client/server database (e.g., PostgreSQL).
3. **Unverified External Provider Accounts Without Live Keys**: Adapter tests validate protocol parsing, retry/circuit-breaker handling, and error mapping via `httpx.MockTransport`. Live upstream execution depends on active valid credentials and vendor quota in `.env` / Render environment.
4. **Pending Python `pip-audit` Scan & Live Render Provisioning**: Frontend `npm audit` passed with 0 vulnerabilities, whereas Python `pip-audit` was not installed in `.venv` and live Render deployment has not yet been provisioned.

