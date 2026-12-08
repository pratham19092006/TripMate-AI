import asyncio
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional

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
from app.api.routes.trips import get_workflow_registry
from app.graph import (
    FINALIZE_WORKFLOW_NODE_ID,
    FINAL_RESPONSE_NODE_ID,
    INITIALIZE_REQUEST_NODE_ID,
    OPERATIONAL_AGENT_NODE_IDS,
    SEQUENTIAL_WORKFLOW_ORDER,
    TripStateSnapshot,
    WorkflowMode,
    build_trip_graph,
    run_initial_trip_graph,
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
    ret = dep + timedelta(days=2)  # 3-day trip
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


def _build_mock_routing_and_weather():
    dep = date.today() + timedelta(days=10)
    reg = create_default_registry(env_override={"HEIGIT_API_KEY": "heigit_dummy_seq"})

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
                    "temperature_2m_max": [31.0, 31.5, 30.5],
                    "temperature_2m_min": [24.0, 24.0, 23.5],
                    "precipitation_sum": [0.0, 0.0, 0.0],
                    "wind_speed_10m_max": [12.0, 11.0, 13.0],
                    "weather_code": [0, 1, 0],
                },
            },
        )

    routing_adapter = get_routing_adapter(
        "heigit", registry=reg, transport=httpx.MockTransport(routing_handler)
    )
    weather_adapter = get_weather_adapter(
        "open_meteo", registry=reg, transport=httpx.MockTransport(weather_handler)
    )
    return routing_adapter, weather_adapter


def _make_research_stub(
    *,
    aid: str,
    name: str,
    execution_log: List[str],
    state_factory,
    skip_fn=None,
    fail_exc: Optional[Exception] = None,
) -> BaseAgent:
    class _StubAgent(BaseAgent):
        agent_id = aid
        display_name = name
        description = f"Stub for {aid}"
        implemented = True
        required_state_fields = ("request_id",)

        def should_skip(self, state: Mapping[str, Any]) -> Optional[str]:
            if skip_fn is not None:
                return skip_fn(state)
            return None

        async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
            execution_log.append(self.agent_id)
            if fail_exc is not None:
                raise fail_exc
            return state_factory(state)

    return _StubAgent()


def _build_stubbed_sequential_registry(
    execution_log: List[str],
    *,
    fail_flight: bool = False,
    fail_hotel: bool = False,
) -> AgentRegistry:
    registry = AgentRegistry()
    dep_iso = (date.today() + timedelta(days=10)).isoformat()

    flight_agent = _make_research_stub(
        aid="flight_research_agent",
        name="Flight Research Agent",
        execution_log=execution_log,
        skip_fn=lambda s: (
            "Skipped due to transport preference."
            if s.get("transport_preference") not in ("any", "flight")
            else None
        ),
        fail_exc=(
            AgentExecutionError("SerpApi failed with api_key=secret_flight_token")
            if fail_flight
            else None
        ),
        state_factory=lambda s: {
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
    )

    train_agent = _make_research_stub(
        aid="train_research_agent",
        name="Train Research Agent",
        execution_log=execution_log,
        skip_fn=lambda s: (
            "Skipped due to transport preference."
            if s.get("transport_preference") not in ("any", "train")
            else None
        ),
        state_factory=lambda s: {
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
    )

    bus_agent = _make_research_stub(
        aid="bus_research_agent",
        name="Bus Research Agent",
        execution_log=execution_log,
        skip_fn=lambda s: (
            "Skipped due to transport preference."
            if s.get("transport_preference") not in ("any", "bus")
            else None
        ),
        state_factory=lambda s: {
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
    )

    hotel_agent = _make_research_stub(
        aid="hotel_research_agent",
        name="Hotel Research Agent",
        execution_log=execution_log,
        skip_fn=lambda s: (
            "Skipped because include_hotel_recommendations is false."
            if s.get("include_hotel_recommendations") is False
            else None
        ),
        fail_exc=RuntimeError("Geoapify error token=secret_hotel_token") if fail_hotel else None,
        state_factory=lambda s: {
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
    )

    def _dest_factory(s: Mapping[str, Any]) -> Dict[str, Any]:
        # Verify destination agent sees hotel_research coordinates from earlier sequential step
        seen_hotel = s.get("hotel_research")
        notes = (
            ["Reused hotel_research location."]
            if isinstance(seen_hotel, Mapping) and seen_hotel.get("search_location")
            else ["No prior hotel_research location."]
        )
        return {
            "destination_research": {
                "search_status": "completed",
                "primary_provider": "geoapify",
                "destination": "Goa",
                "searched_at": _fresh_ts(),
                "attribution": "© OpenStreetMap contributors / Geoapify",
                "notes": notes,
                "attractions": [
                    {
                        "provider_id": "geoapify",
                        "place_id": "attr_1",
                        "name": "Baga Beach",
                        "category": "beaches",
                        "coordinates": {"latitude": 15.5553, "longitude": 73.7517},
                    },
                    {
                        "provider_id": "geoapify",
                        "place_id": "attr_2",
                        "name": "Aguada Fort",
                        "category": "sightseeing",
                        "coordinates": {"latitude": 15.4922, "longitude": 73.7736},
                    },
                ],
            }
        }

    dest_agent = _make_research_stub(
        aid="destination_activities_agent",
        name="Destination & Activities Agent",
        execution_log=execution_log,
        state_factory=_dest_factory,
    )

    class _WrappedItinerary(ItineraryAgent):
        async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
            execution_log.append(self.agent_id)
            return await super()._run(state)

    class _WrappedBudget(BudgetOptimizationAgent):
        async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
            execution_log.append(self.agent_id)
            return await super()._run(state)

    class _WrappedValidation(ValidationConsistencyAgent):
        async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
            execution_log.append(self.agent_id)
            return await super()._run(state)

    routing_adapter, weather_adapter = _build_mock_routing_and_weather()

    # Register intentionally out of sequential order to verify workflow enforces canonical order
    registry.register(FinalResponseAgent())
    registry.register(_WrappedValidation())
    registry.register(_WrappedBudget())
    registry.register(_WrappedItinerary(routing_adapter, weather_adapter))
    registry.register(dest_agent)
    registry.register(hotel_agent)
    registry.register(bus_agent)
    registry.register(train_agent)
    registry.register(flight_agent)
    return registry


def test_sequential_graph_topology_edges_and_linear_order():
    graph = build_trip_graph(mode=WorkflowMode.SEQUENTIAL)
    drawable = graph.get_graph()

    edges = {(edge.source, edge.target) for edge in drawable.edges}
    expected_chain = [
        "__start__",
        *SEQUENTIAL_WORKFLOW_ORDER,
        FINALIZE_WORKFLOW_NODE_ID,
        FINAL_RESPONSE_NODE_ID,
        "__end__",
    ]
    for src, dst in zip(expected_chain, expected_chain[1:]):
        assert (src, dst) in edges

    assert FINALIZE_WORKFLOW_NODE_ID in drawable.nodes
    assert FINAL_RESPONSE_NODE_ID in drawable.nodes


def test_sequential_workflow_executes_in_order_and_propagates_shared_state():
    execution_log: List[str] = []
    registry = _build_stubbed_sequential_registry(execution_log)

    final_state = asyncio.run(
        run_sequential_trip_graph(_sample_request(), agent_registry=registry)
    )

    assert tuple(execution_log) == OPERATIONAL_AGENT_NODE_IDS
    assert final_state["destination_research"]["notes"] == ["Reused hotel_research location."]
    assert final_state["itinerary_plan"]["generation_status"] == "completed"
    assert len(final_state["itinerary_plan"]["days"]) == 3
    assert final_state["budget_estimate"]["total_estimated"] == 5000.0
    assert final_state["validation_report"]["is_consistent"] is True
    assert final_state["validation_report"]["ready_for_final_response"] is True

    assert final_state["completed_steps"] == [
        "request_validation",
        "request_initialization",
        *OPERATIONAL_AGENT_NODE_IDS,
        FINAL_RESPONSE_NODE_ID,
    ]
    assert final_state["pending_steps"] == []
    assert final_state["agent_statuses"]["final_response_agent"]["status"] == "completed"
    assert final_state["final_response"]["booking_completed"] is False

    snapshot = TripStateSnapshot.model_validate(final_state)
    assert snapshot.validation_report is not None
    assert snapshot.final_response is not None


def test_sequential_workflow_continues_past_skipped_agents():
    execution_log: List[str] = []
    registry = _build_stubbed_sequential_registry(execution_log)

    final_state = asyncio.run(
        run_sequential_trip_graph(
            _sample_request(transport=TransportPreference.FLIGHT, include_hotels=False),
            agent_registry=registry,
        )
    )

    assert execution_log == [
        "flight_research_agent",
        "destination_activities_agent",
        "itinerary_agent",
        "budget_optimization_agent",
        "validation_consistency_agent",
    ]
    for skipped_id in ("train_research_agent", "bus_research_agent", "hotel_research_agent"):
        assert final_state["agent_statuses"][skipped_id]["status"] == "skipped"
        assert skipped_id not in final_state["completed_steps"]

    assert final_state["errors"] == []
    assert final_state["pending_steps"] == []
    assert final_state["validation_report"]["is_consistent"] is True


def test_sequential_workflow_continues_after_research_failure_and_preserves_errors():
    execution_log: List[str] = []
    registry = _build_stubbed_sequential_registry(
        execution_log,
        fail_flight=True,
        fail_hotel=True,
    )

    final_state = asyncio.run(
        run_sequential_trip_graph(_sample_request(), agent_registry=registry)
    )

    # All 8 operational agents are visited despite flight and hotel failures
    assert tuple(execution_log) == OPERATIONAL_AGENT_NODE_IDS

    # Failed agents never fabricate domain state and stay recorded as failed
    assert final_state["flight_research"] is None
    assert final_state["hotel_research"] is None
    assert final_state["agent_statuses"]["flight_research_agent"]["status"] == "failed"
    assert final_state["agent_statuses"]["hotel_research_agent"]["status"] == "failed"
    assert "flight_research_agent" not in final_state["completed_steps"]
    assert "hotel_research_agent" not in final_state["completed_steps"]

    # Downstream agents still execute on available data
    assert final_state["train_research"]["origin_station"] == "NDLS"
    assert final_state["destination_research"]["search_status"] == "completed"
    assert final_state["itinerary_plan"]["generation_status"] == "completed"
    assert final_state["budget_estimate"]["total_estimated"] == 5000.0

    # Errors are redacted and validation reports hotel failure without crashing
    assert len(final_state["errors"]) == 2
    serialized_errors = str(final_state["errors"]) + str(final_state["agent_statuses"])
    assert "secret_flight_token" not in serialized_errors
    assert "secret_hotel_token" not in serialized_errors
    assert final_state["validation_report"]["overall_status"] == "invalid"
    assert final_state["validation_report"]["is_consistent"] is False


def test_initialize_only_mode_and_api_routes_remain_backward_compatible():
    init_graph = build_trip_graph(mode=WorkflowMode.INITIALIZE_ONLY)
    init_edges = {(e.source, e.target) for e in init_graph.get_graph().edges}
    assert ("__start__", INITIALIZE_REQUEST_NODE_ID) in init_edges
    assert (INITIALIZE_REQUEST_NODE_ID, "__end__") in init_edges
    assert (INITIALIZE_REQUEST_NODE_ID, "flight_research_agent") not in init_edges

    req = _sample_request()
    state = run_initial_trip_graph(req)
    assert state["status"] == "initialized"
    assert state["next_route"] == "phase_1_complete"
    assert state["agent_statuses"]["flight_research_agent"]["status"] == "pending"
    assert state["flight_research"] is None

    execution_log: List[str] = []
    registry = _build_stubbed_sequential_registry(execution_log)
    app.dependency_overrides[get_workflow_registry] = lambda: registry
    try:
        client = TestClient(app)
        post_res = client.post(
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
        assert post_res.status_code == 201
        body = post_res.json()
        assert body["phase"] in ("phase_5_completed", "phase_5_completed_with_warnings")
        assert body["final_response"] is not None
        fetch_res = client.get(f"/api/trips/{body['request_id']}")
        assert fetch_res.status_code == 200
    finally:
        app.dependency_overrides.clear()

