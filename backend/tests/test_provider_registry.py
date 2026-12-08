import json

from dotenv import dotenv_values
from fastapi.testclient import TestClient

from app.core.config import ROOT_ENV_PATH
from app.main import app
from app.services.providers import (
    ProviderCategory,
    ProviderErrorCategory,
    ProviderNotFoundError,
    ProviderRateLimitError,
    ProviderStatus,
    ProviderTimeoutError,
    ProviderAuthenticationError,
    create_default_registry,
)

client = TestClient(app)


def test_all_expected_providers_registered_and_env_covered():
    registry = create_default_registry()
    ids = {p.provider_id for p in registry.list_all()}

    expected_ids = {
        "serpapi",
        "duffel",
        "oag",
        "oag_connections",
        "aviationstack",
        "opensky",
        "railcore",
        "railradar",
        "redbus",
        "apify",
        "transitland",
        "geoapify",
        "heigit",
        "openrouteservice",
        "open_meteo",
        "gemini",
        "openrouter",
        "groq",
    }
    assert expected_ids.issubset(ids)
    assert "grok" not in ids
    assert registry.discover_unregistered_env_vars() == []


def test_configured_credentials_are_unverified_not_healthy():
    registry = create_default_registry()

    serpapi = registry.get("serpapi")
    assert serpapi.has_credentials() is True
    health = serpapi.get_health()
    assert health.status == ProviderStatus.CONFIGURED_UNVERIFIED
    assert health.verified_live is False

    # Keyless provider is also unverified until a live check executes
    open_meteo = registry.get("open_meteo")
    assert open_meteo.has_credentials() is True
    assert open_meteo.get_health().status == ProviderStatus.CONFIGURED_UNVERIFIED
    assert open_meteo.get_health().verified_live is False

    # Only verified live success marks HEALTHY
    verified_state = open_meteo.record_verified_success()
    assert verified_state.status == ProviderStatus.HEALTHY
    assert verified_state.verified_live is True


def test_missing_credentials_and_placeholders_handled_safely():
    registry = create_default_registry(
        env_override={
            "SERPAPI_API_KEY": "your_serpapi_key_here",
            "OPENSKY_CLIENT_ID": "test-client-id",
            # OPENSKY_CLIENT_SECRET omitted intentionally
        }
    )

    serpapi = registry.get("serpapi")
    assert serpapi.has_credentials() is False
    assert serpapi.get_health().status == ProviderStatus.MISSING_CREDENTIALS
    assert serpapi.validate_configuration().missing_env_vars == ["SERPAPI_API_KEY"]

    opensky = registry.get("opensky")
    assert opensky.has_credentials() is False
    assert opensky.validate_configuration().missing_env_vars == ["OPENSKY_CLIENT_SECRET"]
    assert opensky.is_eligible_for_fallback() is False

    # Verify redBus (when omitted) and OpenRouteService reflect missing credentials cleanly
    redbus = registry.get("redbus")
    assert redbus.has_credentials() is False
    assert redbus.get_health().status == ProviderStatus.MISSING_CREDENTIALS

    # Keyless Open-Meteo remains eligible
    open_meteo = registry.get("open_meteo")
    assert open_meteo.has_credentials() is True
    assert open_meteo.is_eligible_for_fallback() is True


def test_disable_override_excludes_provider_from_fallback():
    registry = create_default_registry(
        env_override={
            "SERPAPI_API_KEY": "test_serp_secret",
            "DUFFEL_API_TOKEN": "test_duffel_secret",
            "PROVIDER_SERPAPI_ENABLED": "false",
        }
    )

    serpapi = registry.get("serpapi")
    assert serpapi.is_enabled is False
    assert serpapi.get_health().status == ProviderStatus.DISABLED
    assert serpapi.is_eligible_for_fallback() is False

    flight_candidates = [p.provider_id for p in registry.get_fallback_candidates(ProviderCategory.FLIGHTS)]
    assert "serpapi" not in flight_candidates
    assert flight_candidates == ["duffel"]


def test_error_classification_retry_and_fallback_cooldown():
    registry = create_default_registry(env_override={"RAILCORE_API_KEY": "rk_test_123"})
    railcore = registry.get("railcore")

    timeout_err = ProviderTimeoutError("railcore", timeout_seconds=10.0)
    assert timeout_err.category == ProviderErrorCategory.TIMEOUT
    assert railcore.is_retry_eligible(timeout_err, attempt=1) is True
    assert railcore.is_retry_eligible(timeout_err, attempt=3) is False

    rate_err = ProviderRateLimitError("railcore", retry_after_seconds=30)
    assert rate_err.category == ProviderErrorCategory.RATE_LIMIT
    assert railcore.is_retry_eligible(rate_err, attempt=2) is True

    auth_err = ProviderAuthenticationError("railcore")
    assert auth_err.category == ProviderErrorCategory.AUTHENTICATION
    assert railcore.is_retry_eligible(auth_err, attempt=1) is False

    # Recording auth failure puts provider into unavailable cooldown
    railcore.record_failure(auth_err)
    assert railcore.get_health().status == ProviderStatus.UNAVAILABLE
    assert railcore.is_eligible_for_fallback() is False


def test_category_queries_and_metadata():
    registry = create_default_registry()

    bus_ids = [p.provider_id for p in registry.get_by_category(ProviderCategory.BUSES)]
    assert bus_ids == ["redbus", "apify", "transitland"]

    transit_ids = [p.provider_id for p in registry.get_by_category(ProviderCategory.PUBLIC_TRANSPORT)]
    assert transit_ids == ["transitland"]

    serpapi = registry.get("serpapi")
    meta = serpapi.build_request_metadata(request_id="trip_abc123", attempt=1, route="DEL-GOI")
    assert meta.provider_id == "serpapi"
    assert meta.timeout_seconds == 12.0
    assert meta.metadata == {"route": "DEL-GOI"}

    try:
        registry.get("nonexistent_provider")
        assert False, "Expected ProviderNotFoundError"
    except ProviderNotFoundError:
        pass


def test_secrets_never_exposed_in_repr_summary_or_api():
    registry = create_default_registry()
    env_values = [
        val.strip()
        for val in dotenv_values(ROOT_ENV_PATH, encoding="utf-8").values()
        if val and len(val.strip()) >= 8
    ]
    assert len(env_values) > 0

    serialized_summaries = json.dumps([s.model_dump(mode="json") for s in registry.summarize()])
    serialized_reprs = " ".join(repr(p) for p in registry.list_all())
    api_list_res = client.get("/api/providers")
    api_health_res = client.get("/api/providers/health")

    assert api_list_res.status_code == 200
    assert api_health_res.status_code == 200

    combined_outputs = "\n".join(
        [serialized_summaries, serialized_reprs, api_list_res.text, api_health_res.text]
    )
    for secret in env_values:
        assert secret not in combined_outputs

    # Verify OpenRouteService reflects missing credentials and keyless Open-Meteo is unverified
    providers_by_id = {p["provider_id"]: p for p in api_list_res.json()["providers"]}
    assert providers_by_id["openrouteservice"]["status"] == "missing_credentials"
    assert providers_by_id["open_meteo"]["requires_credentials"] is False
    assert providers_by_id["open_meteo"]["status"] == "configured_unverified"
    assert providers_by_id["redbus"]["status"] == "configured_unverified"
