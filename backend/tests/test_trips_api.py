from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Mapping, Optional

import httpx
from fastapi.testclient import TestClient

from app.agents import (
    BudgetOptimizationAgent,
    FinalResponseAgent,
    ItineraryAgent,
    ValidationConsistencyAgent,
)
from app.agents.base import AgentExecutionError, BaseAgent
from app.agents.registry import AgentRegistry
from app.api.routes.trips import get_trip_store_dep, get_workflow_registry
from app.core.config import ROOT_ENV_PATH, get_settings
from app.graph import run_initial_trip_graph
from app.main import app
from app.schemas.final_response import FinalTripResponse
from app.schemas.trip import (
    CurrencyCode,
    TransportPreference,
    TravelPlanRequest,
    TravelPlanResponse,
    TravelPreference,
)
from app.services.providers import create_default_registry
from app.services.routing import get_routing_adapter
from app.services.trip_store import InMemoryTripStore
from app.services.weather import get_weather_adapter

client = TestClient(app)


def _valid_payload() -> dict:
    dep = date.today() + timedelta(days=10)
    ret = dep + timedelta(days=2)
    return {
        "source": "Delhi (DEL)",
        "destination": "Goa (GOI)",
        "departure_date": dep.isoformat(),
        "return_date": ret.isoformat(),
        "travelers": 2,
        "total_budget": 50000,
        "currency": "INR",
        "travel_preferences": ["Beaches", "Sightseeing", "Local Food"],
        "transport_preference": "any",
        "include_hotel_recommendations": True,
    }


def _fresh_ts() -> str:
    return datetime.now(timezone.utc).isoformat()


def _mock_routing_and_weather():
    dep = date.today() + timedelta(days=10)
    reg = create_default_registry(env_override={"HEIGIT_API_KEY": "heigit_dummy_api"})

    def routing_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "durations": [[0.0, 600.0], [600.0, 0.0]],
                "distances": [[0.0, 3500.0], [3500.0, 0.0]],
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
                    "time": [(dep + timedelta(days=i)).isoformat() for i in range(3)],
                    "temperature_2m_max": [31.0, 31.0, 30.0],
                    "temperature_2m_min": [24.0, 24.0, 23.0],
                    "precipitation_sum": [0.0, 0.0, 0.0],
                    "wind_speed_10m_max": [12.0, 11.0, 12.0],
                    "weather_code": [0, 0, 0],
                },
            },
        )

    return (
        get_routing_adapter("heigit", registry=reg, transport=httpx.MockTransport(routing_handler)),
        get_weather_adapter("open_meteo", registry=reg, transport=httpx.MockTransport(weather_handler)),
    )


def _build_mock_registry(
    *,
    fail_agents: Optional[Dict[str, Exception]] = None,
    zero_warning_budget: bool = False,
) -> AgentRegistry:
    registry = AgentRegistry()
    dep_iso = (date.today() + timedelta(days=10)).isoformat()
    failures = fail_agents or {}

    def _stub(aid: str, name: str, factory, *, skip_fn=None) -> BaseAgent:
        class _Stub(BaseAgent):
            agent_id = aid
            display_name = name
            description = f"Mocked {aid}"
            implemented = True
            required_state_fields = ("request_id",)

            def should_skip(self, state: Mapping[str, Any]) -> Optional[str]:
                return skip_fn(state) if skip_fn else None

            async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
                if self.agent_id in failures:
                    raise failures[self.agent_id]
                return factory(state)

        return _Stub()

    registry.register(
        _stub(
            "flight_research_agent",
            "Flight Research Agent",
            lambda s: {
                "flight_research": {
                    "search_status": "completed",
                    "primary_provider": "serpapi",
                    "origin_iata": "DEL",
                    "destination_iata": "GOI",
                    "searched_at": _fresh_ts(),
                    "offers": [
                        {
                            "provider_id": "serpapi",
                            "total_price": 12000.0,
                            "currency": "INR",
                            "segments": [
                                {
                                    "carrier": "AI",
                                    "flight_number": "AI-881",
                                    "origin_iata": "DEL",
                                    "destination_iata": "GOI",
                                    "departure_time": f"{s['departure_date']}T08:00:00+05:30",
                                }
                            ],
                        }
                    ],
                }
            },
            skip_fn=lambda s: (
                "Skipped by transport preference."
                if s.get("transport_preference") not in ("any", "flight")
                else None
            ),
        )
    )
    registry.register(
        _stub(
            "train_research_agent",
            "Train Research Agent",
            lambda s: {
                "train_research": {
                    "search_status": "completed",
                    "primary_provider": "railcore",
                    "origin_station": "NDLS",
                    "destination_station": "MAO",
                    "journey_date": dep_iso,
                    "searched_at": _fresh_ts(),
                    "fares": [
                        {
                            "provider_id": "railcore",
                            "train_number": "12432",
                            "travel_class": "3A",
                            "total_fare": 2500.0,
                            "currency": "INR",
                        }
                    ],
                }
            },
            skip_fn=lambda s: (
                "Skipped by transport preference."
                if s.get("transport_preference") not in ("any", "train")
                else None
            ),
        )
    )
    registry.register(
        _stub(
            "bus_research_agent",
            "Bus Research Agent",
            lambda s: {
                "bus_research": {
                    "search_status": "completed",
                    "primary_provider": "apify",
                    "origin": "Delhi",
                    "destination": "Goa",
                    "travel_date": dep_iso,
                    "searched_at": _fresh_ts(),
                    "intercity_trips": [],
                }
            },
            skip_fn=lambda s: (
                "Skipped by transport preference."
                if s.get("transport_preference") not in ("any", "bus")
                else None
            ),
        )
    )
    registry.register(
        _stub(
            "hotel_research_agent",
            "Hotel Research Agent",
            lambda s: {
                "hotel_research": {
                    "search_status": "completed",
                    "primary_provider": "geoapify",
                    "destination": "Goa",
                    "searched_at": _fresh_ts(),
                    "supports_live_pricing": False,
                    "supports_live_availability": False,
                    "attribution": "© OpenStreetMap contributors / Geoapify",
                    "search_location": {"latitude": 15.4909, "longitude": 73.8278},
                    "accommodations": [
                        {
                            "provider_id": "geoapify",
                            "place_id": "hotel_1",
                            "name": "Palm Resort Goa",
                            "coordinates": {"latitude": 15.54, "longitude": 73.76},
                            "supports_live_pricing": False,
                            "supports_live_availability": False,
                            "is_bookable": False,
                        }
                    ],
                }
            },
            skip_fn=lambda s: (
                "Skipped because include_hotel_recommendations is false."
                if s.get("include_hotel_recommendations") is False
                else None
            ),
        )
    )
    registry.register(
        _stub(
            "destination_activities_agent",
            "Destination & Activities Agent",
            lambda s: {
                "destination_research": {
                    "search_status": "completed",
                    "primary_provider": "geoapify",
                    "destination": "Goa",
                    "searched_at": _fresh_ts(),
                    "attribution": "© OpenStreetMap contributors / Geoapify",
                    "attractions": [
                        {
                            "provider_id": "geoapify",
                            "place_id": "attr_1",
                            "name": "Baga Beach",
                            "category": "beaches",
                            "coordinates": {"latitude": 15.5553, "longitude": 73.7517},
                        }
                    ],
                }
            },
        )
    )

    routing_adapter, weather_adapter = _mock_routing_and_weather()

    class _WrappedItinerary(ItineraryAgent):
        async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
            if self.agent_id in failures:
                raise failures[self.agent_id]
            return await super()._run(state)

    class _ZeroWarnBudget(BaseAgent):
        agent_id = "budget_optimization_agent"
        display_name = "Budget Agent"
        description = "Clean quoted budget stub."
        implemented = True

        async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
            return {
                "budget_estimate": {
                    "calculation_status": "completed",
                    "calculated_at": _fresh_ts(),
                    "currency": "INR",
                    "total_estimated": 5000.0,
                    "within_budget": True,
                    "budget_delta": 45000.0,
                    "per_person_estimated": 2500.0,
                    "categories": [
                        {
                            "category": "trains",
                            "estimated_amount": 5000.0,
                            "currency": "INR",
                            "source_provider": "railcore",
                        }
                    ],
                    "missing_cost_categories": [],
                    "unconverted_totals": {},
                }
            }

    registry.register(_WrappedItinerary(routing_adapter, weather_adapter))
    registry.register(_ZeroWarnBudget() if zero_warning_budget else BudgetOptimizationAgent())
    registry.register(ValidationConsistencyAgent())
    registry.register(FinalResponseAgent())
    return registry


def _with_overrides(registry: AgentRegistry, store: InMemoryTripStore):
    app.dependency_overrides[get_workflow_registry] = lambda: registry
    app.dependency_overrides[get_trip_store_dep] = lambda: store


def test_health_check():
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"


def test_create_travel_plan_completed_and_get_retrieval():
    store = InMemoryTripStore()
    _with_overrides(_build_mock_registry(zero_warning_budget=True), store)
    try:
        payload = _valid_payload()
        response = client.post("/api/trips/plan", json=payload)
        assert response.status_code == 201
        body = response.json()

        parsed = TravelPlanResponse.model_validate(body)
        assert parsed.request_id.startswith("trip_")
        assert parsed.status == "completed"
        assert parsed.phase == "phase_5_completed"
        assert parsed.trip_duration_days == 3
        assert parsed.normalized_request.source == "Delhi (DEL)"
        assert parsed.normalized_request.currency == CurrencyCode.INR
        assert parsed.final_response is not None

        final_resp = FinalTripResponse.model_validate(body["final_response"])
        assert final_resp.workflow_status == "completed"
        assert final_resp.booking_completed is False
        assert final_resp.budget.total_estimated == 5000.0

        step_ids = {s["id"]: s["status"] for s in body["workflow_steps"]}
        assert step_ids["request_validation"] == "completed"
        assert step_ids["request_initialization"] == "completed"
        assert step_ids["flight_research_agent"] == "completed"
        assert step_ids["final_response_agent"] == "completed"

        # GET retrieval returns latest stored response including final_response
        fetch_res = client.get(f"/api/trips/{parsed.request_id}")
        assert fetch_res.status_code == 200
        fetched = TravelPlanResponse.model_validate(fetch_res.json())
        assert fetched.request_id == parsed.request_id
        assert fetched.status == "completed"
        assert fetched.final_response is not None
        assert fetched.final_response.budget.total_estimated == 5000.0
    finally:
        app.dependency_overrides.clear()


def test_create_travel_plan_partial_results_completed_with_warnings_and_get():
    store = InMemoryTripStore()
    reg = _build_mock_registry(
        fail_agents={
            "flight_research_agent": AgentExecutionError(
                "SerpApi outage with api_key=flight_secret_api_123"
            )
        }
    )
    _with_overrides(reg, store)
    try:
        response = client.post("/api/trips/plan", json=_valid_payload())
        assert response.status_code == 201
        body = response.json()

        assert body["status"] == "completed_with_warnings"
        assert body["phase"] == "phase_5_completed_with_warnings"
        assert len(body["workflow_errors"]) == 1
        assert body["workflow_errors"][0]["agent_id"] == "flight_research_agent"
        assert "flight_secret_api_123" not in str(body)

        final_resp = FinalTripResponse.model_validate(body["final_response"])
        assert final_resp.workflow_status == "completed_with_warnings"
        assert final_resp.transport.flights_status == "failed"
        assert final_resp.transport.trains_status == "available"
        assert final_resp.budget.total_estimated == 5000.0

        # GET retrieval of completed_with_warnings trip
        get_res = client.get(f"/api/trips/{body['request_id']}")
        assert get_res.status_code == 200
        fetched = get_res.json()
        assert fetched["status"] == "completed_with_warnings"
        assert fetched["final_response"]["transport"]["flights_status"] == "failed"
    finally:
        app.dependency_overrides.clear()


def test_critical_workflow_failure_returns_500_truthfully_and_redacts_secrets():
    store = InMemoryTripStore()
    reg = _build_mock_registry(
        fail_agents={
            "itinerary_agent": RuntimeError(
                "Critical synthesis failure Bearer critical_api_secret_777"
            )
        }
    )
    _with_overrides(reg, store)
    try:
        response = client.post("/api/trips/plan", json=_valid_payload())
        assert response.status_code == 500
        body = response.json()

        assert body["status"] == "failed"
        assert body["phase"] == "phase_5_failed"
        assert body["next_route"] == "workflow_failed"
        assert "workflow" in body["errors"]
        assert body["final_response"] is not None
        assert body["final_response"]["workflow_status"] == "failed"
        assert body["final_response"]["itinerary"]["status"] == "failed"
        assert "critical_api_secret_777" not in str(body)

        # Failed trip is stored with status="failed" (never marked completed)
        get_res = client.get(f"/api/trips/{body['request_id']}")
        assert get_res.status_code == 200
        assert get_res.json()["status"] == "failed"
    finally:
        app.dependency_overrides.clear()


def test_workflow_unhandled_exception_returns_safe_500_without_trace_or_secrets(monkeypatch):
    store = InMemoryTripStore()
    app.dependency_overrides[get_trip_store_dep] = lambda: store

    async def _exploding_graph(*args, **kwargs):
        raise RuntimeError("Fatal provider error token=super_secret_token_999")

    monkeypatch.setattr("app.api.routes.trips.run_parallel_trip_graph", _exploding_graph)
    try:
        response = client.post("/api/trips/plan", json=_valid_payload())
        assert response.status_code == 500
        body = response.json()

        assert body["status"] == "failed"
        assert body["final_response"] is None
        assert "workflow" in body["errors"]
        assert "super_secret_token_999" not in str(body)
        assert "Traceback" not in str(body)
        assert "Fatal provider error" not in str(body)
    finally:
        app.dependency_overrides.clear()


def test_unknown_request_id_returns_404():
    store = InMemoryTripStore()
    app.dependency_overrides[get_trip_store_dep] = lambda: store
    try:
        res = client.get("/api/trips/trip_does_not_exist")
        assert res.status_code == 404
    finally:
        app.dependency_overrides.clear()


def test_unique_request_ids_across_submissions():
    store = InMemoryTripStore()
    _with_overrides(_build_mock_registry(zero_warning_budget=True), store)
    try:
        payload = _valid_payload()
        res1 = client.post("/api/trips/plan", json=payload).json()
        res2 = client.post("/api/trips/plan", json=payload).json()
        assert res1["request_id"] != res2["request_id"]
    finally:
        app.dependency_overrides.clear()


def test_hotel_skip_and_transport_skip_reflected_in_workflow_steps():
    store = InMemoryTripStore()
    _with_overrides(_build_mock_registry(zero_warning_budget=True), store)
    try:
        payload = _valid_payload()
        payload["include_hotel_recommendations"] = False
        payload["transport_preference"] = "train"

        response = client.post("/api/trips/plan", json=payload)
        assert response.status_code == 201
        step_ids = {s["id"]: s["status"] for s in response.json()["workflow_steps"]}
        assert step_ids["hotel_research_agent"] == "skipped"
        assert step_ids["flight_research_agent"] == "skipped"
        assert step_ids["bus_research_agent"] == "skipped"
        assert step_ids["train_research_agent"] == "completed"
    finally:
        app.dependency_overrides.clear()


def test_return_date_before_departure_date_rejected():
    payload = _valid_payload()
    dep = date.fromisoformat(payload["departure_date"])
    payload["return_date"] = (dep - timedelta(days=1)).isoformat()

    response = client.post("/api/trips/plan", json=payload)
    assert response.status_code == 422
    assert "Return date must not precede departure date." in str(response.json())


def test_past_departure_date_rejected():
    payload = _valid_payload()
    payload["departure_date"] = (date.today() - timedelta(days=1)).isoformat()

    response = client.post("/api/trips/plan", json=payload)
    assert response.status_code == 422
    assert "departure_date" in response.json()["errors"]


def test_non_positive_travelers_rejected():
    payload = _valid_payload()
    payload["travelers"] = 0

    response = client.post("/api/trips/plan", json=payload)
    assert response.status_code == 422
    assert "travelers" in response.json()["errors"]


def test_negative_budget_rejected():
    payload = _valid_payload()
    payload["total_budget"] = -100

    response = client.post("/api/trips/plan", json=payload)
    assert response.status_code == 422
    assert "total_budget" in response.json()["errors"]


def test_invalid_preference_rejected():
    payload = _valid_payload()
    payload["travel_preferences"] = ["InvalidCategory"]

    response = client.post("/api/trips/plan", json=payload)
    assert response.status_code == 422
    assert "travel_preferences" in str(response.json()["errors"])


def test_same_source_and_destination_rejected():
    payload = _valid_payload()
    payload["destination"] = "delhi (del)"

    response = client.post("/api/trips/plan", json=payload)
    assert response.status_code == 422
    assert "Destination must be different" in str(response.json())


def test_initialization_only_compatibility_preserved():
    dep = date.today() + timedelta(days=10)
    req = TravelPlanRequest(
        source="Delhi (DEL)",
        destination="Goa (GOI)",
        departure_date=dep,
        return_date=dep + timedelta(days=2),
        travelers=2,
        total_budget=50000.0,
        currency=CurrencyCode.INR,
        travel_preferences=[TravelPreference.BEACHES],
        transport_preference=TransportPreference.ANY,
        include_hotel_recommendations=True,
    )
    init_state = run_initial_trip_graph(req)
    assert init_state["status"] == "initialized"
    assert init_state["next_route"] == "phase_1_complete"
    assert init_state["final_response"] is None


def test_cors_allows_frontend_origin():
    response = client.options(
        "/api/trips/plan",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert response.status_code == 200
    assert response.headers.get("access-control-allow-origin") == "http://localhost:5173"


def test_settings_loads_root_env_safely():
    settings = get_settings()
    assert ROOT_ENV_PATH.name == ".env"
    assert ROOT_ENV_PATH.exists()
    assert settings.app_name == "TripMate AI API"


def test_create_travel_plan_without_budget_uses_real_itinerary_and_budget_agents():
    store = InMemoryTripStore()
    reg = _build_mock_registry(zero_warning_budget=False)

    # Override itinerary & budget agents cleanly to exercise real Phase 9.3 agents with zero research data
    class _EmptyDest(BaseAgent):
        agent_id = "destination_activities_agent"
        display_name = "Destination Research"
        description = "Returns no attractions"
        implemented = True

        async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
            return {
                "destination_research": {
                    "search_status": "no_results",
                    "destination": "Goa",
                    "searched_at": _fresh_ts(),
                    "attractions": [],
                }
            }

    class _NoFaresFlight(BaseAgent):
        agent_id = "flight_research_agent"
        display_name = "Flight Research"
        description = "Returns no fares"
        implemented = True

        def should_skip(self, state: Mapping[str, Any]) -> Optional[str]:
            return None

        async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
            return {
                "flight_research": {
                    "search_status": "no_results",
                    "searched_at": _fresh_ts(),
                    "offers": [],
                }
            }

    reg.register(_NoFaresFlight())
    reg.register(_EmptyDest())
    reg.register(ItineraryAgent())
    reg.register(BudgetOptimizationAgent())

    _with_overrides(reg, store)
    try:
        payload = _valid_payload()
        payload["total_budget"] = None
        payload["transport_preference"] = "flight"
        payload["include_hotel_recommendations"] = False

        response = client.post("/api/trips/plan", json=payload)
        assert response.status_code == 201
        body = response.json()
        assert body["normalized_request"]["total_budget"] is None

        final_resp = FinalTripResponse.model_validate(body["final_response"])
        assert final_resp.trip_summary.total_budget is None
        assert final_resp.itinerary.status == "available"
        assert len(final_resp.itinerary.days) == 3
        assert final_resp.budget.user_budget is None
        assert final_resp.budget.total_estimated is None
        assert final_resp.budget.within_budget is None
        assert final_resp.budget.budget_fit_status == "no_budget_set"
    finally:
        app.dependency_overrides.clear()


def test_phase95_optional_budget_and_preferences_and_profile_priority():
    from datetime import datetime, timezone

    from app.api.routes.trips import get_profile_store_dep
    from app.schemas.profile import UserTravelProfile
    from app.services.profile_store import InMemoryTravelProfileStore

    now = datetime.now(timezone.utc)
    store = InMemoryTripStore()
    profile_store = InMemoryTravelProfileStore()
    profile_store.save(
        UserTravelProfile(
            profile_id="p95_user",
            preferred_travel_types=["Adventure", "Nature & Wildlife"],
            preferred_currency="USD",
            created_at=now,
            updated_at=now,
        )
    )
    _with_overrides(_build_mock_registry(zero_warning_budget=False), store)
    app.dependency_overrides[get_profile_store_dep] = lambda: profile_store
    dep = (date.today() + timedelta(days=10)).isoformat()
    ret = (date.today() + timedelta(days=12)).isoformat()
    try:
        # 1. Neither budget nor preferences supplied
        r_neither = client.post(
            "/api/trips/plan",
            json={
                "source": "Delhi (DEL)",
                "destination": "Goa (GOI)",
                "departure_date": dep,
                "return_date": ret,
                "travelers": 2,
                "total_budget": None,
                "currency": "INR",
                "travel_preferences": [],
                "transport_preference": "any",
                "include_hotel_recommendations": True,
            },
        )
        assert r_neither.status_code == 201
        b_neither = r_neither.json()
        assert b_neither["normalized_request"]["total_budget"] is None
        assert b_neither["normalized_request"]["travel_preferences"] == []
        assert b_neither["final_response"]["trip_summary"]["total_budget"] is None
        assert b_neither["final_response"]["budget"]["user_budget"] is None
        assert b_neither["final_response"]["budget"]["within_budget"] is None
        assert b_neither["final_response"]["budget"]["budget_fit_status"] in (
            "no_budget_set",
            "incomplete_pricing",
        )

        # 2. With profile_id and omitted optional preferences/currency -> profile defaults apply, budget stays None
        r_prof = client.post(
            "/api/trips/plan?profile_id=p95_user",
            json={
                "source": "Delhi (DEL)",
                "destination": "Goa (GOI)",
                "departure_date": dep,
                "return_date": ret,
                "travelers": 2,
            },
        )
        assert r_prof.status_code == 201
        b_prof = r_prof.json()
        assert b_prof["normalized_request"]["travel_preferences"] == ["Adventure", "Nature & Wildlife"]
        assert b_prof["normalized_request"]["currency"] == "USD"
        assert b_prof["normalized_request"]["total_budget"] is None

        # 3. Explicit request values ALWAYS override saved profile defaults
        r_override = client.post(
            "/api/trips/plan?profile_id=p95_user",
            json={
                "source": "Delhi (DEL)",
                "destination": "Goa (GOI)",
                "departure_date": dep,
                "return_date": ret,
                "travelers": 2,
                "currency": "EUR",
                "travel_preferences": ["Beaches"],
            },
        )
        assert r_override.status_code == 201
        b_override = r_override.json()
        assert b_override["normalized_request"]["travel_preferences"] == ["Beaches"]
        assert b_override["normalized_request"]["currency"] == "EUR"
        assert b_override["normalized_request"]["total_budget"] is None

        # 4. use_profile_context=false disables saved profile preference/currency prefill
        r_disabled = client.post(
            "/api/trips/plan?profile_id=p95_user&use_profile_context=false",
            json={
                "source": "Delhi (DEL)",
                "destination": "Goa (GOI)",
                "departure_date": dep,
                "return_date": ret,
                "travelers": 2,
            },
        )
        assert r_disabled.status_code == 201
        b_disabled = r_disabled.json()
        assert b_disabled["normalized_request"]["travel_preferences"] == []
        assert b_disabled["normalized_request"]["currency"] == "INR"
        assert b_disabled["normalized_request"]["total_budget"] is None
    finally:
        app.dependency_overrides.clear()
