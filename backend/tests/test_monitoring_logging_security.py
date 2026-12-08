from datetime import date, timedelta
import json
import logging
from pathlib import Path
from typing import List

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.config import (
    DEFAULT_GEMINI_MODEL_ID,
    DEFAULT_GROQ_MODEL_ID,
    ROOT_ENV_PATH,
    Settings,
)
from app.core.logging_config import (
    StructuredJsonFormatter,
    bind_request_context,
    configure_logging,
    log_structured_event,
    reset_request_context,
)
from app.core.monitoring import get_api_metrics
from app.core.security import ObservabilityAndSecurityMiddleware
from app.main import app
from app.services.guardrails import validate_safe_external_url
from app.services.llm import IntentExtractionService, LLMGateway
from app.services.providers import ProviderUnavailableError, get_provider_registry
from app.schemas.intent import TravelIntentRequest
from dotenv import dotenv_values


def test_structured_logging_correlation_and_secret_redaction(monkeypatch, caplog):
    secret_key = "gem-super-secret-xyz-9988"
    monkeypatch.setenv("GEMINI_API_KEY", secret_key)
    configure_logging("INFO")

    # httpx/httpcore loggers are clamped to WARNING so query-string API keys are not logged
    assert logging.getLogger("httpx").level == logging.WARNING

    formatter = StructuredJsonFormatter()
    test_logger = logging.getLogger("app.test.audit")
    tokens = bind_request_context(
        request_id="req_corr_1234",
        endpoint="POST /api/trips/plan",
        workflow_id="trip_abc999",
    )
    try:
        record = test_logger.makeRecord(
            name="app.test.audit",
            level=logging.INFO,
            fn="test.py",
            lno=10,
            msg=f"Calling https://api.example.com?apiKey={secret_key} Bearer tok_xyz_123",
            args=(),
            exc_info=None,
            extra={
                "structured_fields": {
                    "event": "provider_call",
                    "duration_ms": 42.5,
                    "authorization": "Bearer must_redact_header",
                    "prompt": "Secret user itinerary prompt",
                }
            },
        )
        formatted = formatter.format(record)
        parsed = json.loads(formatted)
        assert parsed["level"] == "INFO"
        assert parsed["request_id"] == "req_corr_1234"
        assert parsed["endpoint"] == "POST /api/trips/plan"
        assert parsed["workflow_id"] == "trip_abc999"
        assert parsed["event"] == "provider_call"
        assert parsed["duration_ms"] == 42.5
        assert parsed["authorization"] == "[REDACTED]"
        assert parsed["prompt"] == "[REDACTED]"
        assert secret_key not in formatted
        assert "tok_xyz_123" not in formatted
        assert "must_redact_header" not in formatted
    finally:
        reset_request_context(tokens)


def test_request_id_headers_security_headers_and_cors():
    client = TestClient(app)

    # Custom safe X-Request-ID preserved; security headers attached
    resp = client.get(
        "/api/health",
        headers={
            "X-Request-ID": "trace-ui-001",
            "X-Forwarded-Proto": "https",
        },
    )
    assert resp.status_code == 200
    assert resp.headers.get("X-Request-ID") == "trace-ui-001"
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert resp.headers.get("X-Frame-Options") == "DENY"
    assert resp.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"
    assert resp.headers.get("Permissions-Policy") == "geolocation=(), microphone=(), camera=()"
    assert resp.headers.get("Cache-Control") == "no-store"
    assert "default-src 'none'" in resp.headers.get("Content-Security-Policy", "")
    assert "max-age=31536000" in resp.headers.get("Strict-Transport-Security", "")

    # Unsafe X-Request-ID replaced cleanly
    bad_trace = client.get("/api/health", headers={"X-Request-ID": "bad\nheader value!!"})
    assert bad_trace.headers.get("X-Request-ID", "").startswith("req_")

    # CORS allows localhost:5173 and rejects untrusted origin
    allowed_opt = client.options(
        "/api/trips/plan",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert allowed_opt.status_code == 200
    assert allowed_opt.headers.get("access-control-allow-origin") == "http://localhost:5173"

    blocked_opt = client.options(
        "/api/trips/plan",
        headers={
            "Origin": "https://untrusted.attacker.example",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert blocked_opt.headers.get("access-control-allow-origin") is None


def test_liveness_readiness_separation_and_optional_provider_isolation(tmp_path: Path):
    client = TestClient(app)
    registry = get_provider_registry()
    geo = registry.get("geoapify")
    orig_tracker = geo._health_tracker

    try:
        # Force an optional provider into unavailable state
        geo.record_failure(ProviderUnavailableError("geoapify", "Upstream 503"))
        geo.record_failure(ProviderUnavailableError("geoapify", "Upstream 503"))
        geo.record_failure(ProviderUnavailableError("geoapify", "Upstream 503"))

        live = client.get("/api/health")
        assert live.status_code == 200
        assert live.json()["status"] == "ok"

        ready = client.get("/api/health/ready")
        assert ready.status_code == 200
        body = ready.json()
        assert body["status"] == "ready"
        assert body["database"]["status"] == "ok"
        assert body["optional_providers"]["degraded_or_unavailable"] >= 1
        assert body["optional_providers"]["impact"] == "degraded_gracefully"
    finally:
        geo._health_tracker = orig_tracker


@pytest.mark.anyio
async def test_llm_fallback_observability_and_metrics_without_prompt_leakage():
    metrics = get_api_metrics()
    metrics.reset()

    def gemini_503(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "gemini overloaded"})

    def groq_ok(_req: httpx.Request) -> httpx.Response:
        payload = {
            "source": {"status": "extracted", "value": "Delhi"},
            "destination": {"status": "extracted", "value": "Goa"},
            "departure_date": {"status": "missing", "value": None},
            "return_date": {"status": "missing", "value": None},
            "trip_duration_days": {"status": "extracted", "value": 4},
            "travelers": {"status": "extracted", "value": 2},
            "total_budget": {"status": "extracted", "value": 30000},
            "currency": {"status": "extracted", "value": "INR"},
        }
        return httpx.Response(
            200,
            json={
                "id": "chat-obs-1",
                "model": DEFAULT_GROQ_MODEL_ID,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": json.dumps(payload)}}],
            },
        )

    gateway = LLMGateway(
        env_override={
            "GEMINI_API_KEY": "gem_obs_secret_key",
            "GROQ_API_KEY": "gsk_obs_secret_key",
        },
        transports={
            "gemini": httpx.MockTransport(gemini_503),
            "groq": httpx.MockTransport(groq_ok),
        },
    )
    service = IntentExtractionService(gateway=gateway)
    user_query = "SENSITIVE_PRIVATE_PROMPT plan 4 day Delhi to Goa trip for 2 under 30000 INR"
    res = await service.extract_intent(TravelIntentRequest(query=user_query))
    assert res.provider == "groq"
    assert res.fallback_used is True

    snap = metrics.snapshot()
    assert snap["llm"]["fallback_activations"] == 1
    assert snap["llm"]["providers"]["gemini"]["failures"] == 1
    assert snap["llm"]["providers"]["groq"]["successes"] == 1

    # Metrics endpoint must expose observability counters without secrets or prompts
    client = TestClient(app)
    m_resp = client.get("/api/metrics")
    assert m_resp.status_code == 200
    m_text = json.dumps(m_resp.json())
    assert "SENSITIVE_PRIVATE_PROMPT" not in m_text
    assert "gem_obs_secret_key" not in m_text
    assert "gsk_obs_secret_key" not in m_text
    env_secrets = [
        val.strip()
        for val in dotenv_values(ROOT_ENV_PATH, encoding="utf-8").values()
        if val and len(val.strip()) >= 8
    ]
    for secret in env_secrets:
        assert secret not in m_text


def test_payload_size_limit_url_ssrf_guard_production_config_and_error_sanitization():
    # Production settings enforce debug=False and docs disabled by default
    prod_settings = Settings(environment="production", debug=True, max_request_body_bytes=1024)
    assert prod_settings.is_production() is True
    assert prod_settings.is_debug_enabled() is False
    assert prod_settings.effective_log_level() == "INFO"
    assert prod_settings.effective_docs_enabled() is False

    # External URL validator blocks loopback, localhost, and cloud metadata/private IPs
    assert validate_safe_external_url("https://example.com/hotel/goa") is not None
    assert validate_safe_external_url("http://localhost:8000/admin") is None
    assert validate_safe_external_url("http://127.0.0.1:8080/internal") is None
    assert validate_safe_external_url("http://169.254.169.254/latest/meta-data/") is None
    assert validate_safe_external_url("http://10.0.0.5/secret") is None

    # Isolated app verifying 413 payload limit + sanitized 500 error without stack trace
    hardened_app = FastAPI(debug=prod_settings.is_debug_enabled())
    hardened_app.add_middleware(ObservabilityAndSecurityMiddleware, settings=prod_settings)

    @hardened_app.post("/echo")
    async def _echo(payload: dict):
        return payload

    @hardened_app.get("/boom")
    async def _boom():
        raise RuntimeError("Internal secret DB path /var/data/secret_token=abcd1234")

    test_client = TestClient(hardened_app, raise_server_exceptions=False)

    oversize = {"data": "x" * 2048}
    r413 = test_client.post("/echo", json=oversize)
    assert r413.status_code == 413
    assert r413.json()["errors"]["payload"] == "Request payload is too large."

    r500 = test_client.get("/boom")
    assert r500.status_code == 500
    body500 = r500.json()
    assert body500["message"] == "An unexpected internal server error occurred."
    assert "Traceback" not in json.dumps(body500)
    assert "abcd1234" not in json.dumps(body500)
    assert body500.get("request_id", "").startswith("req_")

