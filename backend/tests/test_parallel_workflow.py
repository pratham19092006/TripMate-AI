import asyncio
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional

import httpx

from app.agents import (
    BudgetOptimizationAgent,
    FinalResponseAgent,
    ItineraryAgent,
    ValidationConsistencyAgent,
)
from app.agents.base import AgentExecutionError, BaseAgent
from app.agents.registry import AgentRegistry
from app.graph import (
    FINALIZE_WORKFLOW_NODE_ID,
    FINAL_RESPONSE_NODE_ID,
    INITIALIZE_REQUEST_NODE_ID,
    OPERATIONAL_AGENT_NODE_IDS,
    PARALLEL_RESEARCH_NODE_IDS,
    POST_RESEARCH_SEQUENCE_NODE_IDS,
    TripStateSnapshot,
    WorkflowMode,
    build_trip_graph,
    run_initial_trip_graph,
    run_parallel_trip_graph,
    run_sequential_trip_graph,
)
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
    reg = create_default_registry(env_override={"HEIGIT_API_KEY": "heigit_dummy_parallel"})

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

    return (
        get_routing_adapter("heigit", registry=reg, transport=httpx.MockTransport(routing_handler)),
        get_weather_adapter("open_meteo", registry=reg, transport=httpx.MockTransport(weather_handler)),
    )


def _build_parallel_test_registry(
    events: List[str],
    *,
    barrier: Optional[asyncio.Barrier] = None,
    concurrency_tracker: Optional[Dict[str, int]] = None,
    fail_flight: bool = False,
    fail_hotel: bool = False,
) -> AgentRegistry:
    registry = AgentRegistry()
    dep_iso = (date.today() + timedelta(days=10)).isoformat()

    def _enter_parallel():
        if concurrency_tracker is not None:
            concurrency_tracker["active"] += 1
            concurrency_tracker["peak"] = max(
                concurrency_tracker["peak"], concurrency_tracker["active"]
            )

    def _exit_parallel():
        if concurrency_tracker is not None:
            concurrency_tracker["active"] -= 1

    def _make_parallel_agent(
        aid: str,
        name: str,
        state_factory,
        *,
        skip_fn=None,
        fail_exc: Optional[Exception] = None,
    ) -> BaseAgent:
        class _ParallelStub(BaseAgent):
            agent_id = aid
            display_name = name
            description = f"Parallel stub for {aid}"
            implemented = True
            required_state_fields = ("request_id",)

            def should_skip(self, state: Mapping[str, Any]) -> Optional[str]:
                return skip_fn(state) if skip_fn else None

            async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
                _enter_parallel()
                events.append(f"start:{self.agent_id}")
                try:
                    if barrier is not None:
                        await asyncio.wait_for(barrier.wait(), timeout=2.0)
                    else:
                        await asyncio.sleep(0.01)
                    if fail_exc is not None:
                        raise fail_exc
                    return state_factory(state)
                finally:
                    events.append(f"end:{self.agent_id}")
                    _exit_parallel()

        return _ParallelStub()

    registry.register(
        _make_parallel_agent(
            "flight_research_agent",
            "Flight Research Agent",
            lambda s: {
                "flight_research": {
                    "search_status": "completed",
                    "primary_provider": "serpapi",
                    "origin_iata": "DEL",
                    "destination_iata": "GOI",
                    "searched_at": _fresh_ts(),
                    "warnings": ["Flight advisory note."],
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
            fail_exc=(
                AgentExecutionError("SerpApi failed with api_key=flight_secret_123")
                if fail_flight
                else None
            ),
        )
    )
    registry.register(
        _make_parallel_agent(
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
                    "warnings": ["Train advisory note."],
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
        _make_parallel_agent(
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
                    "warnings": ["Bus advisory note."],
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
        _make_parallel_agent(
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
                    "warnings": ["Hotel discovery note."],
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
            fail_exc=(
                RuntimeError("Geoapify error token=hotel_secret_456") if fail_hotel else None
            ),
        )
    )

    class _DestStub(BaseAgent):
        agent_id = "destination_activities_agent"
        display_name = "Destination & Activities Agent"
        description = "Destination activities stub checking hotel barrier."
        implemented = True
        required_state_fields = ("request_id",)

        async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
            events.append(f"start:{self.agent_id}")
            seen_hotel = state.get("hotel_research")
            seen_flight = state.get("flight_research")
            notes = []
            if isinstance(seen_hotel, Mapping) and seen_hotel.get("search_location"):
                notes.append("saw_hotel_coords")
            if isinstance(seen_flight, Mapping):
                notes.append("saw_flight_research")
            events.append(f"end:{self.agent_id}")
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

    class _WrappedItinerary(ItineraryAgent):
        async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
            events.append(f"start:{self.agent_id}")
            res = await super()._run(state)
            events.append(f"end:{self.agent_id}")
            return res

    class _WrappedBudget(BudgetOptimizationAgent):
        async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
            events.append(f"start:{self.agent_id}")
            res = await super()._run(state)
            events.append(f"end:{self.agent_id}")
            return res

    class _WrappedValidation(ValidationConsistencyAgent):
        async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
            events.append(f"start:{self.agent_id}")
            res = await super()._run(state)
            events.append(f"end:{self.agent_id}")
            return res

    routing_adapter, weather_adapter = _build_mock_routing_and_weather()
    registry.register(_DestStub())
    registry.register(_WrappedItinerary(routing_adapter, weather_adapter))
    registry.register(_WrappedBudget())
    registry.register(_WrappedValidation())
    registry.register(FinalResponseAgent())
    return registry


def test_parallel_graph_topology_fan_out_and_fan_in():
    graph = build_trip_graph(mode=WorkflowMode.PARALLEL)
    drawable = graph.get_graph()
    edges = {(edge.source, edge.target) for edge in drawable.edges}

    assert ("__start__", INITIALIZE_REQUEST_NODE_ID) in edges
    for pid in PARALLEL_RESEARCH_NODE_IDS:
        assert (INITIALIZE_REQUEST_NODE_ID, pid) in edges
        assert (pid, "destination_activities_agent") in edges

    downstream_chain = [
        *POST_RESEARCH_SEQUENCE_NODE_IDS,
        FINALIZE_WORKFLOW_NODE_ID,
        FINAL_RESPONSE_NODE_ID,
        "__end__",
    ]
    for src, dst in zip(downstream_chain, downstream_chain[1:]):
        assert (src, dst) in edges

    assert FINALIZE_WORKFLOW_NODE_ID in drawable.nodes
    assert FINAL_RESPONSE_NODE_ID in drawable.nodes


def test_parallel_research_executes_concurrently_merges_safely_and_runs_downstream_in_order():
    events: List[str] = []
    # A 4-party Barrier proves all 4 branches run concurrently in the same superstep
    barrier = asyncio.Barrier(4)
    tracker = {"active": 0, "peak": 0}
    registry = _build_parallel_test_registry(
        events,
        barrier=barrier,
        concurrency_tracker=tracker,
    )

    final_state = asyncio.run(
        run_parallel_trip_graph(_sample_request(), agent_registry=registry)
    )

    # Proof of concurrency across all 4 research agents
    assert tracker["peak"] == 4
    assert tracker["active"] == 0

    # Destination activities waited for all 4 parallel branches to end
    dest_start_idx = events.index("start:destination_activities_agent")
    for pid in PARALLEL_RESEARCH_NODE_IDS:
        assert events.index(f"end:{pid}") < dest_start_idx

    # Downstream stage sequence strictly preserved after destination activities
    assert events.index("end:destination_activities_agent") < events.index("start:itinerary_agent")
    assert events.index("end:itinerary_agent") < events.index("start:budget_optimization_agent")
    assert events.index("end:budget_optimization_agent") < events.index(
        "start:validation_consistency_agent"
    )

    # All 4 parallel research updates and destination coordinate reuse merged cleanly
    assert final_state["flight_research"]["origin_iata"] == "DEL"
    assert final_state["train_research"]["origin_station"] == "NDLS"
    assert final_state["bus_research"]["destination"] == "Goa"
    assert final_state["hotel_research"]["search_location"]["latitude"] == 15.4909
    assert final_state["destination_research"]["notes"] == [
        "saw_hotel_coords",
        "saw_flight_research",
    ]
    assert final_state["itinerary_plan"]["generation_status"] == "completed"
    assert final_state["budget_estimate"]["total_estimated"] == 5000.0
    assert final_state["validation_report"]["is_consistent"] is True

    # Zero lost execution records, warnings, or completed steps across parallel branches
    for aid in (*OPERATIONAL_AGENT_NODE_IDS, FINAL_RESPONSE_NODE_ID):
        assert final_state["agent_statuses"][aid]["status"] == "completed"
        assert aid in final_state["completed_steps"]
    assert final_state["final_response"]["booking_completed"] is False
    assert final_state["pending_steps"] == []

    for expected_warn in (
        "[flight_research_agent] Flight advisory note.",
        "[train_research_agent] Train advisory note.",
        "[bus_research_agent] Bus advisory note.",
        "[hotel_research_agent] Hotel discovery note.",
    ):
        assert expected_warn in final_state["warnings"]

    snapshot = TripStateSnapshot.model_validate(final_state)
    assert snapshot.validation_report is not None


def test_parallel_workflow_handles_skipped_branches_and_continues():
    events: List[str] = []
    registry = _build_parallel_test_registry(events)

    final_state = asyncio.run(
        run_parallel_trip_graph(
            _sample_request(transport=TransportPreference.FLIGHT, include_hotels=False),
            agent_registry=registry,
        )
    )

    assert final_state["agent_statuses"]["flight_research_agent"]["status"] == "completed"
    for skipped_id in ("train_research_agent", "bus_research_agent", "hotel_research_agent"):
        assert final_state["agent_statuses"][skipped_id]["status"] == "skipped"
        assert skipped_id not in final_state["completed_steps"]

    assert final_state["hotel_research"] is None
    assert final_state["destination_research"]["notes"] == ["saw_flight_research"]
    assert final_state["itinerary_plan"]["generation_status"] == "completed"
    assert final_state["budget_estimate"]["total_estimated"] == 12000.0
    assert final_state["validation_report"]["is_consistent"] is True
    assert final_state["errors"] == []
    assert final_state["pending_steps"] == []


def test_parallel_workflow_isolates_failed_branches_without_blocking_siblings():
    events: List[str] = []
    barrier = asyncio.Barrier(4)
    registry = _build_parallel_test_registry(
        events,
        barrier=barrier,
        fail_flight=True,
        fail_hotel=True,
    )

    final_state = asyncio.run(
        run_parallel_trip_graph(_sample_request(), agent_registry=registry)
    )

    # All 4 parallel branches ran concurrently and completed/failed without cancelling others
    assert final_state["flight_research"] is None
    assert final_state["hotel_research"] is None
    assert final_state["agent_statuses"]["flight_research_agent"]["status"] == "failed"
    assert final_state["agent_statuses"]["hotel_research_agent"]["status"] == "failed"
    assert final_state["agent_statuses"]["train_research_agent"]["status"] == "completed"
    assert final_state["agent_statuses"]["bus_research_agent"]["status"] == "completed"

    # Both concurrent errors retained and secrets redacted
    assert len(final_state["errors"]) == 2
    error_agents = {e["agent_id"] for e in final_state["errors"]}
    assert error_agents == {"flight_research_agent", "hotel_research_agent"}
    serialized = str(final_state["errors"]) + str(final_state["agent_statuses"])
    assert "flight_secret_123" not in serialized
    assert "hotel_secret_456" not in serialized

    # Surviving parallel warnings and downstream agents still completed
    assert "[train_research_agent] Train advisory note." in final_state["warnings"]
    assert "[bus_research_agent] Bus advisory note." in final_state["warnings"]
    assert final_state["itinerary_plan"]["generation_status"] == "completed"
    assert final_state["budget_estimate"]["total_estimated"] == 5000.0
    assert final_state["validation_report"]["overall_status"] == "invalid"


def test_sequential_and_initialize_only_modes_remain_operational():
    init_state = run_initial_trip_graph(_sample_request())
    assert init_state["status"] == "initialized"
    assert init_state["next_route"] == "phase_1_complete"
    assert init_state["flight_research"] is None

    events: List[str] = []
    seq_registry = _build_parallel_test_registry(events)
    seq_state = asyncio.run(
        run_sequential_trip_graph(_sample_request(), agent_registry=seq_registry)
    )
    started = [e.split(":", 1)[1] for e in events if e.startswith("start:")]
    assert tuple(started) == OPERATIONAL_AGENT_NODE_IDS
    assert seq_state["validation_report"]["is_consistent"] is True

