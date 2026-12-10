import asyncio
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional

import httpx
from fastapi.testclient import TestClient

from app.agents import (
    AgentStatus,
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
    TripStateSnapshot,
    WorkflowMode,
    build_trip_graph,
    run_initial_trip_graph,
    run_parallel_trip_graph,
    run_sequential_trip_graph,
)
from app.main import app
from app.schemas.final_response import FinalTripResponse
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
    reg = create_default_registry(env_override={"HEIGIT_API_KEY": "heigit_dummy_e2e"})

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


def _build_e2e_registry(
    *,
    parallel_barrier: Optional[asyncio.Barrier] = None,
    fail_agents: Optional[Dict[str, Exception]] = None,
    zero_warning_budget: bool = False,
) -> AgentRegistry:
    registry = AgentRegistry()
    dep_iso = (date.today() + timedelta(days=10)).isoformat()
    failures = fail_agents or {}

    def _stub(aid: str, name: str, factory, *, skip_fn=None, barriered=False) -> BaseAgent:
        class _AgentStub(BaseAgent):
            agent_id = aid
            display_name = name
            description = f"E2E stub for {aid}"
            implemented = True
            required_state_fields = ("request_id",)

            def should_skip(self, state: Mapping[str, Any]) -> Optional[str]:
                return skip_fn(state) if skip_fn else None

            async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
                if barriered and parallel_barrier is not None:
                    await asyncio.wait_for(parallel_barrier.wait(), timeout=2.0)
                if self.agent_id in failures:
                    raise failures[self.agent_id]
                return factory(state)

        return _AgentStub()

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
                            "booking_url": "https://flights.example.com/del-goi",
                            "segments": [
                                {
                                    "carrier": "AI",
                                    "flight_number": "AI-881",
                                    "origin_iata": "DEL",
                                    "destination_iata": "GOI",
                                    "departure_time": f"{s['departure_date']}T08:00:00+05:30",
                                    "arrival_time": f"{s['departure_date']}T10:30:00+05:30",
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
            barriered=True,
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
            barriered=True,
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
                    "transit_routes": [
                        {
                            "provider_id": "transitland",
                            "onestop_id": "r-gtfs-1",
                            "route_id": "r-gtfs-1",
                            "short_name": "KTC-1",
                            "long_name": "Panaji - Calangute Shuttle",
                            "operator_name": "Kadamba Transport",
                        }
                    ],
                }
            },
            skip_fn=lambda s: (
                "Skipped by transport preference."
                if s.get("transport_preference") not in ("any", "bus")
                else None
            ),
            barriered=True,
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
                            "website": "https://palmresort.example.com",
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
            barriered=True,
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
                            "website": "https://goabeach.example.com",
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
            },
        )
    )

    routing_adapter, weather_adapter = _mock_routing_and_weather()

    class _WrappedItinerary(ItineraryAgent):
        async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
            if self.agent_id in failures:
                raise failures[self.agent_id]
            return await super()._run(state)

    class _CleanBudget(BaseAgent):
        agent_id = "budget_optimization_agent"
        display_name = "Budget Agent"
        description = "Clean zero-warning budget stub."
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
    registry.register(_CleanBudget() if zero_warning_budget else BudgetOptimizationAgent())
    registry.register(ValidationConsistencyAgent())
    registry.register(FinalResponseAgent())
    return registry


def test_e2e_sequential_workflow_with_final_response_and_truthful_links():
    registry = _build_e2e_registry()
    final_state = asyncio.run(
        run_sequential_trip_graph(_sample_request(), agent_registry=registry)
    )

    assert final_state["status"] == "completed_with_warnings"
    assert final_state["agent_statuses"]["final_response_agent"]["status"] == "completed"
    assert FINAL_RESPONSE_NODE_ID in final_state["completed_steps"]

    resp = FinalTripResponse.model_validate(final_state["final_response"])
    assert resp.workflow_status == "completed_with_warnings"
    assert resp.booking_completed is False
    assert resp.trip_summary.source == "Delhi (DEL)"
    assert resp.trip_summary.destination == "Goa (GOI)"

    # Transport preserves live flights/trains vs Transitland static reference
    assert resp.transport.alternatives_count == 3
    public_transit = [o for o in resp.transport.options if o.mode == "public_transit"]
    assert len(public_transit) == 1
    assert public_transit[0].data_kind == "static_reference"
    assert public_transit[0].price is None

    # Geoapify hotel stays non-bookable without live pricing
    assert resp.hotels.supports_live_pricing is False
    assert resp.hotels.accommodations[0].is_bookable is False
    assert resp.hotels.accommodations[0].price_available is False

    # External links captured without claiming booking completion
    link_urls = {lnk.url for lnk in resp.external_links}
    assert "https://flights.example.com/del-goi" in link_urls
    assert "https://palmresort.example.com" in link_urls
    assert all(not lnk.is_booking_completed for lnk in resp.external_links)

    # Original research and validation preserved
    assert final_state["flight_research"]["origin_iata"] == "DEL"
    assert final_state["validation_report"]["ready_for_final_response"] is True
    TripStateSnapshot.model_validate(final_state)


def test_e2e_parallel_workflow_with_final_response_clean_completed():
    barrier = asyncio.Barrier(4)
    registry = _build_e2e_registry(parallel_barrier=barrier, zero_warning_budget=True)
    final_state = asyncio.run(
        run_parallel_trip_graph(_sample_request(), agent_registry=registry)
    )

    resp = FinalTripResponse.model_validate(final_state["final_response"])
    assert final_state["status"] == "completed"
    assert resp.workflow_status == "completed"
    assert resp.validation_status == "valid"
    assert resp.is_consistent is True
    assert resp.itinerary.status == "available"
    assert len(resp.itinerary.days) == 3
    assert resp.budget.status == "available"
    assert resp.budget.total_estimated == 5000.0
    TripStateSnapshot.model_validate(final_state)


def test_e2e_partial_response_after_optional_failures_and_secret_redaction():
    barrier = asyncio.Barrier(4)
    registry = _build_e2e_registry(
        parallel_barrier=barrier,
        fail_agents={
            "flight_research_agent": AgentExecutionError(
                "SerpApi failed api_key=flight_top_secret_99"
            ),
            "hotel_research_agent": RuntimeError("Geoapify error Bearer hotel_secret_88"),
        },
    )
    final_state = asyncio.run(
        run_parallel_trip_graph(_sample_request(), agent_registry=registry)
    )

    resp = FinalTripResponse.model_validate(final_state["final_response"])
    assert final_state["status"] == "completed_with_warnings"
    assert resp.workflow_status == "completed_with_warnings"
    assert resp.transport.flights_status == "failed"
    assert resp.transport.trains_status == "available"
    assert resp.hotels.status == "failed"
    assert resp.hotels.accommodations == []
    assert resp.budget.total_estimated == 5000.0

    unavail_map = {u.section: u for u in resp.unavailable_sections}
    assert unavail_map["flights"].status == "failed"
    assert unavail_map["hotels"].status == "failed"

    serialized = str(final_state["final_response"])
    assert "flight_top_secret_99" not in serialized
    assert "hotel_secret_88" not in serialized


def test_e2e_missing_destination_research_produces_ai_suggested_itinerary_truthfully():
    registry = _build_e2e_registry(
        fail_agents={
            "destination_activities_agent": AgentExecutionError(
                "Geoapify outage token=dest_secret_11"
            )
        }
    )
    final_state = asyncio.run(
        run_sequential_trip_graph(
            _sample_request(transport=TransportPreference.FLIGHT, include_hotels=False),
            agent_registry=registry,
        )
    )

    # destination_activities failed, yet itinerary generated clearly labeled general AI suggestions without fabricating place_ids
    assert final_state["destination_research"] is None
    assert final_state["agent_statuses"]["destination_activities_agent"]["status"] == "failed"
    assert final_state["itinerary_plan"]["generation_status"] == "completed"
    assert len(final_state["itinerary_plan"]["days"]) == 3
    for day in final_state["itinerary_plan"]["days"]:
        for item in day["items"]:
            assert item["source_place_id"] is None
            assert item["source_provider"] is None
            assert item["is_confirmed"] is False
    assert final_state["agent_statuses"]["itinerary_agent"]["status"] == "completed"
    assert final_state["agent_statuses"]["budget_optimization_agent"]["status"] == "completed"
    assert final_state["agent_statuses"]["validation_consistency_agent"]["status"] == "completed"
    assert final_state["status"] == "completed_with_warnings"

    resp = FinalTripResponse.model_validate(final_state["final_response"])
    assert resp.destination_activities.status == "failed"
    assert resp.destination_activities.activities == []
    assert resp.itinerary.status == "available"
    assert len(resp.itinerary.days) == 3
    assert resp.transport.alternatives_count == 1
    assert "dest_secret_11" not in str(resp.model_dump())

    # Standalone ItineraryAgent also produces AI-suggested itinerary even when destination_research is missing
    standalone_state = run_initial_trip_graph(_sample_request())
    standalone_out = asyncio.run(ItineraryAgent().execute(standalone_state))
    assert standalone_out.status == AgentStatus.COMPLETED
    assert len(standalone_out.state_updates["itinerary_plan"]["days"]) == 3


def test_e2e_critical_failure_still_generates_truthful_failure_summary():
    registry = _build_e2e_registry(
        fail_agents={
            "itinerary_agent": RuntimeError("Itinerary critical failure api_key=crit_secret_55")
        }
    )
    final_state = asyncio.run(
        run_parallel_trip_graph(
            _sample_request(transport=TransportPreference.FLIGHT, include_hotels=False),
            agent_registry=registry,
        )
    )

    # Critical failure short-circuited budget & validation yet STILL ran finalize_workflow -> final_response
    assert final_state["status"] == "failed"
    assert final_state["next_route"] == "workflow_failed"
    assert final_state["agent_statuses"]["budget_optimization_agent"]["status"] == "pending"
    assert final_state["agent_statuses"]["validation_consistency_agent"]["status"] == "pending"
    assert final_state["agent_statuses"]["final_response_agent"]["status"] == "completed"

    resp = FinalTripResponse.model_validate(final_state["final_response"])
    assert resp.workflow_status == "failed"
    assert resp.itinerary.status == "failed"
    assert resp.budget.status == "unavailable"
    assert resp.transport.alternatives_count == 1
    assert resp.booking_completed is False
    assert "crit_secret_55" not in str(resp.model_dump())


def test_final_response_preserves_init_only_and_api_routes_and_conditional_topology():
    # Topology ends finalize_workflow -> final_response_agent -> __end__
    for mode in (WorkflowMode.SEQUENTIAL, WorkflowMode.PARALLEL):
        drawable = build_trip_graph(mode=mode).get_graph()
        edges = {(e.source, e.target) for e in drawable.edges}
        assert (FINALIZE_WORKFLOW_NODE_ID, FINAL_RESPONSE_NODE_ID) in edges
        assert (FINAL_RESPONSE_NODE_ID, "__end__") in edges

    # Initialization-only graph & HTTP endpoints remain unchanged
    req = _sample_request()
    init_state = run_initial_trip_graph(req)
    assert init_state["status"] == "initialized"
    assert init_state["final_response"] is None

    app.dependency_overrides[get_workflow_registry] = lambda: _build_e2e_registry()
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
        rid = res.json()["request_id"]
        assert client.get(f"/api/trips/{rid}").status_code == 200
    finally:
        app.dependency_overrides.clear()


def test_transport_options_rank_available_first_and_push_unavailable_last():
    req = _sample_request(transport=TransportPreference.ANY, include_hotels=False)
    state = run_initial_trip_graph(req)
    dep_iso = req.departure_date.isoformat()
    ret_iso = req.return_date.isoformat() if req.return_date else dep_iso

    state["flight_research"] = {
        "search_status": "completed",
        "primary_provider": "serpapi",
        "origin_iata": "DEL",
        "destination_iata": "GOI",
        "return_date": ret_iso,
        "offers": [
            {
                "provider_id": "serpapi",
                "total_price": 7800.0,
                "currency": "INR",
                "segments": [{"carrier_name": "IndiGo", "flight_number": "6E-101", "origin_iata": "DEL", "destination_iata": "GOI"}],
            }
        ],
        "return_offers": [
            {
                "provider_id": "serpapi",
                "total_price": 7400.0,
                "currency": "INR",
                "segments": [{"carrier_name": "Akasa", "flight_number": "QP-202", "origin_iata": "GOI", "destination_iata": "DEL"}],
            }
        ],
        "schedules": [
            {
                "provider_id": "aviationstack",
                "flight_number": "6E-999",
                "origin_iata": "GOI",
                "destination_iata": "DEL",
            }
        ],
    }
    state["train_research"] = {
        "search_status": "completed",
        "primary_provider": "railcore",
        "origin_station": "NDLS",
        "destination_station": "MAO",
        "journey_date": dep_iso,
        "return_journey_date": ret_iso,
        "schedules": [
            {"provider_id": "railcore", "train_number": "12001", "train_name": "Full Exp"},
            {"provider_id": "railcore", "train_number": "12432", "train_name": "Waitlist Exp"},
            {"provider_id": "railcore", "train_number": "12951", "train_name": "Confirmed Rajdhani"},
            {"provider_id": "railcore", "train_number": "12999", "train_name": "Unpriced Special"},
        ],
        "availability": [
            {"provider_id": "railcore", "train_number": "12001", "travel_class": "SL", "status": "NOT AVAILABLE", "availability_text": "NOT AVAILABLE"},
            {"provider_id": "railcore", "train_number": "12432", "travel_class": "3A", "status": "WL 12", "availability_text": "WL 12"},
            {"provider_id": "railcore", "train_number": "12951", "travel_class": "3A", "status": "AVAILABLE", "availability_text": "AVAILABLE-0015"},
        ],
        "fares": [
            {"provider_id": "railcore", "train_number": "12001", "travel_class": "SL", "total_fare": 450.0, "currency": "INR"},
            {"provider_id": "railcore", "train_number": "12432", "travel_class": "3A", "total_fare": 900.0, "currency": "INR"},
            {"provider_id": "railcore", "train_number": "12951", "travel_class": "3A", "total_fare": 1450.0, "currency": "INR"},
        ],
    }

    out = asyncio.run(FinalResponseAgent().execute(state))
    assert out.status == AgentStatus.COMPLETED
    opts = out.state_updates["final_response"]["transport"]["options"]
    titles = [o["title"] for o in opts]

    # Confirmed available train (12951, ₹1450) beats WL (12432, ₹900) and NOT AVAILABLE (12001, ₹450)
    assert titles.index("Train 12951 Confirmed Rajdhani") < titles.index("Train 12432 Waitlist Exp")
    assert titles.index("Train 12432 Waitlist Exp") < titles.index("Train 12001 Full Exp")
    # Unpriced options ("Unavailable" fare: 12999 and schedule 6E-999) come strictly AFTER all priced options
    assert titles.index("Train 12001 Full Exp") < titles.index("Train 12999 Unpriced Special")
    assert titles.index("Train 12001 Full Exp") < titles.index("Schedule 6E-999")
