from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from fastapi.testclient import TestClient
import httpx
import pytest

from app.agents.base import BaseAgent
from app.agents.budget_optimization import BudgetOptimizationAgent
from app.agents.final_response import FinalResponseAgent
from app.agents.itinerary import ItineraryAgent
from app.agents.registry import AgentRegistry
from app.agents.validation_consistency import ValidationConsistencyAgent
from app.api.routes import profiles as profiles_routes
from app.api.routes import trips as trips_routes
from app.main import app
from app.schemas.trip import FinalTripResponse
from app.services.clarification_store import SQLiteClarificationSessionStore
from app.services.db import SQLiteDatabase
from app.services.llm.clarification import ClarificationService
from app.services.llm.gateway import LLMGateway
from app.services.llm.intent_extraction import IntentExtractionService
from app.services.llm.providers import (
    DEFAULT_GEMINI_BASE_URL,
    DEFAULT_GEMINI_MODEL_ID,
    DEFAULT_GROQ_BASE_URL,
    DEFAULT_GROQ_MODEL_ID,
    GeminiLLMAdapter,
    GroqLLMAdapter,
    LLMProviderConfig,
)
from app.services.llm.trip_modification import TripModificationService
from app.services.places.models import PlaceRecord
from app.services.profile_store import SQLiteTravelProfileStore
from app.services.providers import create_default_registry
from app.services.routing import get_routing_adapter
from app.services.trip_store import SQLiteTripStore
from app.services.weather import get_weather_adapter


def _fresh_ts() -> str:
    return datetime.now(timezone.utc).isoformat()


def _mock_routing_and_weather():
    dep = date.today() + timedelta(days=12)
    reg = create_default_registry(env_override={"HEIGIT_API_KEY": "heigit_qa_dummy"})

    def routing_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "durations": [[0.0, 540.0], [540.0, 0.0]],
                "distances": [[0.0, 2900.0], [2900.0, 0.0]],
            },
        )

    def weather_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "latitude": 15.55,
                "longitude": 73.75,
                "timezone": "Asia/Kolkata",
                "daily": {
                    "time": [(dep + timedelta(days=i)).isoformat() for i in range(4)],
                    "temperature_2m_max": [30.0, 31.0, 29.0, 30.0],
                    "temperature_2m_min": [24.0, 24.0, 23.0, 24.0],
                    "precipitation_sum": [0.0, 0.2, 0.0, 0.0],
                    "wind_speed_10m_max": [12.0, 14.0, 11.0, 10.0],
                    "weather_code": [0, 1, 0, 0],
                },
            },
        )

    return (
        get_routing_adapter("heigit", registry=reg, transport=httpx.MockTransport(routing_handler)),
        get_weather_adapter("open_meteo", registry=reg, transport=httpx.MockTransport(weather_handler)),
    )


def _qa_registry(*, fail_flight: bool = False, empty_dest: bool = False) -> AgentRegistry:
    registry = AgentRegistry()
    dep_iso = (date.today() + timedelta(days=12)).isoformat()

    class _Stub(BaseAgent):
        def __init__(self, aid: str, name: str, fn):
            self.agent_id = aid
            self.display_name = name
            self.description = f"QA stub {aid}"
            self.implemented = True
            self.required_state_fields = ("request_id",)
            self._fn = fn

        async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
            return self._fn(state)

    def _flight(state: Mapping[str, Any]) -> Dict[str, Any]:
        if fail_flight:
            raise RuntimeError("Upstream serpapi api_key=SECRET_QA_FLT_999 unavailable")
        return {
            "flight_research": {
                "search_status": "completed",
                "primary_provider": "serpapi",
                "searched_at": _fresh_ts(),
                "offers": [
                    {
                        "provider_id": "serpapi",
                        "offer_id": "flt_qa_1",
                        "total_price": 9800.0,
                        "currency": "INR",
                        "total_duration_minutes": 140,
                        "stops": 0,
                        "booking_url": "https://flights.example.com/qa-del-goi",
                        "segments": [
                            {
                                "carrier_name": "IndiGo",
                                "flight_number": "6E-101",
                                "origin_iata": "DEL",
                                "destination_iata": "GOI",
                                "departure_time": f"{dep_iso}T08:15:00+05:30",
                                "arrival_time": f"{dep_iso}T10:35:00+05:30",
                                "duration_minutes": 140,
                            }
                        ],
                    }
                ],
            }
        }

    def _train(state: Mapping[str, Any]) -> Dict[str, Any]:
        return {
            "train_research": {
                "search_status": "completed",
                "primary_provider": "railcore",
                "searched_at": _fresh_ts(),
                "schedules": [
                    {
                        "provider_id": "railcore",
                        "train_number": "12432",
                        "train_name": "Rajdhani Express",
                        "origin_station": "NDLS",
                        "destination_station": "MAO",
                        "departure_time": "10:00",
                        "arrival_time": "09:15",
                        "duration_minutes": 1395,
                    }
                ],
                "fares": [
                    {
                        "provider_id": "railcore",
                        "train_number": "12432",
                        "travel_class": "2A",
                        "total_fare": 3100.0,
                        "currency": "INR",
                    }
                ],
            }
        }

    def _hotel(state: Mapping[str, Any]) -> Dict[str, Any]:
        return {
            "hotel_research": {
                "search_status": "completed",
                "primary_provider": "geoapify",
                "searched_at": _fresh_ts(),
                "supports_live_pricing": False,
                "supports_live_availability": False,
                "accommodations": [
                    {
                        "provider_id": "geoapify",
                        "place_id": "acc_qa_1",
                        "name": "Miramar Residency",
                        "coordinates": {"latitude": 15.48, "longitude": 73.81},
                        "supports_live_pricing": False,
                        "supports_live_availability": False,
                        "is_bookable": False,
                    }
                ],
            }
        }

    def _dest(state: Mapping[str, Any]) -> Dict[str, Any]:
        if empty_dest:
            return {
                "destination_research": {
                    "search_status": "failed",
                    "destination": state["destination"],
                    "searched_at": _fresh_ts(),
                    "attractions": [],
                    "warnings": ["Destination research provider unavailable (apiKey=SECRET_GEO_888)."],
                }
            }
        return {
            "destination_research": {
                "search_status": "completed",
                "primary_provider": "geoapify",
                "destination": state["destination"],
                "searched_at": _fresh_ts(),
                "attractions": [
                    PlaceRecord(
                        provider_id="geoapify",
                        place_id="place_qa_1",
                        name="Aguada Fort",
                        category="heritage",
                        categories=["tourism.sights"],
                        coordinates={"latitude": 15.4922, "longitude": 73.7736},
                    ).model_dump(mode="json")
                ],
            }
        }

    registry.register(_Stub("flight_research_agent", "Flight Research", _flight))
    registry.register(_Stub("train_research_agent", "Train Research", _train))
    registry.register(
        _Stub(
            "bus_research_agent",
            "Bus Research",
            lambda _s: {"bus_research": {"search_status": "no_results", "trips": []}},
        )
    )
    registry.register(_Stub("hotel_research_agent", "Hotel Research", _hotel))
    registry.register(_Stub("destination_activities_agent", "Destination Research", _dest))
    rt, wt = _mock_routing_and_weather()
    registry.register(ItineraryAgent(routing_adapter=rt, weather_adapter=wt))
    registry.register(BudgetOptimizationAgent())
    registry.register(ValidationConsistencyAgent())
    registry.register(FinalResponseAgent())
    return registry


def _field(status: str, value: Any = None, *, raw_text: Optional[str] = None) -> Dict[str, Any]:
    d: Dict[str, Any] = {"status": status, "value": value, "confidence": 0.9 if status == "extracted" else None}
    if raw_text is not None:
        d["raw_text"] = raw_text
    return d


@pytest.mark.parametrize(
    ("case_name", "budget", "preferences"),
    [
        ("both_supplied", 45000.0, ["Beaches", "Heritage & Culture"]),
        ("neither_supplied", None, []),
        ("budget_only", 40000.0, []),
        ("preferences_only", None, ["Heritage & Culture"]),
    ],
)
def test_phase96_e2e_input_combinations_and_critical_agents(tmp_path: Path, case_name: str, budget: Optional[float], preferences: list[str]):
    db = SQLiteDatabase(f"sqlite:///{(tmp_path / f'{case_name}.db').as_posix()}")
    trip_store = SQLiteTripStore(db)
    profile_store = SQLiteTravelProfileStore(db)
    reg = _qa_registry()

    app.dependency_overrides.clear()
    app.dependency_overrides[trips_routes.get_trip_store_dep] = lambda: trip_store
    app.dependency_overrides[trips_routes.get_profile_store_dep] = lambda: profile_store
    app.dependency_overrides[trips_routes.get_workflow_registry] = lambda: reg

    dep = (date.today() + timedelta(days=12)).isoformat()
    ret = (date.today() + timedelta(days=14)).isoformat()

    try:
        with TestClient(app) as client:
            resp = client.post(
                "/api/trips/plan",
                json={
                    "source": "Delhi (DEL)",
                    "destination": "Goa (GOI)",
                    "departure_date": dep,
                    "return_date": ret,
                    "travelers": 2,
                    "total_budget": budget,
                    "currency": "INR",
                    "travel_preferences": preferences,
                    "transport_preference": "any",
                    "include_hotel_recommendations": True,
                },
            )
            assert resp.status_code == 201
            assert resp.headers.get("x-request-id")
            body = resp.json()
            assert body["normalized_request"]["total_budget"] == budget
            assert body["normalized_request"]["travel_preferences"] == preferences

            fr = FinalTripResponse.model_validate(body["final_response"])
            assert fr.itinerary.status == "available"
            assert len(fr.itinerary.days) == 3
            assert any(item.is_confirmed for day in fr.itinerary.days for item in day.items)
            assert fr.budget.user_budget == budget
            if budget is None:
                assert fr.budget.within_budget is None
            assert fr.budget.quoted_total > 0  # flight + train quotes accurately aggregated
            assert "accommodation" in fr.budget.missing_cost_categories

            # Reload from SQLite store cleanly
            loaded = trip_store.get(body["request_id"])
            assert loaded is not None
            assert loaded.response.normalized_request.total_budget == budget
    finally:
        app.dependency_overrides.clear()
        db.close()


def test_phase96_e2e_llm_fallback_partial_failures_modification_and_isolation(tmp_path: Path):
    db = SQLiteDatabase(f"sqlite:///{(tmp_path / 'qa_full.db').as_posix()}")
    trip_store = SQLiteTripStore(db)
    profile_store = SQLiteTravelProfileStore(db)
    clar_store = SQLiteClarificationSessionStore(db)

    dep = (date.today() + timedelta(days=14)).isoformat()
    ret = (date.today() + timedelta(days=16)).isoformat()

    # Gemini primary fails with 429 -> Groq fallback succeeds for intent extraction
    gemini_adapter = GeminiLLMAdapter(
        LLMProviderConfig(
            provider_id="gemini",
            api_key="SECRET_GEM_PRIMARY",
            base_url=DEFAULT_GEMINI_BASE_URL,
            model_id=DEFAULT_GEMINI_MODEL_ID,
            timeout_seconds=10.0,
        ),
        transport=httpx.MockTransport(lambda _r: httpx.Response(429, json={"error": "quota"})),
    )
    groq_adapter = GroqLLMAdapter(
        LLMProviderConfig(
            provider_id="groq",
            api_key="SECRET_GROQ_FALLBACK",
            base_url=DEFAULT_GROQ_BASE_URL,
            model_id=DEFAULT_GROQ_MODEL_ID,
            timeout_seconds=10.0,
        ),
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "source": _field("extracted", "Delhi"),
                                        "destination": _field("extracted", "Goa"),
                                        "departure_date": _field("extracted", dep),
                                        "return_date": _field("extracted", ret),
                                        "trip_duration_days": _field("missing"),
                                        "travelers": _field("extracted", 2),
                                        "total_budget": _field("unspecified"),
                                        "currency": _field("unspecified"),
                                        "transport_preference": _field("extracted", "any"),
                                        "include_hotel_recommendations": _field("extracted", True),
                                        "travel_preferences": _field("unspecified"),
                                        "interests_and_activities": _field("unspecified"),
                                        "accommodation_preferences": _field("unspecified"),
                                        "constraints": _field("unspecified"),
                                    }
                                )
                            }
                        }
                    ]
                },
            )
        ),
    )
    gw = LLMGateway(adapters=[gemini_adapter, groq_adapter])
    reg = _qa_registry(fail_flight=True, empty_dest=True)

    app.dependency_overrides.clear()
    app.dependency_overrides[profiles_routes.get_profile_store_dep] = lambda: profile_store
    app.dependency_overrides[profiles_routes.get_profile_trip_store_dep] = lambda: trip_store
    app.dependency_overrides[profiles_routes.get_profile_clarification_store_dep] = lambda: clar_store
    app.dependency_overrides[trips_routes.get_trip_store_dep] = lambda: trip_store
    app.dependency_overrides[trips_routes.get_profile_store_dep] = lambda: profile_store
    app.dependency_overrides[trips_routes.get_clarification_store_dep] = lambda: clar_store
    app.dependency_overrides[trips_routes.get_workflow_registry] = lambda: reg
    app.dependency_overrides[trips_routes.get_intent_extraction_service] = lambda: IntentExtractionService(gateway=gw)
    app.dependency_overrides[trips_routes.get_clarification_service] = lambda: ClarificationService(
        gateway=gw, session_store=clar_store, profile_store=profile_store
    )
    mod_gw = LLMGateway(
        adapters=[
            GroqLLMAdapter(
                LLMProviderConfig(
                    provider_id="groq",
                    api_key="SECRET_MOD_GROQ",
                    base_url=DEFAULT_GROQ_BASE_URL,
                    model_id=DEFAULT_GROQ_MODEL_ID,
                    timeout_seconds=10.0,
                ),
                transport=httpx.MockTransport(
                    lambda _r: httpx.Response(
                        200,
                        json={
                            "choices": [
                                {
                                    "message": {
                                        "content": json.dumps(
                                            {
                                                "duration_delta_days": {
                                                    "status": "changed",
                                                    "value": 1,
                                                },
                                                "travel_preferences": {
                                                    "status": "changed",
                                                    "value": ["Heritage & Culture"],
                                                },
                                            }
                                        )
                                    }
                                }
                            ]
                        },
                    )
                ),
            )
        ]
    )
    app.dependency_overrides[trips_routes.get_trip_modification_service] = lambda: TripModificationService(
        gateway=mod_gw, trip_store=trip_store
    )

    try:
        with TestClient(app) as client:
            client.post("/api/profiles", json={"profile_id": "qa_alice"})
            client.post("/api/profiles", json={"profile_id": "qa_bob"})

            # 1. Intent extraction (Gemini -> Groq fallback) + preview
            ext = client.post("/api/trips/intent", json={"query": f"Train trip from Delhi to Goa {dep} to {ret} for 2 people"})
            assert ext.status_code == 200
            ext_body = ext.json()
            assert ext_body["provider"] == "groq"
            assert ext_body["fallback_used"] is True
            assert "SECRET_GEM_PRIMARY" not in ext.text

            prev = client.post("/api/trips/intent/preview", json={"intent": ext_body["extracted_intent"]})
            assert prev.status_code == 200
            assert prev.json()["ready"] is True
            req_payload = prev.json()["travel_request"]

            # 2. Plan execution with partial transport failure & empty destination research
            plan = client.post("/api/trips/plan?profile_id=qa_alice", json=req_payload)
            assert plan.status_code == 201
            plan_body = plan.json()
            assert plan_body["status"] == "completed_with_warnings"
            assert "SECRET_QA_FLT_999" not in plan.text
            assert "SECRET_GEO_888" not in plan.text

            fr = FinalTripResponse.model_validate(plan_body["final_response"])
            # Missing destination research -> general AI suggestions with unverified metadata strictly preserved
            assert fr.itinerary.status == "available"
            all_items = [item for day in fr.itinerary.days for item in day.items]
            assert len(all_items) > 0
            assert all(item.is_confirmed is False for item in all_items)
            assert all(item.source_place_id is None and item.source_provider is None for item in all_items)
            assert all(item.coordinates is None for item in all_items)

            # Budget calculates verified train fare (3100 * 2 travelers = 6200) while keeping unpriced categories separate
            assert fr.budget.quoted_total == 6200.0
            assert fr.budget.per_person_estimated == 3100.0
            assert fr.budget.user_budget is None
            assert "accommodation" in fr.budget.missing_cost_categories

            # 3. Modify trip -> creates v2 and preserves v1 lineage
            orig_id = plan_body["request_id"]
            mod = client.post(
                f"/api/trips/{orig_id}/modify?profile_id=qa_alice",
                json={"message": "Extend by 1 day and focus on Heritage & Culture."},
            )
            assert mod.status_code == 200
            mod_body = mod.json()
            assert mod_body["version"] == 2
            assert mod_body["updated_plan"]["trip_duration_days"] == 4
            assert mod_body["updated_plan"]["normalized_request"]["travel_preferences"] == ["Heritage & Culture"]

            # 4. Cross-profile isolation check
            assert client.get(f"/api/profiles/qa_bob/trips/{orig_id}").status_code == 403
            assert client.delete(f"/api/trips/{orig_id}?profile_id=qa_bob").status_code == 403
    finally:
        app.dependency_overrides.clear()
        db.close()
