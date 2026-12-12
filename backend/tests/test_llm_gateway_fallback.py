import json
from typing import Any, Dict, List

import httpx
import pytest

from app.core.config import (
    DEFAULT_GEMINI_MODEL_ID,
    DEFAULT_GROQ_MODEL_ID,
    DEFAULT_OPENROUTER_MODEL_ID,
)
from app.schemas.intent import TravelIntentRequest
from app.services.llm import (
    GeminiLLMAdapter,
    GroqLLMAdapter,
    IntentExtractionService,
    IntentModelOutputError,
    LLMConfigurationError,
    LLMGateway,
    LLMProviderConfig,
    LLMRateLimitError,
    LLMTimeoutError,
    LLMUnavailableError,
    OpenRouterLLMAdapter,
    resolve_cloud_llm_configs,
)
from app.services.providers import ProviderCategory, ProviderStatus, create_default_registry


def _gemini_json_response(payload: Any, status_code: int = 200) -> httpx.Response:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return httpx.Response(
        status_code,
        json={"candidates": [{"content": {"parts": [{"text": text}]}}]},
    )


def _openai_json_response(payload: Any, model_id: str, status_code: int = 200) -> httpx.Response:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return httpx.Response(
        status_code,
        json={
            "id": "chatcmpl-test",
            "model": model_id,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text}}],
        },
    )


def _valid_intent_dict(destination: str = "Goa") -> Dict[str, Any]:
    return {
        "source": {"status": "extracted", "value": "Delhi"},
        "destination": {"status": "extracted", "value": destination},
        "departure_date": {"status": "missing", "value": None},
        "return_date": {"status": "missing", "value": None},
        "trip_duration_days": {"status": "extracted", "value": 5},
        "travelers": {"status": "extracted", "value": 2},
        "total_budget": {"status": "extracted", "value": 30000},
        "currency": {"status": "extracted", "value": "INR"},
    }


def _make_gateway(
    *,
    gemini_handler=None,
    groq_handler=None,
    openrouter_handler=None,
    env_override: Dict[str, str] | None = None,
    registry=None,
) -> LLMGateway:
    env = env_override if env_override is not None else {
        "GEMINI_API_KEY": "gem_secret_key_12345",
        "GROQ_API_KEY": "gsk_secret_key_12345",
        "OPENROUTER_API_KEY": "or_secret_key_12345",
    }
    transports = {}
    if gemini_handler is not None:
        transports["gemini"] = httpx.MockTransport(gemini_handler)
    if groq_handler is not None:
        transports["groq"] = httpx.MockTransport(groq_handler)
    if openrouter_handler is not None:
        transports["openrouter"] = httpx.MockTransport(openrouter_handler)
    return LLMGateway(transports=transports, env_override=env, provider_registry=registry)


@pytest.mark.anyio
async def test_primary_openrouter_succeeds_without_invoking_fallbacks():
    calls: List[str] = []
    captured_headers: Dict[str, str] = {}
    captured_url = ""

    def openrouter_handler(req: httpx.Request) -> httpx.Response:
        nonlocal captured_url
        calls.append("openrouter")
        captured_url = str(req.url)
        captured_headers.update(dict(req.headers))
        return _openai_json_response(_valid_intent_dict("Goa"), DEFAULT_OPENROUTER_MODEL_ID)

    def forbidden(_req: httpx.Request) -> httpx.Response:
        calls.append("fallback_should_not_run")
        return httpx.Response(500)

    registry = create_default_registry(
        env_override={
            "GEMINI_API_KEY": "gem_secret_key_12345",
            "GROQ_API_KEY": "gsk_secret_key_12345",
            "OPENROUTER_API_KEY": "or_secret_key_12345",
        }
    )
    gateway = _make_gateway(
        gemini_handler=forbidden,
        groq_handler=forbidden,
        openrouter_handler=openrouter_handler,
        registry=registry,
    )
    service = IntentExtractionService(gateway=gateway)
    res = await service.extract_intent(
        TravelIntentRequest(query="Plan a 5-day trip from Delhi to Goa for 2 under ₹30,000.")
    )

    assert calls == ["openrouter"]
    assert res.provider == "openrouter"
    assert res.model_id == DEFAULT_OPENROUTER_MODEL_ID
    assert res.fallback_used is False
    assert res.extracted_intent is not None
    assert res.extracted_intent.destination.value == "Goa"
    assert "or_secret_key_12345" not in captured_url
    assert captured_headers.get("authorization") == "Bearer or_secret_key_12345"
    assert registry.get("openrouter").get_health().status == ProviderStatus.HEALTHY


@pytest.mark.anyio
@pytest.mark.parametrize(
    "primary_failure_mode",
    ["timeout", "rate_limit", "server_error", "malformed_json", "invalid_schema"],
)
async def test_sequential_fallback_from_openrouter_to_gemini(primary_failure_mode):
    calls: List[str] = []

    def openrouter_handler(req: httpx.Request) -> httpx.Response:
        calls.append("openrouter")
        if primary_failure_mode == "timeout":
            raise httpx.ReadTimeout("OpenRouter timeout", request=req)
        if primary_failure_mode == "rate_limit":
            return httpx.Response(429, json={"error": "rate_limited"})
        if primary_failure_mode == "server_error":
            return httpx.Response(503, json={"error": "upstream_down"})
        if primary_failure_mode == "malformed_json":
            return _openai_json_response("{not valid json", DEFAULT_OPENROUTER_MODEL_ID)
        return _openai_json_response(
            {"total_budget": {"status": "extracted", "value": -100}},
            DEFAULT_OPENROUTER_MODEL_ID,
        )

    def gemini_handler(_req: httpx.Request) -> httpx.Response:
        calls.append("gemini")
        return _gemini_json_response(_valid_intent_dict("Jaipur"))

    def forbidden_groq(_req: httpx.Request) -> httpx.Response:
        calls.append("groq")
        return httpx.Response(500)

    gateway = _make_gateway(
        gemini_handler=gemini_handler,
        groq_handler=forbidden_groq,
        openrouter_handler=openrouter_handler,
    )
    service = IntentExtractionService(gateway=gateway)
    res = await service.extract_intent(
        TravelIntentRequest(query="Plan a 5-day trip from Delhi to Jaipur for 2 under ₹30,000.")
    )

    assert calls == ["openrouter", "gemini"]
    assert res.provider == "gemini"
    assert res.model_id == DEFAULT_GEMINI_MODEL_ID
    assert res.fallback_used is True
    assert res.extracted_intent is not None
    assert res.extracted_intent.destination.value == "Jaipur"
    assert any("fallback provider 'gemini'" in w for w in res.warnings)


@pytest.mark.anyio
async def test_two_stage_fallback_openrouter_and_gemini_fail_groq_succeeds():
    calls: List[str] = []

    def openrouter_handler(req: httpx.Request) -> httpx.Response:
        calls.append("openrouter")
        raise httpx.ConnectError("OpenRouter unreachable", request=req)

    def gemini_handler(_req: httpx.Request) -> httpx.Response:
        calls.append("gemini")
        return httpx.Response(429, json={"error": "gemini_rate_limit"})

    def groq_handler(_req: httpx.Request) -> httpx.Response:
        calls.append("groq")
        return _openai_json_response(_valid_intent_dict("Udaipur"), DEFAULT_GROQ_MODEL_ID)

    gateway = _make_gateway(
        gemini_handler=gemini_handler,
        groq_handler=groq_handler,
        openrouter_handler=openrouter_handler,
    )
    service = IntentExtractionService(gateway=gateway)
    res = await service.extract_intent(
        TravelIntentRequest(query="Plan a 5-day trip from Delhi to Udaipur for 2 under ₹30,000.")
    )

    assert calls == ["openrouter", "gemini", "groq"]
    assert res.provider == "groq"
    assert res.model_id == DEFAULT_GROQ_MODEL_ID
    assert res.fallback_used is True
    assert res.extracted_intent is not None
    assert res.extracted_intent.destination.value == "Udaipur"


@pytest.mark.anyio
async def test_all_providers_fail_raises_safe_error_without_secrets():
    gem_secret = "gem-top-secret-xyz-111"
    groq_secret = "gsk-top-secret-xyz-222"
    or_secret = "or-top-secret-xyz-333"

    def fail_gem(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"Error with {gem_secret}", request=req)

    def fail_groq(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"Error with {groq_secret}", request=req)

    def fail_or(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"Error with {or_secret}", request=req)

    gateway = _make_gateway(
        gemini_handler=fail_gem,
        groq_handler=fail_groq,
        openrouter_handler=fail_or,
        env_override={
            "GEMINI_API_KEY": gem_secret,
            "GROQ_API_KEY": groq_secret,
            "OPENROUTER_API_KEY": or_secret,
        },
    )
    with pytest.raises(LLMUnavailableError) as exc_info:
        await gateway.complete_structured_json(
            [{"role": "user", "content": "hi"}],
            lambda raw: json.loads(raw),
        )

    msg = str(exc_info.value)
    assert "All configured cloud LLM providers failed" in msg
    assert gem_secret not in msg
    assert groq_secret not in msg
    assert or_secret not in msg

    # All-timeout across providers yields LLMTimeoutError (504)
    timeout_gw = _make_gateway(
        gemini_handler=lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("t1", request=req)),
        groq_handler=lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("t2", request=req)),
        openrouter_handler=lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("t3", request=req)),
    )
    with pytest.raises(LLMTimeoutError):
        await timeout_gw.complete_structured_json(
            [{"role": "user", "content": "hi"}],
            lambda raw: json.loads(raw),
        )

    # All-malformed JSON across configured providers yields IntentModelOutputError (502)
    malformed_gw = _make_gateway(
        gemini_handler=lambda _req: _gemini_json_response("{bad"),
        groq_handler=lambda _req: _openai_json_response("{bad", DEFAULT_GROQ_MODEL_ID),
        openrouter_handler=lambda _req: _openai_json_response("[]", DEFAULT_OPENROUTER_MODEL_ID),
    )
    with pytest.raises(IntentModelOutputError):
        await IntentExtractionService(gateway=malformed_gw).extract_intent(
            TravelIntentRequest(query="Plan a trip from Delhi to Goa.")
        )


@pytest.mark.anyio
async def test_missing_credentials_strict_groq_naming_and_fallback_order():
    # Zero providers configured -> LLMConfigurationError
    empty_gw = LLMGateway(env_override={})
    with pytest.raises(LLMConfigurationError) as exc_info:
        await empty_gw.complete_structured_json(
            [{"role": "user", "content": "hi"}],
            lambda raw: json.loads(raw),
        )
    assert exc_info.value.status_code == 503
    assert exc_info.value.category == "configuration"
    assert "GROK_API_KEY" not in exc_info.value.safe_message
    assert "GROQ_API_KEY" in exc_info.value.safe_message

    # GROK_API_KEY MUST NOT be accepted as an alias for Groq
    grok_only_configs = resolve_cloud_llm_configs(env_override={"GROK_API_KEY": "legacy_grok_key"})
    assert grok_only_configs.gemini.api_key is None
    assert grok_only_configs.groq.api_key is None
    assert grok_only_configs.openrouter.api_key is None

    grok_only_gw = LLMGateway(env_override={"GROK_API_KEY": "legacy_grok_key"})
    with pytest.raises(LLMConfigurationError):
        await grok_only_gw.complete_structured_json(
            [{"role": "user", "content": "hi"}],
            lambda raw: json.loads(raw),
        )

    # GROQ_API_KEY resolves strictly into groq config
    groq_configs = resolve_cloud_llm_configs(env_override={"GROQ_API_KEY": "gsk_valid_groq_key"})
    assert groq_configs.groq.provider_id == "groq"
    assert groq_configs.groq.api_key == "gsk_valid_groq_key"

    # Registry enforces strict 'groq' naming (not 'grok') and priority: gemini -> groq -> openrouter
    grok_only_registry = create_default_registry(env_override={"GROK_API_KEY": "legacy_grok_key"})
    assert grok_only_registry.get("groq").has_credentials() is False

    registry = create_default_registry(
        env_override={
            "GEMINI_API_KEY": "g_key",
            "GROQ_API_KEY": "k_key",
            "OPENROUTER_API_KEY": "o_key",
        }
    )
    ordered = [p.provider_id for p in registry.get_by_category(ProviderCategory.LLM)]
    assert ordered == ["gemini", "groq", "openrouter"]
    assert registry.get("groq").has_credentials() is True

