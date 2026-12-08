import asyncio
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agents import (
    BudgetOptimizationAgent,
    FinalResponseAgent,
    ItineraryAgent,
    ValidationConsistencyAgent,
)
from app.agents.base import AgentExecutionError, BaseAgent
from app.agents.registry import AgentRegistry
from app.api.routes.trips import get_workflow_registry
from app.graph import (
    OPERATIONAL_AGENT_NODE_IDS,
    TripState,
    TripStateSnapshot,
    WorkflowMode,
    build_initial_state_from_request,
    build_trip_graph,
    run_initial_trip_graph,
    run_parallel_trip_graph,
    run_sequential_trip_graph,
)
from app.main import app
from app.schemas.trip import (
    CurrencyCode,
    TransportPreference,
    TravelPlanRequest,
    TravelPreference,
)
from app.services.providers import create_default_registry
from app.services.routing import get_routing_adapter
from app.services.weather import get_weather_adapter


def _sample_request(
    *,
    transport: TransportPreference = TransportPreference.ANY,
    include_hotels: bool = True,
) -> TravelPlanRequest:
    dep = date.today() + timedelta(days=10)
    ret = dep + timedelta(days=2)
    return TravelPlanRequest(
        source="Delhi (DEL)",
        destination="Goa (GOI)",
        departure_date=dep,
        return_date=ret,
        travelers=2,
        total_budget=50000.0,
        currency=CurrencyCode.INR,
        travel_preferences=[TravelPreference.BEACHES, TravelPreference.SIGHTSEEING],
        transport_preference=transport,
        include_hotel_recommendations=include_hotels,
    )


def _fresh_ts() -> str:
    return datetime.now(timezone.utc).isoformat()


def _mock_routing_and_weather():
    dep = date.today() + timedelta(days=10)
    reg = create_default_registry(env_override={"HEIGIT_API_KEY": "heigit_dummy_routing"})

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


def _build_routing_registry(
    invoked: List[str],
    *,
    parallel_barrier: Optional[asyncio.Barrier] = None,
    fail_agents: Optional[Dict[str, Exception]] = None,
    emit_warning: bool = False,
) -> AgentRegistry:
    registry = AgentRegistry()
    dep_iso = (date.today() + timedelta(days=10)).isoformat()
    failures = fail_agents or {}

    def _make_stub(aid: str, name: str, factory, *, skip_fn=None, uses_barrier=False) -> BaseAgent:
        class _Stub(BaseAgent):
            agent_id = aid
            display_name = name
            description = f"Stub {aid}"
            implemented = True
            required_state_fields = ("request_id",)

            def should_skip(self, state: Mapping[str, Any]) -> Optional[str]:
                return skip_fn(state) if skip_fn else None

            async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
                invoked.append(self.agent_id)
                if uses_barrier and parallel_barrier is not None:
                    await asyncio.wait_for(parallel_barrier.wait(), timeout=2.0)
                if self.agent_id in failures:
                    raise failures[self.agent_id]
                return factory(state)

        return _Stub()

    registry.register(
        _make_stub(
            "flight_research_agent",
            "Flight Research Agent",
            lambda s: {
                "flight_research": {
                    "search_status": "completed",
                    "primary_provider": "serpapi",
                    "origin_iata": "DEL",
                    "destination_iata": "GOI",
                    "searched_at": _fresh_ts(),
                    "warnings": ["Flight note."] if emit_warning else [],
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
            uses_barrier=True,
        )
    )
    registry.register(
        _make_stub(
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
            uses_barrier=True,
        )
    )
    registry.register(
        _make_stub(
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
            uses_barrier=True,
        )
    )
    registry.register(
        _make_stub(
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
                    "accommodations": [],
                }
            },
            skip_fn=lambda s: (
                "Skipped because include_hotel_recommendations is false."
                if s.get("include_hotel_recommendations") is False
                else None
            ),
            uses_barrier=True,
        )
    )
    registry.register(
        _make_stub(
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
            skip_fn=lambda s: (
                "Skipped because destination research is disabled."
                if s.get("include_destination_activities") is False
                or s.get("skip_destination_research") is True
                else None
            ),
        )
    )

    routing_adapter, weather_adapter = _mock_routing_and_weather()

    class _WrappedItinerary(ItineraryAgent):
        async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
            invoked.append(self.agent_id)
            if self.agent_id in failures:
                raise failures[self.agent_id]
            return await super()._run(state)

    class _WrappedBudget(BudgetOptimizationAgent):
        async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
            invoked.append(self.agent_id)
            if self.agent_id in failures:
                raise failures[self.agent_id]
            return await super()._run(state)

    class _WrappedValidation(ValidationConsistencyAgent):
        async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
            invoked.append(self.agent_id)
            if self.agent_id in failures:
                raise failures[self.agent_id]
            return await super()._run(state)

    registry.register(_WrappedItinerary(routing_adapter, weather_adapter))
    registry.register(_WrappedBudget())
    registry.register(_WrappedValidation())
    registry.register(FinalResponseAgent())
    return registry


@pytest.mark.parametrize("mode", [WorkflowMode.SEQUENTIAL, WorkflowMode.PARALLEL])
@pytest.mark.parametrize(
    ("transport", "expected_transport_ran", "expected_skipped"),
    [
        (
            TransportPreference.ANY,
            {"flight_research_agent", "train_research_agent", "bus_research_agent"},
            set(),
        ),
        (
            TransportPreference.FLIGHT,
            {"flight_research_agent"},
            {"train_research_agent", "bus_research_agent"},
        ),
        (
            TransportPreference.TRAIN,
            {"train_research_agent"},
            {"flight_research_agent", "bus_research_agent"},
        ),
        (
            TransportPreference.BUS,
            {"bus_research_agent"},
            {"flight_research_agent", "train_research_agent"},
        ),
    ],
)
def test_transport_preferences_route_around_excluded_modes(
    mode, transport, expected_transport_ran, expected_skipped
):
    invoked: List[str] = []
    registry = _build_routing_registry(invoked)
    req = _sample_request(transport=transport, include_hotels=True)

    if mode == WorkflowMode.SEQUENTIAL:
        final_state = asyncio.run(run_sequential_trip_graph(req, agent_registry=registry))
    else:
        final_state = asyncio.run(run_parallel_trip_graph(req, agent_registry=registry))

    invoked_set = set(invoked)
    assert expected_transport_ran.issubset(invoked_set)
    # Routed-around nodes were never invoked at all
    assert expected_skipped.isdisjoint(invoked_set)

    for skip_id in expected_skipped:
        assert final_state["agent_statuses"][skip_id]["status"] == "skipped"
        assert skip_id not in final_state["completed_steps"]

    # Synthesis & validation always execute regardless of skipped optional transport
    for req_downstream in (
        "hotel_research_agent",
        "destination_activities_agent",
        "itinerary_agent",
        "budget_optimization_agent",
        "validation_consistency_agent",
    ):
        assert req_downstream in invoked_set
        assert final_state["agent_statuses"][req_downstream]["status"] == "completed"

    assert final_state["status"] in ("completed", "completed_with_warnings")
    assert final_state["next_route"] == "ready_for_final_response"
    assert final_state["validation_report"]["is_consistent"] is True
    assert final_state["pending_steps"] == []
    assert final_state["errors"] == []


@pytest.mark.parametrize("mode", [WorkflowMode.SEQUENTIAL, WorkflowMode.PARALLEL])
def test_hotel_recommendations_disabled_routes_around_hotel_agent(mode):
    invoked: List[str] = []
    registry = _build_routing_registry(invoked)
    req = _sample_request(transport=TransportPreference.FLIGHT, include_hotels=False)

    if mode == WorkflowMode.SEQUENTIAL:
        final_state = asyncio.run(run_sequential_trip_graph(req, agent_registry=registry))
    else:
        final_state = asyncio.run(run_parallel_trip_graph(req, agent_registry=registry))

    assert "hotel_research_agent" not in invoked
    assert final_state["hotel_research"] is None
    assert final_state["agent_statuses"]["hotel_research_agent"]["status"] == "skipped"
    assert "destination_activities_agent" in invoked
    assert "itinerary_agent" in invoked
    assert "budget_optimization_agent" in invoked
    assert "validation_consistency_agent" in invoked
    assert final_state["status"] in ("completed", "completed_with_warnings")
    assert final_state["next_route"] == "ready_for_final_response"
    assert final_state["pending_steps"] == []


@pytest.mark.parametrize("mode", [WorkflowMode.SEQUENTIAL, WorkflowMode.PARALLEL])
def test_optional_destination_activities_routing_documented_limitation(mode):
    # TravelPlanRequest requires travel_preferences (min_length=1) and has no opt-out flag,
    # so destination_activities_agent remains eligible across standard requests.
    invoked_default: List[str] = []
    reg_default = _build_routing_registry(invoked_default)
    req = _sample_request(transport=TransportPreference.FLIGHT, include_hotels=False)
    graph = build_trip_graph(agent_registry=reg_default, mode=mode)
    out_default = asyncio.run(graph.ainvoke(build_initial_state_from_request(req)))
    assert "destination_activities_agent" in invoked_default
    assert out_default["destination_research"] is not None
    assert out_default["agent_statuses"]["destination_activities_agent"]["status"] == "completed"


def test_parallel_selected_branches_fan_out_concurrently_and_join_before_destination():
    invoked: List[str] = []
    # Only train + hotel are eligible; Barrier(2) proves both selected branches run concurrently
    barrier = asyncio.Barrier(2)
    registry = _build_routing_registry(invoked, parallel_barrier=barrier)
    req = _sample_request(transport=TransportPreference.TRAIN, include_hotels=True)

    final_state = asyncio.run(run_parallel_trip_graph(req, agent_registry=registry))

    assert "flight_research_agent" not in invoked
    assert "bus_research_agent" not in invoked
    assert invoked.index("train_research_agent") < invoked.index("destination_activities_agent")
    assert invoked.index("hotel_research_agent") < invoked.index("destination_activities_agent")
    assert final_state["status"] in ("completed", "completed_with_warnings")
    assert final_state["next_route"] == "ready_for_final_response"
    assert final_state["pending_steps"] == []


def test_parallel_branch_failure_allows_siblings_to_finish_with_redaction_and_warnings():
    invoked: List[str] = []
    barrier = asyncio.Barrier(2)  # train (fails after barrier) + hotel (succeeds after barrier)
    registry = _build_routing_registry(
        invoked,
        parallel_barrier=barrier,
        fail_agents={
            "train_research_agent": AgentExecutionError(
                "RailCore error with api_key=rail_secret_xyz"
            )
        },
        emit_warning=True,
    )
    req = _sample_request(transport=TransportPreference.TRAIN, include_hotels=True)

    final_state = asyncio.run(run_parallel_trip_graph(req, agent_registry=registry))

    assert "train_research_agent" in invoked
    assert "hotel_research_agent" in invoked
    assert final_state["train_research"] is None
    assert final_state["hotel_research"] is not None
    assert final_state["agent_statuses"]["train_research_agent"]["status"] == "failed"
    assert final_state["agent_statuses"]["hotel_research_agent"]["status"] == "completed"
    assert final_state["agent_statuses"]["validation_consistency_agent"]["status"] == "completed"

    assert len(final_state["errors"]) == 1
    err = final_state["errors"][0]
    assert err["agent_id"] == "train_research_agent"
    assert err["error_category"] == "optional_research_failure"
    assert err["is_critical"] is False
    assert "rail_secret_xyz" not in str(final_state)

    assert final_state["status"] == "completed_with_warnings"
    assert final_state["pending_steps"] == []


def test_sequential_continuation_after_optional_failures_produces_completed_with_warnings():
    invoked: List[str] = []
    registry = _build_routing_registry(
        invoked,
        fail_agents={
            "flight_research_agent": RuntimeError("Timeout Bearer flight_tok_secret"),
            "hotel_research_agent": AgentExecutionError(
                "Geoapify quota token=hotel_tok_secret"
            ),
        },
    )
    req = _sample_request(transport=TransportPreference.ANY, include_hotels=True)

    final_state = asyncio.run(run_sequential_trip_graph(req, agent_registry=registry))

    assert tuple(invoked) == OPERATIONAL_AGENT_NODE_IDS
    assert final_state["flight_research"] is None
    assert final_state["hotel_research"] is None
    assert final_state["train_research"] is not None
    assert final_state["destination_research"] is not None
    assert final_state["itinerary_plan"]["generation_status"] == "completed"
    assert final_state["budget_estimate"]["total_estimated"] == 5000.0
    assert final_state["status"] == "completed_with_warnings"
    assert final_state["pending_steps"] == []

    assert len(final_state["errors"]) == 2
    assert all(e["error_category"] == "optional_research_failure" for e in final_state["errors"])
    assert all(e["is_critical"] is False for e in final_state["errors"])
    assert "flight_tok_secret" not in str(final_state)
    assert "hotel_tok_secret" not in str(final_state)


@pytest.mark.parametrize("mode", [WorkflowMode.SEQUENTIAL, WorkflowMode.PARALLEL])
def test_critical_stage_failure_short_circuits_and_marks_workflow_failed(mode):
    invoked: List[str] = []
    registry = _build_routing_registry(
        invoked,
        fail_agents={
            "itinerary_agent": RuntimeError("Synthesis crash api_key=critical_secret_777")
        },
    )
    req = _sample_request(transport=TransportPreference.FLIGHT, include_hotels=False)

    if mode == WorkflowMode.SEQUENTIAL:
        final_state = asyncio.run(run_sequential_trip_graph(req, agent_registry=registry))
    else:
        final_state = asyncio.run(run_parallel_trip_graph(req, agent_registry=registry))

    # Critical failure in itinerary_agent prevents dependent budget & validation from running
    assert "itinerary_agent" in invoked
    assert "budget_optimization_agent" not in invoked
    assert "validation_consistency_agent" not in invoked

    assert final_state["status"] == "failed"
    assert final_state["next_route"] == "workflow_failed"
    assert final_state["agent_statuses"]["itinerary_agent"]["status"] == "failed"
    assert "itinerary_agent" not in final_state["completed_steps"]
    assert "itinerary_and_budget_synthesis" in final_state["pending_steps"]
    assert final_state["budget_estimate"] is None
    assert final_state["validation_report"] is None

    assert len(final_state["errors"]) == 1
    assert final_state["errors"][0]["agent_id"] == "itinerary_agent"
    assert final_state["errors"][0]["error_category"] == "critical_stage_failure"
    assert final_state["errors"][0]["is_critical"] is True
    assert "critical_secret_777" not in str(final_state)


def test_clean_warnings_distinguished_from_clean_completed_and_backward_compatibility():
    # 1. Zero warnings & valid validation -> status == "completed"
    clean_invoked: List[str] = []
    clean_reg = _build_routing_registry(clean_invoked, emit_warning=False)

    class _ZeroWarnItinerary(BaseAgent):
        agent_id = "itinerary_agent"
        display_name = "Itinerary Agent"
        description = "Clean itinerary stub with zero warnings."
        implemented = True

        async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
            return {
                "itinerary_plan": {
                    "generation_status": "completed",
                    "generated_at": _fresh_ts(),
                    "warnings": [],
                    "days": [
                        {
                            "day_number": 1,
                            "date": state["departure_date"],
                            "title": "Day 1",
                            "items": [
                                {
                                    "title": "Baga Beach",
                                    "category": "attraction",
                                    "description": "Coastal visit",
                                    "start_time": "09:00",
                                    "end_time": "11:00",
                                    "duration_minutes": 120,
                                    "source_place_id": "attr_1",
                                }
                            ],
                        }
                    ],
                }
            }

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
                    "total_estimated": 12000.0,
                    "within_budget": True,
                    "budget_delta": 38000.0,
                    "per_person_estimated": 6000.0,
                    "categories": [
                        {
                            "category": "flights",
                            "estimated_amount": 12000.0,
                            "currency": "INR",
                            "source_provider": "serpapi",
                        }
                    ],
                    "missing_cost_categories": [],
                    "unconverted_totals": {},
                }
            }

    clean_reg.register(_ZeroWarnItinerary())
    clean_reg.register(_ZeroWarnBudget())
    clean_state = asyncio.run(
        run_parallel_trip_graph(
            _sample_request(transport=TransportPreference.FLIGHT, include_hotels=False),
            agent_registry=clean_reg,
        )
    )
    assert clean_state["status"] == "completed"
    assert clean_state["next_route"] == "ready_for_final_response"
    assert clean_state["warnings"] == []
    assert clean_state["errors"] == []

    # 2. Warning-emitting clean run -> status == "completed_with_warnings"
    warn_invoked: List[str] = []
    warn_reg = _build_routing_registry(warn_invoked, emit_warning=True)
    warn_state = asyncio.run(
        run_parallel_trip_graph(
            _sample_request(transport=TransportPreference.FLIGHT, include_hotels=False),
            agent_registry=warn_reg,
        )
    )
    assert warn_state["status"] == "completed_with_warnings"
    assert warn_state["errors"] == []
    assert "[flight_research_agent] Flight note." in warn_state["warnings"]
    TripStateSnapshot.model_validate(warn_state)

    # Phase 1 / Step 4.1 initialization-only & HTTP endpoints preserved
    req = _sample_request()
    init_state = run_initial_trip_graph(req)
    assert init_state["status"] == "initialized"
    assert init_state["next_route"] == "phase_1_complete"

    app.dependency_overrides[get_workflow_registry] = lambda: _build_routing_registry([])
    try:
        client = TestClient(app)
        res = client.post(
            "/api/trips/plan",
            json={
                "source": req.source,
                "destination": req.destination,
                "departure_date": req.departure_date.isoformat(),
                "return_date": req.return_date.isoformat(),
                "travelers": req.travelers,
                "total_budget": req.total_budget,
                "currency": req.currency.value,
                "travel_preferences": [p.value for p in req.travel_preferences],
                "transport_preference": req.transport_preference.value,
                "include_hotel_recommendations": req.include_hotel_recommendations,
            },
        )
        assert res.status_code == 201
        assert res.json()["final_response"] is not None
    finally:
        app.dependency_overrides.clear()

