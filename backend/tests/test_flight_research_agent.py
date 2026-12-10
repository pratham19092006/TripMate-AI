import asyncio
from datetime import date, timedelta

import httpx

from app.agents import AgentStatus, FlightResearchAgent, get_agent_registry
from app.graph.state import TripStateSnapshot
from app.graph.workflow import run_initial_trip_graph
from app.schemas.trip import (
    CurrencyCode,
    TransportPreference,
    TravelPlanRequest,
    TravelPreference,
)
from app.services.providers import create_default_registry


def _all_flight_secrets_registry():
    return create_default_registry(
        env_override={
            "SERPAPI_API_KEY": "serp_secret_test_value",
            "DUFFEL_API_TOKEN": "duffel_test_secret_value",
            "OAG_API_KEY": "oag_secret_test_value",
            "OAG_CONNECTION_MASTERDATA_API_KEY": "oag_conn_secret_test_value",
            "AVIATIONSTACK_API_KEY": "av_secret_test_value",
            "OPENSKY_CLIENT_ID": "opensky_secret_id",
            "OPENSKY_CLIENT_SECRET": "opensky_secret_val",
        }
    )


def _base_state(
    *,
    source: str = "Delhi (DEL)",
    destination: str = "Goa (GOI)",
    include_return: bool = True,
    transport: TransportPreference = TransportPreference.ANY,
    travelers: int = 2,
):
    dep = date.today() + timedelta(days=10)
    ret = dep + timedelta(days=4)
    req = TravelPlanRequest(
        source=source,
        destination=destination,
        departure_date=dep,
        return_date=ret,
        travelers=travelers,
        total_budget=50000,
        currency=CurrencyCode.INR,
        travel_preferences=[TravelPreference.BEACHES],
        transport_preference=transport,
        include_hotel_recommendations=True,
    )
    state = run_initial_trip_graph(req)
    if not include_return:
        state["return_date"] = None
    return state


def test_flight_agent_registered_as_operational_in_default_registry():
    agent = get_agent_registry().get("flight_research_agent")
    assert isinstance(agent, FlightResearchAgent)
    assert agent.implemented is True


def test_one_way_and_round_trip_search_stops_on_first_offer_provider():
    reg = _all_flight_secrets_registry()
    called_hosts = []

    def handler(request: httpx.Request) -> httpx.Response:
        called_hosts.append(request.url.host)
        assert request.url.host == "serpapi.com"
        return httpx.Response(
            200,
            json={
                "best_flights": [
                    {
                        "total_duration": 155,
                        "price": 8900,
                        "flights": [
                            {
                                "airline": "IndiGo",
                                "flight_number": "6E 2041",
                                "duration": 155,
                                "airplane": "Airbus A320",
                                "departure_airport": {"id": "DEL", "name": "Delhi", "time": "2026-12-20 06:15"},
                                "arrival_airport": {"id": "GOI", "name": "Goa", "time": "2026-12-20 08:50"},
                            }
                        ],
                    }
                ],
                "other_flights": [],
            },
        )

    agent = FlightResearchAgent(provider_registry=reg, transport=httpx.MockTransport(handler))

    # Round-trip search
    rt_state = _base_state(include_return=True)
    rt_out = asyncio.run(agent.execute(rt_state))
    assert rt_out.status == AgentStatus.COMPLETED
    rt_research = rt_out.state_updates["flight_research"]
    assert rt_research["search_status"] == "completed"
    assert rt_research["trip_type"] == "round_trip"
    assert rt_research["origin_iata"] == "DEL"
    assert rt_research["destination_iata"] == "GOI"
    assert rt_research["primary_provider"] == "serpapi"
    assert rt_research["providers_queried"] == ["serpapi"]
    assert len(rt_research["offers"]) == 1
    assert len(rt_research["return_offers"]) == 1
    assert rt_research["offers"][0]["retrieved_at"] is not None
    assert set(called_hosts) == {"serpapi.com"}  # Did not unnecessarily call Duffel, OAG, Aviationstack, or OpenSky

    # Snapshot validation on updated TripState
    snapshot = TripStateSnapshot.model_validate({**rt_state, **rt_out.state_updates})
    assert snapshot.flight_research is not None
    assert snapshot.flight_research.offers[0].total_price == 8900.0

    # One-way search (with city name resolution e.g. "Mumbai" -> "BOM")
    ow_state = _base_state(source="Mumbai", destination="Goa", include_return=False)
    ow_out = asyncio.run(agent.execute(ow_state))
    assert ow_out.status == AgentStatus.COMPLETED
    assert ow_out.state_updates["flight_research"]["trip_type"] == "one_way"
    assert ow_out.state_updates["flight_research"]["origin_iata"] == "BOM"
    assert ow_out.state_updates["flight_research"]["destination_iata"] == "GOI"


def test_controlled_fallback_from_serpapi_to_duffel_and_secret_redaction():
    reg = _all_flight_secrets_registry()
    called_paths = []

    def handler(request: httpx.Request) -> httpx.Response:
        called_paths.append(f"{request.url.host}{request.url.path}")
        if request.url.host == "serpapi.com":
            return httpx.Response(429, headers={"retry-after": "30"})
        if request.url.host == "api.duffel.com":
            return httpx.Response(
                201,
                json={
                    "data": {
                        "id": "orq_fallback",
                        "live_mode": False,
                        "offers": [
                            {
                                "id": "off_1",
                                "total_amount": "11200.00",
                                "total_currency": "INR",
                                "slices": [
                                    {
                                        "segments": [
                                            {
                                                "marketing_carrier": {"iata_code": "AI", "name": "Air India"},
                                                "marketing_carrier_flight_number": "883",
                                                "origin": {"iata_code": "DEL", "name": "Delhi"},
                                                "destination": {"iata_code": "GOI", "name": "Goa"},
                                                "departing_at": "2026-12-20T10:00:00",
                                                "arriving_at": "2026-12-20T12:45:00",
                                            }
                                        ]
                                    }
                                ],
                            }
                        ],
                    }
                },
            )
        return httpx.Response(500)

    agent = FlightResearchAgent(provider_registry=reg, transport=httpx.MockTransport(handler))
    out = asyncio.run(agent.execute(_base_state()))

    assert out.status == AgentStatus.COMPLETED
    research = out.state_updates["flight_research"]
    assert research["search_status"] == "partial_failure"
    assert research["primary_provider"] == "duffel"
    assert research["providers_queried"] == ["serpapi", "duffel"]
    assert len(research["provider_errors"]) == 1
    assert research["provider_errors"][0]["category"] == "rate_limit"
    assert len(research["offers"]) == 1
    assert research["offers"][0]["total_price"] == 11200.0

    # Ensure OpenSky / OAG were never called when Duffel succeeded
    assert len(research["return_offers"]) == 1
    assert called_paths == [
        "serpapi.com/search.json",
        "api.duffel.com/air/offer_requests",
        "api.duffel.com/air/offer_requests",
    ]

    # Ensure secrets never appear in outputs
    serialized = out.model_dump_json()
    for secret in ("serp_secret_test_value", "duffel_test_secret_value"):
        assert secret not in serialized


def test_empty_offers_triggers_schedule_fallback_without_calling_opensky():
    reg = _all_flight_secrets_registry()
    called_hosts = []

    def handler(request: httpx.Request) -> httpx.Response:
        called_hosts.append(request.url.host)
        if request.url.host == "serpapi.com":
            return httpx.Response(200, json={"best_flights": [], "other_flights": []})
        if request.url.host == "api.duffel.com":
            return httpx.Response(201, json={"data": {"id": "orq_empty", "offers": []}})
        if request.url.host == "api.oag.com" and request.url.path == "/flight-instances":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "carrier": "6E",
                            "flightNumber": 2041,
                            "flightType": "Scheduled",
                            "scheduleInstanceKey": "key_6e_2041",
                            "departure": {"airport": "DEL", "local": {"date": "2026-12-20", "time": "0615"}},
                            "arrival": {"airport": "GOI", "local": {"date": "2026-12-20", "time": "0850"}},
                        }
                    ]
                },
            )
        return httpx.Response(404)

    agent = FlightResearchAgent(provider_registry=reg, transport=httpx.MockTransport(handler))
    out = asyncio.run(agent.execute(_base_state()))

    assert out.status == AgentStatus.COMPLETED
    research = out.state_updates["flight_research"]
    assert research["search_status"] == "no_results"
    assert research["offers"] == []
    assert len(research["schedules"]) == 1
    assert research["schedules"][0]["carrier_code"] == "6E"
    assert "opensky-network.org" not in called_hosts
    assert "auth.opensky-network.org" not in called_hosts


def test_all_providers_fail_missing_credentials_skip_and_invalid_airport():
    # 1. Skipped when transport preference is train
    agent_ok = FlightResearchAgent(provider_registry=_all_flight_secrets_registry())
    skip_out = asyncio.run(agent_ok.execute(_base_state(transport=TransportPreference.TRAIN)))
    assert skip_out.status == AgentStatus.SKIPPED
    assert skip_out.state_updates == {}

    # 2. Missing credentials across all flight providers -> FAILED
    empty_reg = create_default_registry(env_override={})
    agent_empty = FlightResearchAgent(provider_registry=empty_reg)
    no_creds_out = asyncio.run(agent_empty.execute(_base_state()))
    assert no_creds_out.status == AgentStatus.FAILED
    assert no_creds_out.state_updates["flight_research"]["search_status"] == "failed"
    assert len(no_creds_out.errors) == 1

    # 3. Unresolvable airport name -> FAILED
    bad_airport_out = asyncio.run(agent_ok.execute(_base_state(destination="UnknownVillage999")))
    assert bad_airport_out.status == AgentStatus.FAILED
    assert "IATA" in bad_airport_out.errors[0].message

    # 4. All providers timeout -> FAILED with provider_errors recorded
    def timeout_handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    agent_timeout = FlightResearchAgent(
        provider_registry=_all_flight_secrets_registry(),
        transport=httpx.MockTransport(timeout_handler),
    )
    timeout_out = asyncio.run(agent_timeout.execute(_base_state()))
    assert timeout_out.status == AgentStatus.FAILED
    assert timeout_out.state_updates["flight_research"]["search_status"] == "failed"
    assert timeout_out.state_updates["flight_research"]["offers"] == []
    assert len(timeout_out.state_updates["flight_research"]["provider_errors"]) >= 2


def test_independent_outbound_empty_return_offers_and_parallel_schedule_fallback_dedup():
    reg = _all_flight_secrets_registry()

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        # Outbound (DEL->GOI) commercial offers are empty/failed; Return (GOI->DEL) SerpApi offer succeeds!
        if host == "serpapi.com":
            dep = request.url.params.get("departure_id")
            if dep == "DEL":
                return httpx.Response(200, json={"best_flights": [], "other_flights": []})
            return httpx.Response(
                200,
                json={
                    "best_flights": [
                        {
                            "price": 7500,
                            "total_duration": 145,
                            "flights": [
                                {
                                    "airline": "IndiGo",
                                    "flight_number": "6E-555",
                                    "departure_airport": {"id": "GOI", "time": "2026-12-24 18:00"},
                                    "arrival_airport": {"id": "DEL", "time": "2026-12-24 20:25"},
                                }
                            ],
                        }
                    ]
                },
            )
        if host == "api.duffel.com":
            return httpx.Response(201, json={"data": {"id": "orq_empty", "offers": []}})
        # Parallel schedule fallback for outbound (DEL->GOI) across OAG and Aviationstack with duplicate 6E-101
        if host == "api.oag.com" and request.url.path == "/flight-instances":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "carrier": "6E",
                            "flightNumber": 101,
                            "flightType": "Scheduled",
                            "departure": {"airport": "DEL", "local": {"date": "2026-12-20", "time": "0700"}},
                            "arrival": {"airport": "GOI", "local": {"date": "2026-12-20", "time": "0930"}},
                        }
                    ]
                },
            )
        if host == "api.aviationstack.com":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "flight_status": "scheduled",
                            "airline": {"iata": "6E", "name": "IndiGo"},
                            "flight": {"iata": "6E101"},
                            "departure": {"iata": "DEL", "scheduled": "2026-12-20T07:00:00"},
                            "arrival": {"iata": "GOI", "scheduled": "2026-12-20T09:30:00"},
                        },
                        {
                            "flight_status": "scheduled",
                            "airline": {"iata": "UK", "name": "Vistara"},
                            "flight": {"iata": "UK845"},
                            "departure": {"iata": "DEL", "scheduled": "2026-12-20T14:00:00"},
                            "arrival": {"iata": "GOI", "scheduled": "2026-12-20T16:30:00"},
                        },
                    ]
                },
            )
        return httpx.Response(404)

    agent = FlightResearchAgent(provider_registry=reg, transport=httpx.MockTransport(handler))
    out = asyncio.run(agent.execute(_base_state(include_return=True)))
    assert out.status == AgentStatus.COMPLETED
    fr = out.state_updates["flight_research"]
    assert fr["offers"] == []
    assert len(fr["return_offers"]) == 1
    assert fr["return_offers"][0]["total_price"] == 7500.0
    # Outbound schedule fallback merged OAG + Aviationstack in parallel and deduplicated duplicate 6E101/101
    assert len(fr["schedules"]) >= 2
    assert any(s["provider_id"] == "aviationstack" for s in fr["schedules"])
    assert any(s["provider_id"] == "oag" for s in fr["schedules"])
    assert any("non-priced" in w for w in fr["warnings"])


def test_serpapi_runs_two_independent_one_way_searches_and_never_copies_prices() -> None:
    """Outbound and return run independent type=2 searches; fallback only triggers on 0 priced offers."""
    reg = _all_flight_secrets_registry()
    serpapi_calls: list[dict[str, str]] = []
    schedule_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "serpapi.com/search.json" in url:
            params = dict(request.url.params)
            serpapi_calls.append(params)
            assert params.get("type") == "2"
            assert "return_date" not in params
            assert params.get("gl") == "in"
            assert params.get("hl") == "en"
            assert params.get("currency") == "INR"
            assert params.get("travel_class") == "1"
            if params.get("departure_id") == "DEL" and params.get("arrival_id") == "GOI":
                return httpx.Response(
                    200,
                    json={
                        "best_flights": [
                            {
                                "price": 6200,
                                "total_duration": 150,
                                "flights": [
                                    {
                                        "airline": "IndiGo",
                                        "flight_number": "6E 201",
                                        "departure_airport": {"id": "DEL", "time": "2026-12-20 06:00"},
                                        "arrival_airport": {"id": "GOI", "time": "2026-12-20 08:30"},
                                    }
                                ],
                            }
                        ],
                        "other_flights": [
                            {
                                "price": 5100,
                                "total_duration": 165,
                                "flights": [
                                    {
                                        "airline": "Air India Express",
                                        "flight_number": "IX 1247",
                                        "departure_airport": {"id": "DEL", "time": "2026-12-20 10:00"},
                                        "arrival_airport": {"id": "GOI", "time": "2026-12-20 12:45"},
                                    }
                                ],
                            }
                        ],
                    },
                )
            if params.get("departure_id") == "GOI" and params.get("arrival_id") == "DEL":
                return httpx.Response(
                    200,
                    json={
                        "best_flights": [
                            {
                                "price": 8900,
                                "total_duration": 155,
                                "flights": [
                                    {
                                        "airline": "Vistara",
                                        "flight_number": "UK 846",
                                        "departure_airport": {"id": "GOI", "time": "2026-12-25 18:00"},
                                        "arrival_airport": {"id": "DEL", "time": "2026-12-25 20:35"},
                                    }
                                ],
                            }
                        ],
                        "other_flights": [
                            {
                                "price": 7400,
                                "total_duration": 170,
                                "flights": [
                                    {
                                        "airline": "Air India Express",
                                        "flight_number": "IX 1219",
                                        "departure_airport": {"id": "GOI", "time": "2026-12-25 21:00"},
                                        "arrival_airport": {"id": "DEL", "time": "2026-12-25 23:50"},
                                    }
                                ],
                            }
                        ],
                    },
                )
        if "oag.com" in url or "aviationstack.com" in url:
            schedule_calls.append(url)
            return httpx.Response(200, json={"data": []})
        return httpx.Response(404)

    agent = FlightResearchAgent(provider_registry=reg, transport=httpx.MockTransport(handler))
    out = asyncio.run(agent.execute(_base_state(include_return=True)))
    assert out.status == AgentStatus.COMPLETED
    fr = out.state_updates["flight_research"]

    # Both legs queried sequentially as independent type=2 one-way calls
    assert len(serpapi_calls) == 2
    assert serpapi_calls[0]["departure_id"] == "DEL"
    assert serpapi_calls[1]["departure_id"] == "GOI"

    # Both legs returned their own distinct one-way prices, sorted lowest-first
    assert [o["total_price"] for o in fr["offers"]] == [5100.0, 6200.0]
    assert [o["total_price"] for o in fr["return_offers"]] == [7400.0, 8900.0]
    assert fr["offers"][0]["total_price"] != fr["return_offers"][0]["total_price"]

    # OAG / Aviationstack were NOT called because both legs had >0 priced offers
    assert schedule_calls == []


