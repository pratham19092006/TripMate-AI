import asyncio
from datetime import date, timedelta

import httpx

from app.agents import AgentStatus, TrainResearchAgent, get_agent_registry
from app.graph.state import TripStateSnapshot
from app.graph.workflow import run_initial_trip_graph
from app.schemas.trip import (
    CurrencyCode,
    TransportPreference,
    TravelPlanRequest,
    TravelPreference,
)
from app.services.providers import create_default_registry


def _both_train_secrets_registry():
    return create_default_registry(
        env_override={
            "RAILCORE_API_KEY": "rk_live_dummy_test_secret",
            "RAILRADAR_API_KEY": "rg_dummy_test_secret",
        }
    )


def _base_state(
    *,
    source: str = "Delhi (DEL)",
    destination: str = "Goa (GOI)",
    transport: TransportPreference = TransportPreference.ANY,
    include_live: bool = False,
):
    dep = date.today() + timedelta(days=7)
    ret = dep + timedelta(days=3)
    req = TravelPlanRequest(
        source=source,
        destination=destination,
        departure_date=dep,
        return_date=ret,
        travelers=2,
        total_budget=35000,
        currency=CurrencyCode.INR,
        travel_preferences=[TravelPreference.HERITAGE],
        transport_preference=transport,
        include_hotel_recommendations=True,
    )
    state = run_initial_trip_graph(req)
    state["include_live_train_status"] = include_live
    return state


def test_train_agent_registered_as_operational_in_default_registry():
    agent = get_agent_registry().get("train_research_agent")
    assert isinstance(agent, TrainResearchAgent)
    assert agent.implemented is True


def test_train_research_full_enrichment_with_station_info_and_snapshot_mocked():
    reg = _both_train_secrets_registry()

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        path = request.url.path

        if host == "ir.railcore.tech":
            if path == "/v1/routes/trains":
                # Airport-suffixed city inputs "Delhi (DEL)" & "Goa (GOI)" map to NDLS -> MAO
                assert request.url.params["from"] == "NDLS"
                assert request.url.params["to"] == "MAO"
                return httpx.Response(
                    200,
                    json={
                        "success": True,
                        "data": {
                            "from_station_code": "NDLS",
                            "to_station_code": "MAO",
                            "trains": [
                                {
                                    "train_number": "12432",
                                    "train_name": "Trivandrum Rajdhani",
                                    "departure_time": "06:16",
                                    "arrival_time": "09:20",
                                    "duration": "27h 04m",
                                    "classes": ["1A", "2A", "3A"],
                                }
                            ],
                        },
                    },
                )
            if path == "/v1/trains/12432/schedule":
                return httpx.Response(
                    200,
                    json={
                        "success": True,
                        "data": {
                            "train_number": "12432",
                            "stops": [
                                {"station_code": "NDLS", "departure_time": "06:16"},
                                {"station_code": "MAO", "arrival_time": "09:20"},
                            ],
                        },
                    },
                )
            if path == "/v1/availability/seats":
                return httpx.Response(
                    200,
                    json={
                        "success": True,
                        "data": {
                            "train_number": "12432",
                            "classes": [
                                {
                                    "class": "3A",
                                    "status": "RAC",
                                    "availability_text": "RAC 14",
                                    "rac_count": 14,
                                    "confirmation_probability": {"percentage": 88, "label": "HIGH"},
                                }
                            ],
                        },
                    },
                )
            if path == "/v1/fares/estimate":
                return httpx.Response(
                    200,
                    json={
                        "success": True,
                        "data": {
                            "train_number": "12432",
                            "fare_breakdown": [
                                {
                                    "class": "3A",
                                    "base_fare": 2950,
                                    "reservation_charge": 40,
                                    "superfast_charge": 45,
                                    "gst": 152,
                                    "total_fare": 3187,
                                }
                            ],
                        },
                    },
                )
            if path == "/v1/trains/12432/live":
                return httpx.Response(
                    200,
                    json={
                        "success": True,
                        "data": {
                            "train_number": "12432",
                            "current_station_code": "KOTA",
                            "status_note": "Running 5 min late",
                            "delay_minutes": 5,
                        },
                    },
                )

        if host == "api.railradar.in" and path == "/v1/stations/NDLS/live":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "stationCode": "NDLS",
                        "stationName": "New Delhi",
                        "trains": [{"trainNumber": "12432", "platform": "3"}],
                    },
                },
            )
        return httpx.Response(404)

    agent = TrainResearchAgent(provider_registry=reg, transport=httpx.MockTransport(handler))
    state = _base_state(include_live=True)
    out = asyncio.run(agent.execute(state))

    assert out.status == AgentStatus.COMPLETED
    tr = out.state_updates["train_research"]
    assert tr["search_status"] == "completed"
    assert tr["origin_station"] == "NDLS"
    assert tr["destination_station"] == "MAO"
    assert tr["primary_provider"] == "railcore"
    assert tr["providers_queried"] == ["railcore", "railradar"]

    assert len(tr["schedules"]) == 1
    assert len(tr["schedules"][0]["stops"]) == 2
    assert tr["schedules"][0]["retrieved_at"] is not None
    assert tr["availability"][0]["status"] == "RAC"
    assert tr["availability"][0]["rac_count"] == 14
    assert tr["fares"][0]["total_fare"] == 3187.0
    assert tr["live_statuses"][0]["delay_minutes"] == 5
    assert tr["stations"][0]["station_code"] == "NDLS"

    snapshot = TripStateSnapshot.model_validate({**state, **out.state_updates})
    assert snapshot.train_research is not None
    assert snapshot.train_research.fares[0].currency == "INR"

    serialized = out.model_dump_json()
    for secret in ("rk_live_dummy_test_secret", "rg_dummy_test_secret"):
        assert secret not in serialized


def test_controlled_fallback_from_railcore_to_railradar():
    reg = _both_train_secrets_registry()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "ir.railcore.tech":
            return httpx.Response(429, headers={"retry-after": "20"})
        if request.url.host == "api.railradar.in":
            path = request.url.path
            if path == "/v1/trains/between/NDLS/BPL":
                return httpx.Response(
                    200,
                    json={
                        "success": True,
                        "data": {
                            "fromStation": "NDLS",
                            "toStation": "BPL",
                            "trains": [
                                {"number": "12002", "name": "Bhopal Shatabdi", "departureTime": "06:00", "arrivalTime": "14:25"}
                            ],
                        },
                    },
                )
            if path == "/v1/trains/12002":
                return httpx.Response(200, json={"success": True, "data": {"number": "12002", "stops": []}})
            if path == "/v1/trains/12002/seats":
                return httpx.Response(
                    200,
                    json={"success": True, "data": {"trainNumber": "12002", "availability": [{"date": "2026-12-20", "currentStatus": "WAITLIST", "status": "WL 8"}]}},
                )
            if path == "/v1/trains/12002/fare":
                return httpx.Response(
                    200,
                    json={"success": True, "data": {"trainNumber": "12002", "fares": [{"classCode": "CC", "totalFare": 1450.0}]}},
                )
            if path == "/v1/stations/NDLS/live":
                return httpx.Response(200, json={"success": True, "data": {"stationCode": "NDLS", "trains": []}})
        return httpx.Response(404)

    agent = TrainResearchAgent(provider_registry=reg, transport=httpx.MockTransport(handler))
    out = asyncio.run(agent.execute(_base_state(source="New Delhi (NDLS)", destination="Bhopal (BPL)")))

    assert out.status == AgentStatus.COMPLETED
    tr = out.state_updates["train_research"]
    assert tr["search_status"] == "partial_failure"
    assert tr["primary_provider"] == "railradar"
    assert tr["schedules"][0]["train_number"] == "12002"
    assert tr["availability"][0]["status"] == "WAITLIST"
    assert tr["fares"][0]["total_fare"] == 1450.0
    assert any(err["provider_id"] == "railcore" and err["category"] == "rate_limit" for err in tr["provider_errors"])


def test_railcore_only_skips_unsupported_station_info_and_empty_results():
    reg = create_default_registry(env_override={"RAILCORE_API_KEY": "rk_only_secret"})

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "ir.railcore.tech"
        return httpx.Response(
            200,
            json={"success": True, "data": {"from_station_code": "NDLS", "to_station_code": "BPL", "trains": []}},
        )

    agent = TrainResearchAgent(provider_registry=reg, transport=httpx.MockTransport(handler))
    out = asyncio.run(agent.execute(_base_state(source="NDLS", destination="BPL")))

    assert out.status == AgentStatus.COMPLETED
    tr = out.state_updates["train_research"]
    assert tr["search_status"] == "no_results"
    assert tr["schedules"] == []
    assert tr["availability"] == []
    assert tr["fares"] == []
    assert tr["stations"] == []
    assert any("STATION_INFO" in w for w in tr["warnings"])


def test_train_agent_skip_validation_errors_and_all_fail():
    agent = TrainResearchAgent(provider_registry=_both_train_secrets_registry())

    # Skipped when transport preference is flight
    skip_out = asyncio.run(agent.execute(_base_state(transport=TransportPreference.FLIGHT)))
    assert skip_out.status == AgentStatus.SKIPPED
    assert skip_out.state_updates == {}

    # Invalid rail class -> FAILED
    bad_class_state = _base_state()
    bad_class_state["train_class"] = "INVALID"
    bad_class_out = asyncio.run(agent.execute(bad_class_state))
    assert bad_class_out.status == AgentStatus.FAILED
    assert "train_class" in bad_class_out.errors[0].message or "Unsupported rail travel class" in bad_class_out.errors[0].message

    # Unresolvable station -> FAILED
    bad_station_out = asyncio.run(agent.execute(_base_state(destination="UnknownStation999")))
    assert bad_station_out.status == AgentStatus.FAILED

    # Missing credentials -> FAILED
    empty_agent = TrainResearchAgent(provider_registry=create_default_registry(env_override={}))
    no_creds_out = asyncio.run(empty_agent.execute(_base_state()))
    assert no_creds_out.status == AgentStatus.FAILED
    assert no_creds_out.state_updates["train_research"]["search_status"] == "failed"

    # All providers timeout -> FAILED
    def timeout_handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout")

    to_agent = TrainResearchAgent(
        provider_registry=_both_train_secrets_registry(),
        transport=httpx.MockTransport(timeout_handler),
    )
    to_out = asyncio.run(to_agent.execute(_base_state()))
    assert to_out.status == AgentStatus.FAILED
    assert to_out.state_updates["train_research"]["search_status"] == "failed"
    assert len(to_out.state_updates["train_research"]["provider_errors"]) == 2

