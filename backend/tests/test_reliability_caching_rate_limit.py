import asyncio
from datetime import date, datetime, timedelta, timezone
import json
import random
from typing import Any, Dict, List

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import (
    DEFAULT_GEMINI_BASE_URL,
    DEFAULT_GEMINI_MODEL_ID,
    DEFAULT_GROQ_BASE_URL,
    DEFAULT_GROQ_MODEL_ID,
    ROOT_ENV_PATH,
)
from app.core.rate_limit import RateLimitRule, SlidingWindowRateLimiter
from app.main import app
from app.services.flights import get_flight_adapter
from app.services.flights.models import FlightOfferQuery
from app.services.llm import (
    GeminiLLMAdapter,
    GroqLLMAdapter,
    LLMGateway,
    LLMProviderConfig,
)
from app.services.places import get_places_adapter
from app.services.places.models import PlaceSearchQuery
from app.services.providers import (
    CircuitBreakerState,
    ProviderAuthenticationError,
    ProviderCategory,
    ProviderCircuitOpenError,
    ProviderRateLimitError,
    ProviderResilienceConfig,
    ProviderResponseCache,
    ProviderRetryPolicy,
    ProviderStatus,
    ProviderTimeoutError,
    ProviderUnavailableError,
    create_default_registry,
    execute_resilient_http_json,
)
from app.services.providers.health import ProviderHealthTracker
from app.services.providers.resilience import (
    build_httpx_timeout,
    compute_retry_delay_seconds,
    parse_retry_after_seconds,
    sanitize_cache_params,
)
from app.services.weather import get_weather_adapter
from app.services.weather.models import WeatherForecastQuery
from dotenv import dotenv_values


class _ManualClock:
    def __init__(self) -> None:
        self.monotonic_now = 1000.0
        self.utc_now = datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc)

    def monotonic(self) -> float:
        return self.monotonic_now

    def utc(self) -> datetime:
        return self.utc_now

    def advance(self, seconds: float) -> None:
        self.monotonic_now += seconds
        self.utc_now += timedelta(seconds=seconds)


def test_timeout_config_backoff_jitter_and_retry_after_parsing():
    timeout = build_httpx_timeout(read_timeout_seconds=12.0, connect_timeout_seconds=3.5)
    assert timeout.connect == 3.5
    assert timeout.read == 12.0
    assert timeout.write == 10.0

    # Connect timeout capped by read timeout when read timeout is smaller
    tight_timeout = build_httpx_timeout(read_timeout_seconds=2.0, connect_timeout_seconds=5.0)
    assert tight_timeout.connect == 2.0
    assert tight_timeout.read == 2.0

    policy = ProviderRetryPolicy(max_retries=3, backoff_seconds=0.5)
    rng = random.Random(42)
    d1 = compute_retry_delay_seconds(1, policy, max_backoff_seconds=8.0, jitter_ratio=0.25, rng=rng)
    d2 = compute_retry_delay_seconds(2, policy, max_backoff_seconds=8.0, jitter_ratio=0.25, rng=rng)
    assert 0.375 <= d1 <= 0.625
    assert 0.75 <= d2 <= 1.25

    # Numeric & HTTP-date Retry-After headers
    assert parse_retry_after_seconds(httpx.Headers({"Retry-After": "12.5"})) == 12.5
    now = datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc)
    future_http = "Mon, 07 Dec 2026 12:00:25 GMT"
    parsed_delta = parse_retry_after_seconds(httpx.Headers({"Retry-After": future_http}), now=now)
    assert parsed_delta == pytest.approx(25.0, abs=0.5)


@pytest.mark.anyio
async def test_transient_retries_recover_and_permanent_errors_do_not_retry():
    reg = create_default_registry(
        env_override={"GEOAPIFY_API_KEY": "geo_secret_retry"},
        resilience_config=ProviderResilienceConfig(
            max_retries_override=2,
            backoff_seconds_override=0.1,
            max_retry_wait_seconds=1.0,
            cache_enabled=False,
        ),
    )
    geo_prov = reg.get("geoapify")

    attempts = 0
    sleeps: List[float] = []

    async def fake_sleep(sec: float) -> None:
        sleeps.append(sec)

    def flaky_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(503, json={"error": "temporarily_down"})
        if attempts == 2:
            return httpx.Response(429, headers={"Retry-After": "0.2"})
        return httpx.Response(200, json={"ok": True})

    payload, _, _ = await execute_resilient_http_json(
        geo_prov,
        "GET",
        "https://api.geoapify.com/v1/geocode/search",
        transport=httpx.MockTransport(flaky_handler),
        params={"text": "Goa", "apiKey": "geo_secret_retry"},
        sleep_fn=fake_sleep,
        rng=random.Random(1),
    )
    assert payload == {"ok": True}
    assert attempts == 3
    assert len(sleeps) == 2
    assert sleeps[1] >= 0.2

    # Permanent 401/403 and 400 validation errors must execute strictly once without retry
    auth_calls = 0

    def auth_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal auth_calls
        auth_calls += 1
        return httpx.Response(401, json={"message": "bad key"})

    with pytest.raises(ProviderAuthenticationError):
        await execute_resilient_http_json(
            create_default_registry(env_override={"GEOAPIFY_API_KEY": "bad"}).get("geoapify"),
            "GET",
            "https://api.geoapify.com/v2/places",
            transport=httpx.MockTransport(auth_handler),
            sleep_fn=fake_sleep,
        )
    assert auth_calls == 1

    bad_req_calls = 0

    def bad_req_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal bad_req_calls
        bad_req_calls += 1
        return httpx.Response(400, json={"message": "invalid parameter"})

    with pytest.raises(Exception):
        await execute_resilient_http_json(
            create_default_registry(env_override={"GEOAPIFY_API_KEY": "ok"}).get("geoapify"),
            "GET",
            "https://api.geoapify.com/v2/places",
            transport=httpx.MockTransport(bad_req_handler),
            sleep_fn=fake_sleep,
        )
    assert bad_req_calls == 1


@pytest.mark.anyio
async def test_long_retry_after_trips_cooldown_without_blocking():
    reg = create_default_registry(
        env_override={"SERPAPI_API_KEY": "serp_secret_429"},
        resilience_config=ProviderResilienceConfig(
            max_retries_override=2,
            max_retry_wait_seconds=2.0,
        ),
    )
    serp = reg.get("serpapi")
    calls = 0
    sleeps: List[float] = []

    async def fake_sleep(sec: float) -> None:
        sleeps.append(sec)

    def rate_limited(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, headers={"Retry-After": "45"})

    with pytest.raises(ProviderRateLimitError) as exc_info:
        await execute_resilient_http_json(
            serp,
            "GET",
            "https://serpapi.com/search",
            transport=httpx.MockTransport(rate_limited),
            sleep_fn=fake_sleep,
        )
    assert exc_info.value.metadata["retry_after_seconds"] == 45.0
    assert calls == 1
    assert sleeps == []
    health = serp.get_health()
    assert health.circuit_state == CircuitBreakerState.OPEN
    assert health.cooldown_until is not None


@pytest.mark.anyio
async def test_circuit_breaker_opens_blocks_calls_then_recovers_via_half_open():
    clock = _ManualClock()
    reg = create_default_registry(
        resilience_config=ProviderResilienceConfig(
            max_retries_override=0,
            circuit_failure_threshold=3,
            circuit_cooldown_seconds=30,
            cache_enabled=False,
        )
    )
    provider = reg.get("open_meteo")
    provider._health_tracker = ProviderHealthTracker(
        provider_id="open_meteo",
        initial_status=ProviderStatus.CONFIGURED_UNVERIFIED,
        credentials_configured=True,
        failure_threshold=3,
        cooldown_seconds=30,
        now_fn=clock.utc,
    )

    transport_calls = 0

    def failing_then_ok(_req: httpx.Request) -> httpx.Response:
        nonlocal transport_calls
        transport_calls += 1
        if transport_calls <= 3:
            return httpx.Response(503, json={"error": "down"})
        return httpx.Response(200, json={"latitude": 15.5, "current": {"temperature_2m": 28.0}})

    transport = httpx.MockTransport(failing_then_ok)

    for _ in range(3):
        with pytest.raises(ProviderUnavailableError):
            await execute_resilient_http_json(
                provider,
                "GET",
                "https://api.open-meteo.com/v1/forecast",
                transport=transport,
            )

    assert transport_calls == 3
    assert provider.get_health().circuit_state == CircuitBreakerState.OPEN
    assert provider.is_eligible_for_fallback() is False

    # During open window, requests must fail fast without hitting HTTP transport
    with pytest.raises(ProviderCircuitOpenError):
        await execute_resilient_http_json(
            provider,
            "GET",
            "https://api.open-meteo.com/v1/forecast",
            transport=transport,
        )
    assert transport_calls == 3

    # Advance past 30s cooldown -> half-open probe allowed and recovers circuit
    clock.advance(31.0)
    payload, _, _ = await execute_resilient_http_json(
        provider,
        "GET",
        "https://api.open-meteo.com/v1/forecast",
        transport=transport,
    )
    provider.record_verified_success()
    assert transport_calls == 4
    assert payload["latitude"] == 15.5
    assert provider.get_health().circuit_state == CircuitBreakerState.CLOSED
    assert provider.get_health().status == ProviderStatus.HEALTHY


@pytest.mark.anyio
async def test_llm_gateway_skips_open_circuit_and_supports_bounded_retries():
    clock = _ManualClock()
    reg = create_default_registry(
        env_override={
            "GEMINI_API_KEY": "gem_cb_secret",
            "GROQ_API_KEY": "gsk_cb_secret",
        }
    )
    gemini_prov = reg.get("gemini")
    gemini_prov._health_tracker = ProviderHealthTracker(
        provider_id="gemini",
        initial_status=ProviderStatus.CONFIGURED_UNVERIFIED,
        credentials_configured=True,
        failure_threshold=2,
        cooldown_seconds=60,
        now_fn=clock.utc,
    )
    # Trip Gemini's circuit breaker
    gemini_prov.record_failure(ProviderUnavailableError("gemini", "503"))
    gemini_prov.record_failure(ProviderUnavailableError("gemini", "503"))
    assert gemini_prov.get_health().circuit_state == CircuitBreakerState.OPEN

    calls: List[str] = []

    def forbidden_gemini(_req: httpx.Request) -> httpx.Response:
        calls.append("gemini")
        return httpx.Response(500)

    def groq_ok(_req: httpx.Request) -> httpx.Response:
        calls.append("groq")
        return httpx.Response(
            200,
            json={
                "id": "chat-1",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": json.dumps({"ok": True})}}],
            },
        )

    gateway = LLMGateway(
        provider_registry=reg,
        adapters=[
            GeminiLLMAdapter(
                LLMProviderConfig(
                    provider_id="gemini",
                    api_key="gem_cb_secret",
                    base_url=DEFAULT_GEMINI_BASE_URL,
                    model_id=DEFAULT_GEMINI_MODEL_ID,
                ),
                transport=httpx.MockTransport(forbidden_gemini),
            ),
            GroqLLMAdapter(
                LLMProviderConfig(
                    provider_id="groq",
                    api_key="gsk_cb_secret",
                    base_url=DEFAULT_GROQ_BASE_URL,
                    model_id=DEFAULT_GROQ_MODEL_ID,
                ),
                transport=httpx.MockTransport(groq_ok),
            ),
        ],
    )
    parsed, meta = await gateway.complete_structured_json(
        [{"role": "user", "content": "hi"}],
        lambda raw: json.loads(raw),
    )
    assert parsed == {"ok": True}
    assert calls == ["groq"]
    assert meta.provider_id == "groq"
    assert meta.fallback_used is True
    assert meta.attempts[0].error_category == "circuit_open"

    # Also verify LLM adapter bounded retry with Retry-After when max_retries > 0
    retry_calls = 0
    retry_sleeps: List[float] = []

    async def fake_sleep(sec: float) -> None:
        retry_sleeps.append(sec)

    def gemini_retry_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal retry_calls
        retry_calls += 1
        if retry_calls == 1:
            return httpx.Response(429, headers={"Retry-After": "0.1"})
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": json.dumps({"retried": True})}]}}]},
        )

    gem_retry = GeminiLLMAdapter(
        LLMProviderConfig(
            provider_id="gemini",
            api_key="gem_cb_secret",
            base_url=DEFAULT_GEMINI_BASE_URL,
            model_id=DEFAULT_GEMINI_MODEL_ID,
            max_retries=2,
            retry_backoff_seconds=0.05,
        ),
        transport=httpx.MockTransport(gemini_retry_handler),
        sleep_fn=fake_sleep,
        rng=random.Random(7),
    )
    raw = await gem_retry.complete_json([{"role": "user", "content": "hi"}])
    assert json.loads(raw) == {"retried": True}
    assert retry_calls == 2
    assert len(retry_sleeps) == 1


@pytest.mark.anyio
async def test_read_only_ttl_caching_expiration_secret_hygiene_and_single_flight():
    clock = _ManualClock()
    cache = ProviderResponseCache(enabled=True, max_entries=64, clock=clock.monotonic)
    resilience_cfg = ProviderResilienceConfig(
        max_retries_override=0,
        cache_enabled=True,
        cache_geocode_ttl_seconds=60.0,
        cache_places_ttl_seconds=30.0,
        cache_weather_ttl_seconds=45.0,
    )
    reg = create_default_registry(
        env_override={"GEOAPIFY_API_KEY": "geo_secret_never_cached"},
        resilience_config=resilience_cfg,
        response_cache=cache,
    )

    assert sanitize_cache_params({"text": "Goa", "apiKey": "geo_secret", "token": "abc"}) == {
        "text": "Goa"
    }

    http_calls = 0
    concurrent_gate = asyncio.Event()

    async def async_geo_handler(req: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        # Simulate short async delay so concurrent callers hit inflight deduplication
        await asyncio.sleep(0.03)
        if "error_city" in str(req.url):
            return httpx.Response(503, json={"error": "upstream_fail"})
        return httpx.Response(
            200,
            json={
                "features": [
                    {
                        "properties": {
                            "place_id": "city_goa",
                            "lat": 15.2993,
                            "lon": 74.124,
                            "formatted": f"Goa call #{http_calls}",
                        }
                    }
                ]
            },
        )

    adapter = get_places_adapter(
        "geoapify",
        registry=reg,
        transport=httpx.MockTransport(async_geo_handler),
    )

    # 6 simultaneous identical geocode calls coalesce into 1 upstream HTTP call
    results = await asyncio.gather(*(adapter.geocode_location("Goa") for _ in range(6)))
    assert http_calls == 1
    assert all(r is not None and r.formatted == "Goa call #1" for r in results)

    # Repeat call within TTL hits cache without network I/O
    cached_res = await adapter.geocode_location("Goa")
    assert cached_res is not None and cached_res.formatted == "Goa call #1"
    assert http_calls == 1
    assert cache.stats()["coalesced_requests"] == 5
    assert cache.stats()["hits"] >= 1
    assert "geo_secret_never_cached" not in json.dumps(cache.stats())

    # Different query parameter misses cache cleanly
    await adapter.geocode_location("Jaipur")
    assert http_calls == 2

    # Advance past 60s geocode TTL -> entry expires and refreshes
    clock.advance(61.0)
    refreshed = await adapter.geocode_location("Goa")
    assert http_calls == 3
    assert refreshed is not None and refreshed.formatted == "Goa call #3"

    # Transient errors are NEVER cached
    for _ in range(2):
        with pytest.raises(ProviderUnavailableError):
            await adapter.geocode_location("error_city")
    assert http_calls == 5

    # Open-Meteo error payloads (HTTP 200 with error=True) are NOT cached; valid forecasts ARE cached
    weather_calls = 0

    def weather_handler(req: httpx.Request) -> httpx.Response:
        nonlocal weather_calls
        weather_calls += 1
        if weather_calls == 1:
            return httpx.Response(200, json={"error": True, "reason": "bad grid"})
        return httpx.Response(
            200,
            json={
                "latitude": 15.29,
                "longitude": 74.12,
                "current": {"temperature_2m": 30.0, "weather_code": 0},
            },
        )

    weather = get_weather_adapter(
        "open_meteo",
        registry=reg,
        transport=httpx.MockTransport(weather_handler),
    )
    q = WeatherForecastQuery(latitude=15.29, longitude=74.12, include_hourly=False, include_daily=False)
    with pytest.raises(Exception):
        await weather.get_forecast(q)
    assert weather_calls == 1
    # Retry succeeds and populates cache
    fc1 = await weather.get_forecast(q)
    fc2 = await weather.get_forecast(q)
    assert fc1.current is not None and fc1.current.temperature_c == 30.0
    assert fc2.current is not None and fc2.current.temperature_c == 30.0
    assert weather_calls == 2

    # Live flight availability/offers are NEVER cached across repeated calls
    flight_reg = create_default_registry(
        env_override={"SERPAPI_API_KEY": "serp_live_key"},
        resilience_config=resilience_cfg,
        response_cache=cache,
    )
    flight_calls = 0

    def flight_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal flight_calls
        flight_calls += 1
        return httpx.Response(200, json={"best_flights": [], "other_flights": []})

    serpapi = get_flight_adapter(
        "serpapi",
        registry=flight_reg,
        transport=httpx.MockTransport(flight_handler),
    )
    fq = FlightOfferQuery(
        origin_iata="DEL",
        destination_iata="GOI",
        departure_date=date.today() + timedelta(days=10),
    )
    await serpapi.search_offers(fq)
    await serpapi.search_offers(fq)
    assert flight_calls == 2


def test_fastapi_rate_limiting_and_safe_provider_health_endpoint():
    clock = _ManualClock()
    original_limiter = app.state.rate_limiter
    test_limiter = SlidingWindowRateLimiter(
        enabled=True,
        plan_rule=RateLimitRule("plan", 2, 60),
        llm_rule=RateLimitRule("llm", 3, 60),
        recommendations_rule=RateLimitRule("recommendations", 2, 60),
        default_rule=RateLimitRule("default", 10, 60),
        clock=clock.monotonic,
    )
    app.state.rate_limiter = test_limiter
    try:
        client = TestClient(app)
        # Expensive planning endpoint hits 429 on 3rd attempt (validation/plan route both rate-limited at plan tier)
        bad_payload = {
            "source": "Delhi",
            "destination": "Goa",
            "departure_date": (date.today() + timedelta(days=5)).isoformat(),
            "return_date": (date.today() + timedelta(days=2)).isoformat(),
            "travelers": 1,
            "total_budget": 10000,
            "currency": "INR",
            "travel_preferences": ["Beaches"],
        }
        r1 = client.post("/api/trips/plan", json=bad_payload)
        r2 = client.post("/api/trips/plan", json=bad_payload)
        r3 = client.post("/api/trips/plan", json=bad_payload)
        assert r1.status_code == 422
        assert r1.headers.get("X-RateLimit-Limit") == "2"
        assert r1.headers.get("X-RateLimit-Remaining") == "1"
        assert r2.status_code == 422
        assert r3.status_code == 429
        assert int(r3.headers["Retry-After"]) >= 1
        assert "rate_limit" in r3.json()["errors"]

        # Recommendations tier enforced independently
        rec1 = client.post("/api/recommendations", json={})
        rec2 = client.post("/api/recommendations", json={})
        rec3 = client.post("/api/recommendations", json={})
        assert rec1.status_code == 200
        assert rec2.status_code == 200
        assert rec3.status_code == 429

        # Health endpoint remains accessible and never leaks secrets
        health_resp = client.get("/api/providers/health")
        assert health_resp.status_code == 200
        health_body = health_resp.json()
        assert "circuit_open_count" in health_body
        assert "cache_stats" in health_body
        serialized = json.dumps(health_body)
        env_secrets = [
            val.strip()
            for val in dotenv_values(ROOT_ENV_PATH, encoding="utf-8").values()
            if val and len(val.strip()) >= 8
        ]
        for secret in env_secrets:
            assert secret not in serialized

        # Advancing clock past 60s window restores quota cleanly
        clock.advance(61.0)
        r4 = client.post("/api/trips/plan", json=bad_payload)
        assert r4.status_code == 422
    finally:
        app.state.rate_limiter = original_limiter

