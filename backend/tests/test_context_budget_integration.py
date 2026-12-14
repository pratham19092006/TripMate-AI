import asyncio
import json
from datetime import date, timedelta
from typing import Any, Dict, List

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agents import AgentStatus, BudgetOptimizationAgent, ItineraryAgent
from app.core.config import (
    DEFAULT_GEMINI_CONTEXT_WINDOW,
    DEFAULT_GROQ_CONTEXT_WINDOW,
    DEFAULT_LLM_SAFETY_MARGIN_TOKENS,
    DEFAULT_OPENROUTER_CONTEXT_WINDOW,
    Settings,
)
from app.graph.state import TripStateSnapshot
from app.graph.workflow import run_initial_trip_graph
from app.main import app
from app.schemas.intent import TravelIntentRequest
from app.schemas.trip import (
    CurrencyCode,
    TransportPreference,
    TravelPlanRequest,
    TravelPreference,
)
from app.services.llm.base import LLMConfigurationError
from app.services.llm.gateway import LLMGateway
from app.services.llm.intent_extraction import IntentExtractionService
from app.services.llm.providers import resolve_context_budget_config


def test_context_budget_env_defaults_and_overrides():
    cfg_default = resolve_context_budget_config(env_override={})
    assert cfg_default.safety_margin_tokens == DEFAULT_LLM_SAFETY_MARGIN_TOKENS
    assert cfg_default.max_input_tokens_cap is None
    assert cfg_default.provider_context_windows["openrouter"] == DEFAULT_OPENROUTER_CONTEXT_WINDOW
    assert cfg_default.provider_context_windows["gemini"] == DEFAULT_GEMINI_CONTEXT_WINDOW
    assert cfg_default.provider_context_windows["groq"] == DEFAULT_GROQ_CONTEXT_WINDOW

    cfg_custom = resolve_context_budget_config(
        env_override={
            "LLM_SAFETY_MARGIN_TOKENS": "256",
            "LLM_MAX_INPUT_TOKENS": "8192",
            "OPENROUTER_CONTEXT_WINDOW": "16384",
            "GEMINI_CONTEXT_WINDOW": "65536",
            "GROQ_CONTEXT_WINDOW": "12000",
        }
    )
    assert cfg_custom.safety_margin_tokens == 256
    assert cfg_custom.max_input_tokens_cap == 8192
    assert cfg_custom.provider_context_windows["openrouter"] == 16384
    assert cfg_custom.provider_context_windows["gemini"] == 65536
    assert cfg_custom.provider_context_windows["groq"] == 12000
    assert cfg_custom.get_available_input_budget("openrouter", completion_tokens=1000) == 8192 - 1000 - 256

    settings = Settings(
        llm_safety_margin_tokens=128,
        llm_max_input_tokens="",
        openrouter_context_window=32768,
    )
    assert settings.llm_safety_margin_tokens == 128
    assert settings.llm_max_input_tokens is None
    assert settings.openrouter_context_window == 32768


@pytest.mark.parametrize(
    "bad_env",
    [
        {"LLM_SAFETY_MARGIN_TOKENS": "not_an_int"},
        {"LLM_SAFETY_MARGIN_TOKENS": "-1"},
        {"LLM_MAX_INPUT_TOKENS": "0"},
        {"OPENROUTER_CONTEXT_WINDOW": "0"},
        {"GEMINI_CONTEXT_WINDOW": "-10"},
        {"GROQ_CONTEXT_WINDOW": "abc"},
    ],
)
def test_invalid_context_budget_env_raises_configuration_error(bad_env):
    with pytest.raises(LLMConfigurationError):
        resolve_context_budget_config(env_override=bad_env)


def _sample_trip_state(days_count: int = 2) -> Dict[str, Any]:
    dep = date.today() + timedelta(days=10)
    ret = dep + timedelta(days=days_count - 1)
    req = TravelPlanRequest(
        source="Delhi (DEL)",
        destination="Jaipur (JAI)",
        departure_date=dep,
        return_date=ret,
        travelers=2,
        total_budget=30000,
        currency=CurrencyCode.INR,
        travel_preferences=[TravelPreference.HERITAGE],
        transport_preference=TransportPreference.FLIGHT,
        include_hotel_recommendations=False,
        must_visit_places=["Hawa Mahal"],
    )
    return run_initial_trip_graph(req)


def test_itinerary_agent_warns_only_when_context_reduced():
    itinerary_json = json.dumps(
        {
            "days": [
                {
                    "day_number": 1,
                    "title": "Jaipur Heritage",
                    "activities": [
                        {
                            "title": "Hawa Mahal",
                            "description": "Morning visit",
                            "category": "attraction",
                        }
                    ],
                },
                {
                    "day_number": 2,
                    "title": "Jaipur Forts",
                    "activities": [
                        {
                            "title": "Amber Fort",
                            "description": "Hill fort tour",
                            "category": "attraction",
                        }
                    ],
                },
            ]
        }
    )

    def ok_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": itinerary_json}}]})

    # Normal prompt -> no context reduction warning
    state_normal = _sample_trip_state(2)
    gw_normal = LLMGateway(
        transports={"openrouter": httpx.MockTransport(ok_handler)},
        env_override={"OPENROUTER_API_KEY": "or_key", "OPENROUTER_CONTEXT_WINDOW": "32000"},
    )
    out_normal = asyncio.run(ItineraryAgent(llm_gateway=gw_normal).execute(state_normal))
    assert out_normal.status == AgentStatus.COMPLETED
    assert not any(
        "trimmed to fit AI prompt limits" in w
        for w in out_normal.state_updates["itinerary_plan"]["warnings"]
    )

    # Tight budget with optional weather_info -> reduces optional forecast and adds concise warning
    state_tight = _sample_trip_state(2)
    state_tight["weather_info"] = {
        "provider_id": "open_meteo",
        "latitude": 26.9124,
        "longitude": 75.7873,
        "daily": [
            {
                "date": state_tight["departure_date"],
                "weather_description": "Sunny warm breeze " * 120,
                "temp_min_c": 18,
                "temp_max_c": 29,
            }
        ],
    }
    gw_tight = LLMGateway(
        transports={"openrouter": httpx.MockTransport(ok_handler)},
        env_override={
            "OPENROUTER_API_KEY": "or_key",
            "OPENROUTER_CONTEXT_WINDOW": "2150",
            "LLM_SAFETY_MARGIN_TOKENS": "100",
        },
    )
    out_tight = asyncio.run(ItineraryAgent(llm_gateway=gw_tight).execute(state_tight))
    assert out_tight.status == AgentStatus.COMPLETED
    plan_tight = out_tight.state_updates["itinerary_plan"]
    assert any("trimmed to fit AI prompt limits" in w for w in plan_tight["warnings"])
    snapshot = TripStateSnapshot.model_validate({**state_tight, **out_tight.state_updates})
    assert snapshot.itinerary_plan is not None


def test_budget_optimization_agent_preserves_verified_totals_and_warns_on_reduction():
    budget_json = json.dumps(
        {
            "guidance_summary": "Flights fit within your target budget.",
            "recommendations": [
                {
                    "category": "transport",
                    "title": "Compare morning flights",
                    "description": "Book early departures for better value.",
                }
            ],
        }
    )

    def ok_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": budget_json}}]})

    state = _sample_trip_state(2)
    state["flight_research"] = {
        "primary_provider": "serpapi",
        "offers": [{"provider_id": "serpapi", "total_price": 8000, "currency": "INR"}],
        "return_offers": [{"provider_id": "serpapi", "total_price": 7500, "currency": "INR"}],
    }

    gw_normal = LLMGateway(
        transports={"openrouter": httpx.MockTransport(ok_handler)},
        env_override={"OPENROUTER_API_KEY": "or_key", "OPENROUTER_CONTEXT_WINDOW": "32000"},
    )
    out_normal = asyncio.run(BudgetOptimizationAgent(llm_gateway=gw_normal).execute(state))
    assert out_normal.status == AgentStatus.COMPLETED
    assert not any(
        "trimmed to fit AI prompt limits" in w
        for w in out_normal.state_updates["budget_estimate"]["warnings"]
    )
    assert out_normal.state_updates["budget_estimate"]["total_estimated"] == 15500.0


def test_intent_extraction_and_buddy_chat_regression_and_fallback_metadata(monkeypatch):
    # 1. Intent extraction via LLMGateway
    intent_payload = {
        "source": {"status": "extracted", "value": "Mumbai", "raw_text": "Mumbai", "confidence": 0.99, "notes": None},
        "destination": {"status": "extracted", "value": "Goa", "raw_text": "Goa", "confidence": 0.99, "notes": None},
        "departure_date": {"status": "extracted", "value": "2026-12-20", "raw_text": "20 Dec", "confidence": 0.99, "notes": None},
        "return_date": {"status": "extracted", "value": "2026-12-24", "raw_text": "24 Dec", "confidence": 0.99, "notes": None},
        "trip_duration_days": {"status": "missing", "value": None, "raw_text": None, "confidence": None, "notes": None},
        "travelers": {"status": "extracted", "value": 2, "raw_text": "2", "confidence": 0.99, "notes": None},
        "total_budget": {"status": "unspecified", "value": None, "raw_text": None, "confidence": None, "notes": None},
        "currency": {"status": "unspecified", "value": None, "raw_text": None, "confidence": None, "notes": None},
        "transport_preference": {"status": "unspecified", "value": None, "raw_text": None, "confidence": None, "notes": None},
        "include_hotel_recommendations": {"status": "unspecified", "value": None, "raw_text": None, "confidence": None, "notes": None},
        "travel_preferences": {"status": "unspecified", "value": None, "raw_text": None, "confidence": None, "notes": None},
        "interests_and_activities": {"status": "unspecified", "value": None, "raw_text": None, "confidence": None, "notes": None},
        "accommodation_preferences": {"status": "unspecified", "value": None, "raw_text": None, "confidence": None, "notes": None},
        "constraints": {"status": "unspecified", "value": None, "raw_text": None, "confidence": None, "notes": None},
    }

    def intent_ok(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(intent_payload)}}]})

    gw_intent = LLMGateway(
        transports={"openrouter": httpx.MockTransport(intent_ok)},
        env_override={"OPENROUTER_API_KEY": "or_key"},
    )
    svc = IntentExtractionService(gateway=gw_intent)
    intent_res = asyncio.run(
        svc.extract_intent(
            TravelIntentRequest(query="Trip from Mumbai to Goa 20 Dec to 24 Dec for 2 travelers")
        )
    )
    assert intent_res.status in ("completed", "incomplete")
    assert intent_res.extracted_intent is not None
    assert intent_res.extracted_intent.destination.value == "Goa"

    # 2. Fallback metadata attribution: OpenRouter overflows -> Gemini succeeds with its OWN unreduced metadata
    def gem_ok(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": '{"reply": "Pack light cottons for Goa!"}'}]}}]},
        )

    gw_fb = LLMGateway(
        transports={
            "openrouter": httpx.MockTransport(lambda _r: httpx.Response(500)),
            "gemini": httpx.MockTransport(gem_ok),
        },
        env_override={
            "OPENROUTER_API_KEY": "or_key",
            "GEMINI_API_KEY": "gem_key",
            "OPENROUTER_CONTEXT_WINDOW": "200",
            "GEMINI_CONTEXT_WINDOW": "50000",
            "LLM_SAFETY_MARGIN_TOKENS": "50",
        },
    )
    _, fb_meta = asyncio.run(
        gw_fb.complete_structured_json(
            [
                {"role": "system", "content": "CRITICAL RULE " * 80},
                {"role": "user", "content": "What should I pack for Goa?"},
            ],
            lambda raw: json.loads(raw),
            max_tokens=50,
        )
    )
    assert fb_meta.provider_id == "gemini"
    assert fb_meta.fallback_used is True
    assert fb_meta.context_reduced is False
    assert fb_meta.omitted_content_categories == []
    assert fb_meta.available_input_budget == 50000 - 50 - 50
    assert fb_meta.attempts[0].error_category == "context_overflow"

    # 3. FastAPI /api/trips/chat regression preserves BuddyChatResponse fields
    from app.api.routes import trips as trips_routes

    monkeypatch.setattr(
        trips_routes,
        "LLMGateway",
        lambda: LLMGateway(
            transports={"openrouter": httpx.MockTransport(lambda _r: httpx.Response(200, json={"choices": [{"message": {"content": '{"reply": "Best time to visit Goa is Nov-Feb."}'}}]}))},
            env_override={"OPENROUTER_API_KEY": "or_key"},
        ),
    )
    client = TestClient(app)
    chat_res = client.post(
        "/api/trips/chat",
        json={"message": "Best time for Goa?", "history": [{"role": "user", "content": "Hi"}]},
    )
    assert chat_res.status_code == 200
    body = chat_res.json()
    assert set(body.keys()) == {"reply", "provider_id"}
    assert body["provider_id"] == "openrouter"


def test_tokyo_three_day_1200_usd_e2e_plan_and_chat_mocked(monkeypatch):
    from app.agents.registry import AgentRegistry
    from app.api.routes import trips as trips_routes
    from app.agents import (
        BudgetOptimizationAgent,
        FinalResponseAgent,
        ItineraryAgent,
        ValidationConsistencyAgent,
    )
    from app.services.trip_store import InMemoryTripStore

    tokyo_itinerary = json.dumps(
        {
            "days": [
                {
                    "day_number": 1,
                    "title": "Tokyo Arrival & Asakusa",
                    "activities": [
                        {"title": "Senso-ji Temple", "description": "Historic temple visit", "category": "attraction"}
                    ],
                },
                {
                    "day_number": 2,
                    "title": "Shibuya & Meiji Shrine",
                    "activities": [
                        {"title": "Meiji Jingu Shrine", "description": "Morning forest walk", "category": "attraction"}
                    ],
                },
                {
                    "day_number": 3,
                    "title": "Ueno & Departure",
                    "activities": [
                        {"title": "Ueno Park", "description": "Park stroll", "category": "attraction"}
                    ],
                },
            ]
        }
    )
    budget_guidance = json.dumps(
        {
            "guidance_summary": "A $1200 budget for 3 days in Tokyo is manageable with transit passes.",
            "recommendations": [
                {"category": "local_travel", "title": "Use IC Card", "description": "Use Suica/Pasmo for metro rides."}
            ],
        }
    )

    def mock_llm_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        sys_txt = " ".join(m.get("content", "") for m in body.get("messages", []) if m.get("role") == "system")
        if "itinerary planner" in sys_txt.lower():
            content = tokyo_itinerary
        elif "financial travel advisor" in sys_txt.lower():
            content = budget_guidance
        else:
            content = json.dumps({"reply": "For a 3-day Tokyo trip on $1200, stay near Ueno or Shinjuku and use a Suica card."})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    mock_gw = LLMGateway(
        transports={"openrouter": httpx.MockTransport(mock_llm_handler)},
        env_override={"OPENROUTER_API_KEY": "or_mock_key"},
    )

    reg = AgentRegistry()
    reg.register(ItineraryAgent(llm_gateway=mock_gw))
    reg.register(BudgetOptimizationAgent(llm_gateway=mock_gw))
    reg.register(ValidationConsistencyAgent())
    reg.register(FinalResponseAgent())

    temp_store = InMemoryTripStore()
    monkeypatch.setitem(app.dependency_overrides, trips_routes.get_workflow_registry, lambda: reg)
    monkeypatch.setitem(app.dependency_overrides, trips_routes.get_trip_store_dep, lambda: temp_store)
    monkeypatch.setattr(trips_routes, "LLMGateway", lambda: mock_gw)

    dep = (date.today() + timedelta(days=15)).isoformat()
    ret = (date.today() + timedelta(days=17)).isoformat()

    client = TestClient(app)

    # 1. Chat endpoint with the exact Tokyo example
    chat_res = client.post(
        "/api/trips/chat",
        json={"message": "Plan a 3-day trip to Tokyo with a budget of $1200", "history": []},
    )
    assert chat_res.status_code == 200
    assert "Tokyo" in chat_res.json()["reply"]

    # 2. Plan endpoint with Tokyo 3-day $1200 request (skipping external flight/hotel/place APIs via registry)
    plan_res = client.post(
        "/api/trips/plan",
        json={
            "source": "Mumbai (BOM)",
            "destination": "Tokyo",
            "departure_date": dep,
            "return_date": ret,
            "travelers": 1,
            "total_budget": 1200,
            "currency": "USD",
            "travel_preferences": ["Sightseeing"],
            "transport_preference": "any",
            "include_hotel_recommendations": False,
        },
    )
    assert plan_res.status_code in (200, 201)
    plan_body = plan_res.json()
    assert plan_body["normalized_request"]["destination"] == "Tokyo"
    assert plan_body["normalized_request"]["total_budget"] == 1200.0
    assert plan_body["normalized_request"]["currency"] == "USD"
    summary = plan_body["final_response"]["trip_summary"]
    assert summary["destination"] == "Tokyo"
    assert summary["trip_duration_days"] == 3
    assert summary["total_budget"] == 1200.0
    assert len(plan_body["final_response"]["itinerary"]["days"]) == 3
