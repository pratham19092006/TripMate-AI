from datetime import date, timedelta
from typing import Any, Dict

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.routes import trips as trips_routes
from app.core.config import DEFAULT_GEMINI_BASE_URL, DEFAULT_GEMINI_MODEL_ID
from app.main import app
from app.schemas.intent import (
    TravelIntent,
    TravelIntentPreviewRequest,
)
from app.schemas.trip import CurrencyCode, TransportPreference, TravelPreference
from app.services.llm import (
    GeminiLLMAdapter,
    IntentExtractionService,
    LLMGateway,
    LLMProviderConfig,
    map_intent_to_travel_request,
)


def _extracted(value: Any, *, confidence: float = 0.95) -> Dict[str, Any]:
    return {
        "status": "extracted",
        "value": value,
        "confidence": confidence,
    }


def _field(status: str, value: Any = None, *, raw_text: str | None = None, notes: str | None = None) -> Dict[str, Any]:
    return {
        "status": status,
        "value": value,
        "raw_text": raw_text,
        "notes": notes,
    }


def _complete_intent_dict(**overrides: Any) -> Dict[str, Any]:
    dep = (date.today() + timedelta(days=30)).isoformat()
    ret = (date.today() + timedelta(days=34)).isoformat()
    base: Dict[str, Any] = {
        "source": _extracted("Delhi"),
        "destination": _extracted("Goa"),
        "departure_date": _extracted(dep),
        "return_date": _extracted(ret),
        "trip_duration_days": _extracted(5),
        "travelers": _extracted(2),
        "total_budget": _extracted(30000),
        "currency": _extracted("INR"),
        "transport_preference": _extracted("flight"),
        "include_hotel_recommendations": _extracted(True),
        "travel_preferences": _extracted(["Beaches", "Local Food"]),
        "interests_and_activities": _extracted(["Palolem Beach", "water sports"]),
        "accommodation_preferences": _extracted(["boutique beach resort"]),
        "constraints": _extracted(["direct flights only"]),
    }
    base.update(overrides)
    return base


@pytest.fixture
def api_client():
    app.dependency_overrides.clear()
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


def test_1_complete_intent_mapping_and_duration_derivation():
    dep_date = date.today() + timedelta(days=20)
    expected_ret = dep_date + timedelta(days=4)

    # Explicit return_date omitted, derived deterministically from departure_date + trip_duration_days=5
    raw_intent = _complete_intent_dict(
        departure_date=_extracted(dep_date.isoformat()),
        return_date=_field("missing"),
        trip_duration_days=_extracted(5),
    )
    preview = map_intent_to_travel_request(
        TravelIntentPreviewRequest(intent=TravelIntent.model_validate(raw_intent))
    )

    assert preview.ready is True
    assert preview.status == "ready"
    assert preview.missing_required_fields == []
    assert preview.validation_errors == {}
    assert preview.date_resolution.departure_status == "explicit"
    assert preview.date_resolution.return_status == "derived_from_duration"
    assert preview.date_resolution.return_date == expected_ret
    assert preview.travel_request is not None
    assert preview.travel_request.source == "Delhi"
    assert preview.travel_request.destination == "Goa"
    assert preview.travel_request.departure_date == dep_date
    assert preview.travel_request.return_date == expected_ret
    assert preview.travel_request.travelers == 2
    assert preview.travel_request.total_budget == 30000.0
    assert preview.travel_request.currency == CurrencyCode.INR
    assert preview.travel_request.travel_preferences == [
        TravelPreference.BEACHES,
        TravelPreference.LOCAL_FOOD,
    ]
    assert preview.travel_request.must_visit_places == ["Palolem Beach", "water sports"]
    assert preview.preserved_context.trip_duration_days == 5
    assert preview.preserved_context.accommodation_preferences == ["boutique beach resort"]
    assert preview.preserved_context.constraints == ["direct flights only"]


def test_2_missing_departure_date():
    raw_intent = _complete_intent_dict(
        departure_date=_field("missing"),
        return_date=_field("missing"),
        trip_duration_days=_extracted(5),
    )
    preview = map_intent_to_travel_request(
        TravelIntentPreviewRequest(intent=TravelIntent.model_validate(raw_intent))
    )

    assert preview.ready is False
    assert preview.status == "incomplete"
    assert preview.travel_request is None
    assert preview.missing_required_fields == ["departure_date"]
    assert preview.date_resolution.departure_status == "missing"
    assert "departure_date" not in preview.mapped_fields


def test_3_missing_source_or_destination():
    no_source = map_intent_to_travel_request(
        TravelIntentPreviewRequest(
            intent=TravelIntent.model_validate(_complete_intent_dict(source=_field("missing")))
        )
    )
    assert no_source.ready is False
    assert "source" in no_source.missing_required_fields
    assert no_source.travel_request is None

    no_dest = map_intent_to_travel_request(
        TravelIntentPreviewRequest(
            intent=TravelIntent.model_validate(_complete_intent_dict(destination=_field("missing")))
        )
    )
    assert no_dest.ready is False
    assert "destination" in no_dest.missing_required_fields
    assert no_dest.travel_request is None


def test_4_missing_traveler_count():
    preview = map_intent_to_travel_request(
        TravelIntentPreviewRequest(
            intent=TravelIntent.model_validate(_complete_intent_dict(travelers=_field("missing")))
        )
    )
    assert preview.ready is False
    assert preview.status == "incomplete"
    assert "travelers" in preview.missing_required_fields
    assert preview.travel_request is None


def test_5_optional_unspecified_budget_not_invented():
    preview = map_intent_to_travel_request(
        TravelIntentPreviewRequest(
            intent=TravelIntent.model_validate(
                _complete_intent_dict(
                    total_budget=_field("unspecified"),
                    currency=_field("unspecified"),
                )
            )
        )
    )

    # Budget is optional: request is ready with total_budget=None, never fabricated as 0 or a fake amount.
    assert preview.ready is True
    assert preview.status == "ready"
    assert preview.travel_request is not None
    assert preview.travel_request.total_budget is None
    assert "total_budget" not in preview.missing_required_fields
    assert "total_budget" in preview.unspecified_fields
    assert "total_budget" not in preview.mapped_fields

    # Ambiguous (unresolved) budget phrases still pause for clarification cleanly
    ambiguous_preview = map_intent_to_travel_request(
        TravelIntentPreviewRequest(
            intent=TravelIntent.model_validate(
                _complete_intent_dict(
                    total_budget=_field("unresolved", None, raw_text="reasonable budget"),
                )
            )
        )
    )
    assert ambiguous_preview.ready is False
    assert "total_budget" in ambiguous_preview.unresolved_fields


def test_6_extracted_budget_and_currency_mapping():
    preview_usd = map_intent_to_travel_request(
        TravelIntentPreviewRequest(
            intent=TravelIntent.model_validate(
                _complete_intent_dict(
                    total_budget=_extracted(2400.5),
                    currency=_extracted("USD"),
                )
            )
        )
    )
    assert preview_usd.ready is True
    assert preview_usd.travel_request is not None
    assert preview_usd.travel_request.total_budget == 2400.5
    assert preview_usd.travel_request.currency == CurrencyCode.USD

    # Budget without currency preserves mapped_fields without fabricated currency & emits warning
    preview_no_cur = map_intent_to_travel_request(
        TravelIntentPreviewRequest(
            intent=TravelIntent.model_validate(
                _complete_intent_dict(
                    total_budget=_extracted(1500),
                    currency=_field("unspecified"),
                )
            )
        )
    )
    assert preview_no_cur.ready is True
    assert "currency" not in preview_no_cur.mapped_fields
    assert any("defaults currency to INR" in w for w in preview_no_cur.warnings)


def test_7_transport_and_hotel_preferences():
    preview_explicit = map_intent_to_travel_request(
        TravelIntentPreviewRequest(
            intent=TravelIntent.model_validate(
                _complete_intent_dict(
                    transport_preference=_extracted("train"),
                    include_hotel_recommendations=_extracted(False),
                )
            )
        )
    )
    assert preview_explicit.ready is True
    assert preview_explicit.travel_request is not None
    assert preview_explicit.travel_request.transport_preference == TransportPreference.TRAIN
    assert preview_explicit.travel_request.include_hotel_recommendations is False

    # Unspecified optional transport/hotel fields are NOT injected into mapped_fields,
    # while TravelPlanRequest applies its own schema defaults once ready.
    preview_unspecified = map_intent_to_travel_request(
        TravelIntentPreviewRequest(
            intent=TravelIntent.model_validate(
                _complete_intent_dict(
                    transport_preference=_field("unspecified"),
                    include_hotel_recommendations=_field("unspecified"),
                )
            )
        )
    )
    assert preview_unspecified.ready is True
    assert "transport_preference" not in preview_unspecified.mapped_fields
    assert "include_hotel_recommendations" not in preview_unspecified.mapped_fields
    assert preview_unspecified.travel_request is not None
    assert preview_unspecified.travel_request.transport_preference == TransportPreference.ANY
    assert preview_unspecified.travel_request.include_hotel_recommendations is True


def test_8_ambiguous_vs_unambiguous_reference_date_resolution():
    ref = date.today() + timedelta(days=5)

    # Ambiguous "next month" must stay unresolved even when reference_date is provided
    ambiguous = map_intent_to_travel_request(
        TravelIntentPreviewRequest(
            intent=TravelIntent.model_validate(
                _complete_intent_dict(
                    departure_date=_field("unresolved", None, raw_text="next month"),
                    return_date=_field("missing"),
                    trip_duration_days=_extracted(4),
                )
            ),
            reference_date=ref,
        )
    )
    assert ambiguous.ready is False
    assert ambiguous.status == "incomplete"
    assert ambiguous.date_resolution.departure_status == "unresolved"
    assert ambiguous.date_resolution.departure_date is None
    assert ambiguous.date_resolution.clarification_required is True
    assert "departure_date" in ambiguous.unresolved_fields
    assert "departure_date" in ambiguous.missing_required_fields

    # Unambiguous "in 5 days" WITHOUT reference_date stays unresolved
    no_ref = map_intent_to_travel_request(
        TravelIntentPreviewRequest(
            intent=TravelIntent.model_validate(
                _complete_intent_dict(
                    departure_date=_field("unresolved", None, raw_text="in 5 days"),
                    return_date=_field("missing"),
                    trip_duration_days=_extracted(3),
                )
            ),
            reference_date=None,
        )
    )
    assert no_ref.ready is False
    assert no_ref.date_resolution.departure_status == "unresolved"

    # Unambiguous "in 5 days" WITH explicit reference_date resolves deterministically + derives return_date
    with_ref = map_intent_to_travel_request(
        TravelIntentPreviewRequest(
            intent=TravelIntent.model_validate(
                _complete_intent_dict(
                    departure_date=_field("unresolved", None, raw_text="in 5 days"),
                    return_date=_field("missing"),
                    trip_duration_days=_extracted(3),
                )
            ),
            reference_date=ref,
        )
    )
    expected_dep = ref + timedelta(days=5)
    expected_ret = expected_dep + timedelta(days=2)
    assert with_ref.ready is True
    assert with_ref.status == "ready"
    assert with_ref.date_resolution.departure_status == "resolved_from_reference"
    assert with_ref.date_resolution.departure_date == expected_dep
    assert with_ref.date_resolution.return_status == "derived_from_duration"
    assert with_ref.date_resolution.return_date == expected_ret
    assert with_ref.travel_request is not None
    assert with_ref.travel_request.departure_date == expected_dep
    assert with_ref.travel_request.return_date == expected_ret


def test_9_return_date_and_trip_duration_conflicts(api_client):
    dep = date.today() + timedelta(days=15)
    ret = dep + timedelta(days=2)  # 3-day inclusive span

    # Conflicts with stated trip_duration_days=5 -> must fail validation without silent correction
    payload = {
        "intent": _complete_intent_dict(
            departure_date=_extracted(dep.isoformat()),
            return_date=_extracted(ret.isoformat()),
            trip_duration_days=_extracted(5),
        )
    }

    res = api_client.post("/api/trips/intent/preview", json=payload)
    assert res.status_code == 422
    body = res.json()
    assert body["ready"] is False
    assert body["status"] == "validation_error"
    assert body["travel_request"] is None
    assert "trip_duration_days" in body["validation_errors"]
    assert body["date_resolution"]["return_status"] == "conflict"


@pytest.mark.parametrize(
    "field_override,expected_tokens",
    [
        ({"currency": _extracted("JPY")}, ("currency", "inr")),
        ({"travelers": _extracted(0)}, ("traveler",)),
        ({"travelers": _extracted(25)}, ("traveler",)),
        ({"transport_preference": _extracted("helicopter")}, ("transport_preference", "flight")),
        ({"total_budget": _extracted(-10)}, ("total budget", "budget")),
    ],
)
def test_10_invalid_intent_values_rejected_cleanly(api_client, field_override, expected_tokens):
    res = api_client.post(
        "/api/trips/intent/preview",
        json={"intent": _complete_intent_dict(**field_override)},
    )
    assert res.status_code == 422
    body = res.json()
    assert "errors" in body
    combined = (str(body["errors"]) + " " + str(body.get("detail", ""))).lower()
    assert any(token in combined for token in expected_tokens)

    # Also test past departure date caught cleanly by TravelPlanRequest validator
    past_dep = (date.today() - timedelta(days=2)).isoformat()
    past_ret = (date.today() + timedelta(days=2)).isoformat()
    res_past = api_client.post(
        "/api/trips/intent/preview",
        json={
            "intent": _complete_intent_dict(
                departure_date=_extracted(past_dep),
                return_date=_extracted(past_ret),
                trip_duration_days=_extracted(5),
            )
        },
    )
    assert res_past.status_code == 422
    past_body = res_past.json()
    assert past_body["ready"] is False
    assert past_body["status"] == "validation_error"
    assert "departure_date" in past_body["validation_errors"]


def test_11_successful_preview_generation_via_api(api_client):
    intent_dict = _complete_intent_dict()

    # Canonical wrapped payload
    res_wrapped = api_client.post(
        "/api/trips/intent/preview",
        json={"intent": intent_dict},
    )
    assert res_wrapped.status_code == 200
    body = res_wrapped.json()
    assert body["ready"] is True
    assert body["status"] == "ready"
    assert body["travel_request"]["source"] == "Delhi"
    assert body["travel_request"]["destination"] == "Goa"
    assert body["missing_required_fields"] == []

    # Also accepts direct TravelIntent JSON payload cleanly
    res_direct = api_client.post("/api/trips/intent/preview", json=intent_dict)
    assert res_direct.status_code == 200
    assert res_direct.json()["ready"] is True


def test_12_incomplete_preview_generation_via_api(api_client):
    incomplete_intent = _complete_intent_dict(
        source=_field("missing"),
        departure_date=_field("unresolved", None, raw_text="next month"),
        return_date=_field("missing"),
        trip_duration_days=_field("missing"),
        travel_preferences=_field("unspecified"),
    )

    res = api_client.post(
        "/api/trips/intent/preview",
        json={"intent": incomplete_intent},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["ready"] is False
    assert body["status"] == "incomplete"
    assert body["travel_request"] is None
    assert set(body["missing_required_fields"]) == {
        "source",
        "departure_date",
        "return_date",
    }
    assert "travel_preferences" in body["unspecified_fields"]
    assert body["unresolved_fields"] == ["departure_date"]
    assert len(body["clarification_requirements"]) >= 2


def test_13_preview_never_executes_langgraph_or_providers_or_llm(api_client, monkeypatch):
    async def forbidden_call(*_args, **_kwargs):
        raise AssertionError("Preview endpoint must NOT invoke LangGraph or cloud LLMs!")

    monkeypatch.setattr(trips_routes, "run_parallel_trip_graph", forbidden_call)
    import app.graph.workflow as workflow_mod

    monkeypatch.setattr(workflow_mod, "run_parallel_trip_graph", forbidden_call)
    monkeypatch.setattr(workflow_mod, "run_sequential_trip_graph", forbidden_call)
    monkeypatch.setattr(workflow_mod, "run_initial_trip_graph", forbidden_call)
    monkeypatch.setattr(LLMGateway, "complete_structured_json", forbidden_call)

    res = api_client.post(
        "/api/trips/intent/preview",
        json={"intent": _complete_intent_dict()},
    )
    assert res.status_code == 200
    assert res.json()["ready"] is True


def test_14_regression_intent_extraction_and_planning_options_preserved(api_client):
    # Confirm metadata route still operational
    opt_res = api_client.get("/api/trips/metadata/options")
    assert opt_res.status_code == 200
    assert "INR" in opt_res.json()["currencies"]

    # Confirm POST /api/trips/intent remains extraction-only and feeds cleanly into /intent/preview
    sample_intent = _complete_intent_dict()

    def gemini_handler(_request: httpx.Request) -> httpx.Response:
        import json

        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [{"text": json.dumps(sample_intent)}],
                        }
                    }
                ]
            },
        )

    adapter = GeminiLLMAdapter(
        LLMProviderConfig(
            provider_id="gemini",
            api_key="gem_test_reg",
            base_url=DEFAULT_GEMINI_BASE_URL,
            model_id=DEFAULT_GEMINI_MODEL_ID,
        ),
        transport=httpx.MockTransport(gemini_handler),
    )
    mock_service = IntentExtractionService(gateway=LLMGateway(adapters=[adapter]))
    app.dependency_overrides[trips_routes.get_intent_extraction_service] = lambda: mock_service

    extract_res = api_client.post(
        "/api/trips/intent",
        json={"query": "Plan a 5-day beach trip from Delhi to Goa for 2 under ₹30,000."},
    )
    assert extract_res.status_code == 200
    extract_body = extract_res.json()
    assert "travel_request" not in extract_body

    # Extracted TravelIntentResponse can be posted directly to /api/trips/intent/preview
    preview_res = api_client.post("/api/trips/intent/preview", json=extract_body)
    assert preview_res.status_code == 200
    assert preview_res.json()["ready"] is True
    assert preview_res.json()["travel_request"]["destination"] == "Goa"

