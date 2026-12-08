import json
from typing import Any, Dict, List

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.routes import trips as trips_routes
from app.core.config import DEFAULT_GEMINI_BASE_URL, DEFAULT_GEMINI_MODEL_ID
from app.main import app
from app.schemas.intent import (
    MAX_INTENT_QUERY_LENGTH,
    FieldExtractionStatus,
    TravelIntent,
)
from app.schemas.trip import CurrencyCode, TransportPreference, TravelPreference
from app.services.llm import (
    GeminiLLMAdapter,
    GroqLLMAdapter,
    IntentExtractionService,
    LLMGateway,
    LLMProviderConfig,
)
from app.services.providers import ProviderCategory, create_default_registry


def _mock_gemini_response_payload(content: Any) -> Dict[str, Any]:
    raw_text = content if isinstance(content, str) else json.dumps(content)
    return {
        "candidates": [
            {
                "content": {
                    "parts": [{"text": raw_text}],
                }
            }
        ]
    }


def _make_mock_service(
    handler,
    *,
    base_url: str = DEFAULT_GEMINI_BASE_URL,
    model_id: str = DEFAULT_GEMINI_MODEL_ID,
    api_key: str = "gem_test_key_12345",
    timeout_seconds: float = 15.0,
) -> IntentExtractionService:
    adapter = GeminiLLMAdapter(
        LLMProviderConfig(
            provider_id="gemini",
            api_key=api_key,
            base_url=base_url,
            model_id=model_id,
            timeout_seconds=timeout_seconds,
        ),
        transport=httpx.MockTransport(handler),
    )
    return IntentExtractionService(gateway=LLMGateway(adapters=[adapter]))


def _field(status: str, value: Any = None, *, raw_text: str | None = None, notes: str | None = None, confidence: float | None = 0.95) -> Dict[str, Any]:
    return {
        "status": status,
        "value": value,
        "raw_text": raw_text,
        "confidence": confidence if status == "extracted" else None,
        "notes": notes,
    }


@pytest.fixture
def api_client():
    app.dependency_overrides.clear()
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


def test_1_basic_complete_travel_intent_extraction(api_client):
    recorded_requests: List[Dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        recorded_requests.append(
            {
                "url": str(request.url),
                "body": json.loads(request.content.decode("utf-8")),
            }
        )
        return httpx.Response(
            200,
            json=_mock_gemini_response_payload(
                {
                    "source": _field("extracted", "Mumbai"),
                    "destination": _field("extracted", "Goa"),
                    "departure_date": _field("extracted", "2027-01-10"),
                    "return_date": _field("extracted", "2027-01-14"),
                    "trip_duration_days": _field("extracted", 5),
                    "travelers": _field("extracted", 2),
                    "total_budget": _field("extracted", 45000),
                    "currency": _field("extracted", "INR"),
                    "transport_preference": _field("extracted", "flight"),
                    "include_hotel_recommendations": _field("extracted", True),
                    "travel_preferences": _field("extracted", ["Beaches", "Local Food"]),
                    "interests_and_activities": _field("extracted", ["beach hopping", "seafood"]),
                    "accommodation_preferences": _field("extracted", ["beachfront resort"]),
                    "constraints": _field("unspecified"),
                }
            ),
        )

    app.dependency_overrides[trips_routes.get_intent_extraction_service] = lambda: _make_mock_service(handler)

    res = api_client.post(
        "/api/trips/intent",
        json={
            "query": (
                "Plan a 5-day flight trip from Mumbai to Goa from 2027-01-10 to 2027-01-14 "
                "for 2 travelers under ₹45,000 staying in a beachfront resort for beaches and local food."
            )
        },
    )

    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "extracted"
    assert body["provider"] == "gemini"
    assert body["model_id"] == DEFAULT_GEMINI_MODEL_ID
    assert body["missing_required_fields"] == []
    assert body["unresolved_fields"] == []
    assert body["error"] is None

    intent = body["extracted_intent"]
    assert intent["source"]["value"] == "Mumbai"
    assert intent["destination"]["value"] == "Goa"
    assert intent["departure_date"]["value"] == "2027-01-10"
    assert intent["return_date"]["value"] == "2027-01-14"
    assert intent["trip_duration_days"]["value"] == 5
    assert intent["travelers"]["value"] == 2
    assert intent["total_budget"]["value"] == 45000.0
    assert intent["currency"]["value"] == CurrencyCode.INR.value
    assert intent["transport_preference"]["value"] == TransportPreference.FLIGHT.value
    assert intent["include_hotel_recommendations"]["value"] is True
    assert intent["travel_preferences"]["value"] == [
        TravelPreference.BEACHES.value,
        TravelPreference.LOCAL_FOOD.value,
    ]

    assert len(recorded_requests) == 1
    assert recorded_requests[0]["url"].endswith(f"/models/{DEFAULT_GEMINI_MODEL_ID}:generateContent")
    assert recorded_requests[0]["body"]["generationConfig"]["responseMimeType"] == "application/json"


def test_2_missing_departure_date_example(api_client):
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_mock_gemini_response_payload(
                {
                    "source": _field("extracted", "Delhi"),
                    "destination": _field("extracted", "Goa"),
                    "departure_date": _field("missing"),
                    "return_date": _field("missing"),
                    "trip_duration_days": _field("extracted", 5),
                    "travelers": _field("extracted", 2),
                    "total_budget": _field("extracted", 30000),
                    "currency": _field("extracted", "₹"),
                    "transport_preference": _field("unspecified"),
                    "include_hotel_recommendations": _field("unspecified"),
                    "travel_preferences": _field("unspecified"),
                    "interests_and_activities": _field("unspecified"),
                    "accommodation_preferences": _field("unspecified"),
                    "constraints": _field("unspecified"),
                }
            ),
        )

    app.dependency_overrides[trips_routes.get_intent_extraction_service] = lambda: _make_mock_service(handler)

    res = api_client.post(
        "/api/trips/intent",
        json={"query": "Plan a 5-day trip from Delhi to Goa for two people under ₹30,000."},
    )

    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "incomplete"
    assert body["missing_required_fields"] == ["departure_date"]
    intent = body["extracted_intent"]
    assert intent["source"]["value"] == "Delhi"
    assert intent["destination"]["value"] == "Goa"
    assert intent["trip_duration_days"]["value"] == 5
    assert intent["travelers"]["value"] == 2
    assert intent["total_budget"]["value"] == 30000.0
    assert intent["currency"]["value"] == "INR"
    assert intent["departure_date"]["status"] == "missing"
    assert intent["departure_date"]["value"] is None


def test_3_missing_origin_and_missing_traveler_count(api_client):
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_mock_gemini_response_payload(
                {
                    "source": _field("missing"),
                    "destination": _field("extracted", "Manali"),
                    "departure_date": _field("extracted", "2027-03-10"),
                    "return_date": _field("extracted", "2027-03-14"),
                    "trip_duration_days": _field("extracted", 5),
                    "travelers": _field("missing"),
                    "total_budget": _field("extracted", 25000),
                    "currency": _field("extracted", "INR"),
                }
            ),
        )

    app.dependency_overrides[trips_routes.get_intent_extraction_service] = lambda: _make_mock_service(handler)

    res = api_client.post(
        "/api/trips/intent",
        json={"query": "Plan Manali from 2027-03-10 to 2027-03-14 under 25000 INR."},
    )

    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "incomplete"
    assert body["missing_required_fields"] == ["source", "travelers"]
    assert body["extracted_intent"]["source"]["status"] == "missing"
    assert body["extracted_intent"]["travelers"]["status"] == "missing"


def test_4_budget_and_currency_extraction_and_mismatch_warning(api_client):
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_mock_gemini_response_payload(
                {
                    "source": _field("extracted", "London"),
                    "destination": _field("extracted", "Paris"),
                    "departure_date": _field("extracted", "2027-04-01"),
                    "return_date": _field("extracted", "2027-04-05"),
                    "trip_duration_days": _field("extracted", 5),
                    "travelers": _field("extracted", 2),
                    "total_budget": _field("extracted", 1800),
                    "currency": _field("unspecified"),
                }
            ),
        )

    app.dependency_overrides[trips_routes.get_intent_extraction_service] = lambda: _make_mock_service(handler)

    res = api_client.post(
        "/api/trips/intent",
        json={"query": "London to Paris 2027-04-01 to 2027-04-05 for 2 with budget 1800."},
    )

    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "extracted"
    assert body["extracted_intent"]["total_budget"]["value"] == 1800.0
    assert body["extracted_intent"]["currency"]["status"] == "unspecified"
    assert any("without an explicit currency" in w for w in body["warnings"])


def test_5_transport_and_accommodation_preferences(api_client):
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_mock_gemini_response_payload(
                {
                    "source": _field("extracted", "Bengaluru"),
                    "destination": _field("extracted", "Mysuru"),
                    "departure_date": _field("extracted", "2027-02-12"),
                    "return_date": _field("extracted", "2027-02-14"),
                    "trip_duration_days": _field("extracted", 3),
                    "travelers": _field("extracted", 4),
                    "total_budget": _field("extracted", 20000),
                    "currency": _field("extracted", "INR"),
                    "transport_preference": _field("extracted", "train"),
                    "include_hotel_recommendations": _field("extracted", False),
                    "travel_preferences": _field("extracted", ["Heritage & Culture", "Sightseeing"]),
                    "interests_and_activities": _field("extracted", ["Mysore Palace", "Chamundi Hills"]),
                    "accommodation_preferences": _field("extracted", ["staying with relatives, no hotel needed"]),
                    "constraints": _field("extracted", ["morning departure only", "vegetarian meals"]),
                }
            ),
        )

    app.dependency_overrides[trips_routes.get_intent_extraction_service] = lambda: _make_mock_service(handler)

    res = api_client.post(
        "/api/trips/intent",
        json={
            "query": (
                "Take a morning train from Bengaluru to Mysuru 2027-02-12 to 2027-02-14 for 4 people, "
                "budget 20000 INR, heritage sightseeing at Mysore Palace, vegetarian meals, no hotel needed."
            )
        },
    )

    assert res.status_code == 200
    intent = res.json()["extracted_intent"]
    assert intent["transport_preference"]["value"] == "train"
    assert intent["include_hotel_recommendations"]["value"] is False
    assert intent["accommodation_preferences"]["value"] == ["staying with relatives, no hotel needed"]
    assert intent["constraints"]["value"] == ["morning departure only", "vegetarian meals"]
    assert intent["interests_and_activities"]["value"] == ["Mysore Palace", "Chamundi Hills"]


def test_6_ambiguous_date_and_group_expressions_remain_unresolved(api_client):
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_mock_gemini_response_payload(
                {
                    "source": _field("missing"),
                    "destination": _field("extracted", "Jaipur"),
                    "departure_date": _field(
                        "unresolved",
                        None,
                        raw_text="next month",
                        notes="Requires date resolution using an explicit reference date.",
                    ),
                    "return_date": _field("missing"),
                    "trip_duration_days": _field("missing"),
                    "travelers": _field(
                        "unresolved",
                        None,
                        raw_text="my family",
                        notes="Exact traveler count is not specified.",
                    ),
                    "total_budget": _field("unspecified"),
                    "currency": _field("unspecified"),
                    "travel_preferences": _field("extracted", ["Family Friendly"]),
                }
            ),
        )

    app.dependency_overrides[trips_routes.get_intent_extraction_service] = lambda: _make_mock_service(handler)

    res = api_client.post(
        "/api/trips/intent",
        json={"query": "I want to visit Jaipur next month with my family."},
    )

    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "incomplete"
    assert set(body["unresolved_fields"]) == {"departure_date", "travelers"}
    assert "total_budget" in body["unspecified_fields"]
    assert "source" in body["missing_required_fields"]
    assert "departure_date" in body["missing_required_fields"]
    assert "travelers" in body["missing_required_fields"]

    intent = body["extracted_intent"]
    assert intent["destination"]["value"] == "Jaipur"
    assert intent["departure_date"]["status"] == FieldExtractionStatus.UNRESOLVED.value
    assert intent["departure_date"]["value"] is None
    assert intent["departure_date"]["raw_text"] == "next month"
    assert intent["travelers"]["status"] == FieldExtractionStatus.UNRESOLVED.value
    assert intent["travelers"]["value"] is None
    assert intent["travelers"]["raw_text"] == "my family"
    assert intent["source"]["status"] == FieldExtractionStatus.MISSING.value
    assert intent["total_budget"]["status"] == FieldExtractionStatus.UNSPECIFIED.value
    assert any("next month" in w for w in body["warnings"])

    # Guard invariant check: fabricated date inside unresolved or extracted fails Pydantic validation
    with pytest.raises(Exception):
        TravelIntent.model_validate(
            {
                "departure_date": {"status": "extracted", "value": "next month"},
            }
        )


@pytest.mark.parametrize(
    "raw_content,expected_category",
    [
        ("Here is the JSON you asked for: {invalid json", "invalid_json"),
        ("[]", "invalid_json"),
        ("", "upstream_error"),
        (
            {
                "destination": _field("extracted", "Goa"),
                "departure_date": _field("unresolved", "2027-01-10", raw_text="next month"),
            },
            "validation_error",
        ),
        (
            {
                "destination": _field("extracted", "Goa"),
                "total_budget": _field("extracted", -500),
            },
            "validation_error",
        ),
    ],
)
def test_7_malformed_model_json_and_pydantic_validation_failure(api_client, raw_content, expected_category):
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_mock_gemini_response_payload(raw_content))

    app.dependency_overrides[trips_routes.get_intent_extraction_service] = lambda: _make_mock_service(handler)

    res = api_client.post(
        "/api/trips/intent",
        json={"query": "Plan a trip from Delhi to Goa next month."},
    )

    assert res.status_code == 502
    body = res.json()
    assert body["status"] == "failed"
    assert body["extracted_intent"] is None
    assert body["provider"] == "gemini"
    assert body["error"]["category"] == expected_category
    assert "errors" in body


def test_8_model_endpoint_unavailable_and_secret_redaction(api_client, monkeypatch):
    # Case A: No cloud LLM API keys configured -> clean 503 configuration failure
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("GROQ_API_KEY", "")
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    res_unconfigured = api_client.post(
        "/api/trips/intent",
        json={"query": "Plan a weekend trip from Pune to Lonavala."},
    )
    assert res_unconfigured.status_code == 503
    unconfigured_body = res_unconfigured.json()
    assert unconfigured_body["status"] == "failed"
    assert unconfigured_body["error"]["category"] == "configuration"

    # Case B: Transport connection error -> 503 unavailable without leaking base URL or API key
    secret_url = "https://private-llm-host.internal/v1beta"
    secret_key = "gem-super-secret-token-987654"
    monkeypatch.setenv("GEMINI_API_KEY", secret_key)

    def connect_error_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"Failed connecting to {secret_url} with {secret_key}", request=request)

    app.dependency_overrides[trips_routes.get_intent_extraction_service] = lambda: _make_mock_service(
        connect_error_handler,
        base_url=secret_url,
        api_key=secret_key,
    )

    res_unreachable = api_client.post(
        "/api/trips/intent",
        json={"query": "Plan a weekend trip from Pune to Lonavala."},
    )
    assert res_unreachable.status_code == 503
    unreachable_body = res_unreachable.json()
    assert unreachable_body["status"] == "failed"
    assert unreachable_body["error"]["category"] == "unavailable"
    assert secret_url not in res_unreachable.text
    assert secret_key not in res_unreachable.text


def test_9_timeout_handling(api_client):
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("Timed out reading from inference server", request=request)

    app.dependency_overrides[trips_routes.get_intent_extraction_service] = lambda: _make_mock_service(
        timeout_handler,
        timeout_seconds=12.0,
    )

    res = api_client.post(
        "/api/trips/intent",
        json={"query": "Plan a 4-day trip from Kochi to Munnar for 2 travelers."},
    )

    assert res.status_code == 504
    body = res.json()
    assert body["status"] == "failed"
    assert body["extracted_intent"] is None
    assert body["error"]["category"] == "timeout"
    assert body["error"]["retryable"] is True
    assert "12s" in body["error"]["message"]


@pytest.mark.parametrize(
    "bad_query",
    [
        "",
        "     ",
        "ab",
        "x" * (MAX_INTENT_QUERY_LENGTH + 1),
    ],
)
def test_10_input_validation_and_maximum_length(api_client, bad_query):
    called = False

    def should_not_be_called(_request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={})

    app.dependency_overrides[trips_routes.get_intent_extraction_service] = lambda: _make_mock_service(
        should_not_be_called
    )

    res = api_client.post("/api/trips/intent", json={"query": bad_query})
    assert res.status_code == 422
    body = res.json()
    assert "query" in body["errors"]
    assert called is False


def test_11_intent_endpoint_never_executes_planning_graph_or_agents(api_client, monkeypatch):
    async def forbidden_graph(*_args, **_kwargs):
        raise AssertionError("Intent extraction must NOT invoke the travel-planning graph!")

    monkeypatch.setattr(trips_routes, "run_parallel_trip_graph", forbidden_graph)
    import app.graph.workflow as workflow_mod

    monkeypatch.setattr(workflow_mod, "run_parallel_trip_graph", forbidden_graph)
    monkeypatch.setattr(workflow_mod, "run_sequential_trip_graph", forbidden_graph)
    monkeypatch.setattr(workflow_mod, "run_initial_trip_graph", forbidden_graph)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_mock_gemini_response_payload(
                {
                    "source": _field("extracted", "Delhi"),
                    "destination": _field("extracted", "Shimla"),
                    "departure_date": _field("missing"),
                    "return_date": _field("missing"),
                    "trip_duration_days": _field("extracted", 4),
                    "travelers": _field("extracted", 2),
                    "total_budget": _field("unspecified"),
                }
            ),
        )

    app.dependency_overrides[trips_routes.get_intent_extraction_service] = lambda: _make_mock_service(handler)

    res = api_client.post(
        "/api/trips/intent",
        json={"query": "Plan a 4-day trip from Delhi to Shimla for 2 people."},
    )
    assert res.status_code == 200
    assert res.json()["status"] == "incomplete"


def test_12_cloud_provider_priority_and_sequential_fallback_via_api(api_client, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fake_gemini_key_12345")
    monkeypatch.setenv("GROQ_API_KEY", "fake_groq_key_12345")
    monkeypatch.setenv("OPENROUTER_API_KEY", "fake_openrouter_key_12345")

    calls: List[str] = []

    def fail_gemini(_req: httpx.Request) -> httpx.Response:
        calls.append("gemini")
        return httpx.Response(429, json={"error": "rate_limit"})

    def ok_groq(_req: httpx.Request) -> httpx.Response:
        calls.append("groq")
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(
                                {
                                    "source": _field("extracted", "Delhi"),
                                    "destination": _field("extracted", "Agra"),
                                    "departure_date": _field("missing"),
                                }
                            ),
                        }
                    }
                ]
            },
        )

    gw = LLMGateway(
        transports={
            "gemini": httpx.MockTransport(fail_gemini),
            "groq": httpx.MockTransport(ok_groq),
        },
        env_override={
            "GEMINI_API_KEY": "fake_gemini_key_12345",
            "GROQ_API_KEY": "fake_groq_key_12345",
            "OPENROUTER_API_KEY": "fake_openrouter_key_12345",
        },
    )
    app.dependency_overrides[trips_routes.get_intent_extraction_service] = lambda: IntentExtractionService(
        gateway=gw
    )

    res = api_client.post(
        "/api/trips/intent",
        json={"query": "Plan a trip from Delhi to Agra."},
    )
    assert res.status_code == 200
    body = res.json()
    assert calls == ["gemini", "groq"]
    assert body["provider"] == "groq"
    assert body["fallback_used"] is True
    assert "fake_gemini_key_12345" not in res.text
    assert "fake_groq_key_12345" not in res.text
    assert "fake_openrouter_key_12345" not in res.text

    registry = create_default_registry(
        env_override={
            "GEMINI_API_KEY": "fake_gemini",
            "GROQ_API_KEY": "fake_groq",
            "OPENROUTER_API_KEY": "fake_openrouter",
        }
    )
    llm_ids = [p.provider_id for p in registry.get_by_category(ProviderCategory.LLM)]
    assert llm_ids == ["gemini", "groq", "openrouter"]

