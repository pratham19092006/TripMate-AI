import asyncio
from datetime import date, timedelta

import httpx

from app.agents import AgentStatus, BusResearchAgent, get_agent_registry
from app.graph.state import TripStateSnapshot
from app.graph.workflow import run_initial_trip_graph
from app.schemas.trip import (
    CurrencyCode,
    TransportPreference,
    TravelPlanRequest,
    TravelPreference,
)
from app.services.providers import create_default_registry


def _bus_secrets_registry():
    return create_default_registry(
        env_override={
            "REDBUS_API_KEY": "apify_api_shared_secret",
            "APIFY_API_TOKEN": "apify_api_dummy_bus_secret",
            "TRANSITLAND_API_KEY": "tl_dummy_bus_secret",
        }
    )


def _base_state(
    *,
    source: str = "Delhi (DEL)",
    destination: str = "Jaipur (JAI)",
    transport: TransportPreference = TransportPreference.ANY,
    with_coords: bool = True,
):
    dep = date.today() + timedelta(days=8)
    ret = dep + timedelta(days=3)
    req = TravelPlanRequest(
        source=source,
        destination=destination,
        departure_date=dep,
        return_date=ret,
        travelers=2,
        total_budget=25000,
        currency=CurrencyCode.INR,
        travel_preferences=[TravelPreference.HERITAGE],
        transport_preference=transport,
        include_hotel_recommendations=True,
    )
    state = run_initial_trip_graph(req)
    if with_coords:
        state["destination_lat"] = 26.9124
        state["destination_lon"] = 75.7873
    return state


def test_bus_agent_registered_as_operational_in_default_registry():
    agent = get_agent_registry().get("bus_research_agent")
    assert isinstance(agent, BusResearchAgent)
    assert agent.implemented is True


def test_bus_research_apify_actor_and_transitland_separation_mocked():
    reg = _bus_secrets_registry()

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        path = request.url.path

        if host == "api.apify.com":
            assert "/acts/rl1987~redbus-api-scraper/run-sync-get-dataset-items" in path
            return httpx.Response(
                200,
                json=[
                    {
                        "tripId": "bus_901",
                        "operator": "RSRTC Volvo",
                        "rating": 4.4,
                        "busType": "AC Volvo Seater",
                        "source": "Delhi",
                        "destination": "Jaipur",
                        "departureTime": "2026-12-20T07:00:00",
                        "arrivalTime": "2026-12-20T12:30:00",
                        "duration": "5h 30m",
                        "fare": 750,
                        "currency": "INR",
                        "seatsAvailable": 18,
                        "boardingPoints": [{"location": "Bikaner House", "time": "07:00"}],
                        "droppingPoints": [{"location": "Sindhi Camp", "time": "12:30"}],
                    }
                ],
            )

        if host == "transit.land":
            if path == "/api/v2/rest/agencies":
                return httpx.Response(
                    200,
                    json={"agencies": [{"onestop_id": "o-jctsl", "agency_name": "JCTSL Jaipur"}]},
                )
            if path == "/api/v2/rest/routes":
                return httpx.Response(
                    200,
                    json={
                        "routes": [
                            {
                                "onestop_id": "r-jctsl-ac1",
                                "route_short_name": "AC1",
                                "route_long_name": "Sanganer - Kukas",
                                "route_type": 3,
                            }
                        ]
                    },
                )
            if path == "/api/v2/rest/stops":
                return httpx.Response(
                    200,
                    json={
                        "stops": [
                            {
                                "onestop_id": "s-jaipur-sindhi",
                                "stop_name": "Sindhi Camp Bus Stand",
                                "geometry": {"type": "Point", "coordinates": [75.79, 26.92]},
                                "routes_serving_stop": [{"route_onestop_id": "r-jctsl-ac1"}],
                            }
                        ]
                    },
                )
            if path == "/api/v2/rest/stops/s-jaipur-sindhi/departures":
                return httpx.Response(
                    200,
                    json={
                        "stops": [
                            {
                                "onestop_id": "s-jaipur-sindhi",
                                "departures": [
                                    {
                                        "departure": {"scheduled": "13:00:00", "delay": 0},
                                        "trip": {"route": {"onestop_id": "r-jctsl-ac1", "route_short_name": "AC1"}},
                                    }
                                ],
                            }
                        ]
                    },
                )
        return httpx.Response(404)

    agent = BusResearchAgent(
        provider_registry=reg,
        transport=httpx.MockTransport(handler),
        apify_actor_id="rl1987~redbus-api-scraper",
    )
    state = _base_state()
    out = asyncio.run(agent.execute(state))

    assert out.status == AgentStatus.COMPLETED
    br = out.state_updates["bus_research"]
    assert br["search_status"] == "completed"
    assert br["origin"] == "Delhi"
    assert br["destination"] == "Jaipur"
    assert br["primary_provider"] == "apify"
    assert br["providers_queried"] == ["apify", "transitland"]

    # Commercial bus inventory kept distinct from GTFS public transit
    assert len(br["intercity_trips"]) == 1
    trip = br["intercity_trips"][0]
    assert trip["operator"]["operator_name"] == "RSRTC Volvo"
    assert trip["schedule"]["boarding_points"][0]["location"] == "Bikaner House"
    assert trip["availability"]["seats_available"] == 18
    assert trip["fare"]["fare_amount"] == 750.0
    assert trip["retrieved_at"] is not None

    assert len(br["transit_operators"]) == 1
    assert len(br["transit_routes"]) == 1
    assert len(br["transit_stops"]) == 1
    assert len(br["transit_departures"]) == 1

    # redBus closed-partner limitation explicitly reported
    assert any("redBus" in w for w in br["warnings"])

    snapshot = TripStateSnapshot.model_validate({**state, **out.state_updates})
    assert snapshot.bus_research is not None

    serialized = out.model_dump_json()
    for secret in ("apify_api_dummy_bus_secret", "tl_dummy_bus_secret", "apify_api_shared_secret"):
        assert secret not in serialized


def test_apify_without_actor_id_does_not_execute_and_uses_transitland_only():
    reg = _bus_secrets_registry()
    called_hosts = []

    def handler(request: httpx.Request) -> httpx.Response:
        called_hosts.append(request.url.host)
        assert request.url.host == "transit.land"
        return httpx.Response(
            200,
            json={"agencies": [{"onestop_id": "o-jctsl", "agency_name": "JCTSL"}]},
        )

    # No apify_actor_id and no destination coordinates
    agent = BusResearchAgent(provider_registry=reg, transport=httpx.MockTransport(handler))
    out = asyncio.run(agent.execute(_base_state(with_coords=False)))

    assert out.status == AgentStatus.COMPLETED
    br = out.state_updates["bus_research"]
    assert br["intercity_trips"] == []
    assert len(br["transit_operators"]) == 1
    assert "api.apify.com" not in called_hosts
    assert any("actor_id" in w for w in br["warnings"])


def test_partial_failure_when_apify_fails_and_transitland_succeeds():
    reg = _bus_secrets_registry()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.apify.com":
            return httpx.Response(429, headers={"retry-after": "15"})
        if request.url.host == "transit.land":
            return httpx.Response(
                200,
                json={"agencies": [{"onestop_id": "o-jctsl", "agency_name": "JCTSL"}]},
            )
        return httpx.Response(404)

    agent = BusResearchAgent(
        provider_registry=reg,
        transport=httpx.MockTransport(handler),
        apify_actor_id="rl1987~redbus-api-scraper",
    )
    out = asyncio.run(agent.execute(_base_state(with_coords=False)))

    assert out.status == AgentStatus.COMPLETED
    br = out.state_updates["bus_research"]
    assert br["search_status"] == "partial_failure"
    assert br["intercity_trips"] == []
    assert len(br["transit_operators"]) == 1
    assert br["provider_errors"][0]["provider_id"] == "apify"
    assert br["provider_errors"][0]["category"] == "rate_limit"


def test_bus_agent_skip_validation_and_all_fail():
    agent = BusResearchAgent(provider_registry=_bus_secrets_registry())

    # Skipped when transport_preference is flight
    skip_out = asyncio.run(agent.execute(_base_state(transport=TransportPreference.FLIGHT)))
    assert skip_out.status == AgentStatus.SKIPPED
    assert skip_out.state_updates == {}

    # Same origin/destination city -> FAILED
    bad_city_out = asyncio.run(agent.execute(_base_state(source="Delhi (DEL)", destination="Delhi")))
    assert bad_city_out.status == AgentStatus.FAILED

    # Empty provider registry -> FAILED
    empty_agent = BusResearchAgent(provider_registry=create_default_registry(env_override={}))
    empty_out = asyncio.run(empty_agent.execute(_base_state()))
    assert empty_out.status == AgentStatus.FAILED
    assert empty_out.state_updates["bus_research"]["search_status"] == "failed"

    # All queried providers fail -> FAILED
    def timeout_handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout")

    to_agent = BusResearchAgent(
        provider_registry=_bus_secrets_registry(),
        transport=httpx.MockTransport(timeout_handler),
        apify_actor_id="rl1987~redbus-api-scraper",
    )
    to_out = asyncio.run(to_agent.execute(_base_state()))
    assert to_out.status == AgentStatus.FAILED
    assert to_out.state_updates["bus_research"]["search_status"] == "failed"
    assert len(to_out.state_updates["bus_research"]["provider_errors"]) == 2


def test_bus_agent_reads_apify_actor_id_from_env(monkeypatch):
    monkeypatch.setenv("APIFY_BUS_ACTOR_ID", "env-actor~bus")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.apify.com" and "/acts/env-actor~bus/" in request.url.path:
            return httpx.Response(
                200,
                json=[
                    {
                        "tripId": "b1",
                        "operator": "EnvBus",
                        "origin": "Delhi",
                        "destination": "Goa",
                        "departureTime": "20:00",
                        "arrivalTime": "10:00",
                        "fare": 1400.0,
                        "currency": "INR",
                        "seatsAvailable": 12,
                    }
                ],
            )
        if request.url.host == "transit.land":
            return httpx.Response(200, json={"operators": []})
        return httpx.Response(404)

    agent = BusResearchAgent(provider_registry=_bus_secrets_registry(), transport=httpx.MockTransport(handler))
    out = asyncio.run(agent.execute(_base_state()))
    assert out.status == AgentStatus.COMPLETED
    br = out.state_updates["bus_research"]
    assert br["primary_provider"] == "apify"
    assert len(br["intercity_trips"]) == 1
    assert len(br["return_intercity_trips"]) == 1

