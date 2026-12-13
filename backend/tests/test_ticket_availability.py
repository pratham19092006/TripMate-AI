import asyncio
from datetime import date, datetime, timedelta, timezone

import httpx
from fastapi.testclient import TestClient

from app.agents import FinalResponseAgent, FlightResearchAgent
from app.main import app
from app.services.buses.adapters.apify import ApifyBusAdapter
from app.services.buses.models import IntercityBusSearchQuery
from app.services.flights.adapters.duffel import DuffelFlightAdapter
from app.services.flights.models import FlightOfferQuery
from app.services.guardrails import guard_bus_research, guard_flight_research
from app.services.providers import create_default_registry
from app.services.trains.adapters.railcore import RailCoreTrainAdapter
from app.services.trains.models import TrainAvailabilityQuery


def _future_iso(days: int = 10) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


def _duffel_registry_with_offer_and_verify(
    *,
    expired: bool = False,
    verify_status: int = 200,
) -> tuple[object, httpx.MockTransport]:
    reg = create_default_registry(env_override={"DUFFEL_API_TOKEN": "duffel_test_tok"})
    exp_ts = (
        (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        if expired
        else (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/air/offer_requests":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "live_mode": True,
                        "offers": [
                            {
                                "id": "off_live_123",
                                "total_amount": "5400.00",
                                "total_currency": "INR",
                                "expires_at": exp_ts,
                                "slices": [
                                    {
                                        "segments": [
                                            {
                                                "marketing_carrier": {"iata_code": "6E", "name": "IndiGo"},
                                                "marketing_carrier_flight_number": "204",
                                                "origin": {"iata_code": "BOM", "name": "Mumbai"},
                                                "destination": {"iata_code": "DEL", "name": "Delhi"},
                                                "departing_at": f"{_future_iso(10)}T08:00:00",
                                                "arriving_at": f"{_future_iso(10)}T10:15:00",
                                            }
                                        ]
                                    }
                                ],
                            }
                        ],
                    }
                },
            )
        if request.method == "GET" and request.url.path == "/air/offers/off_live_123":
            if verify_status != 200:
                return httpx.Response(verify_status, json={"errors": [{"message": "Offer expired"}]})
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": "off_live_123",
                        "total_amount": "5400.00",
                        "total_currency": "INR",
                        "expires_at": exp_ts,
                        "live_mode": True,
                    }
                },
            )
        return httpx.Response(404)

    return reg, httpx.MockTransport(handler)


def test_duffel_verify_offer_handles_live_expired_and_gone(monkeypatch):
    monkeypatch.setenv("DUFFEL_API_TOKEN", "duffel_test_tok")

    reg_ok, tr_ok = _duffel_registry_with_offer_and_verify(expired=False, verify_status=200)
    duffel_ok = DuffelFlightAdapter(reg_ok.get("duffel"), transport=tr_ok)
    avail_ok = asyncio.run(duffel_ok.verify_offer("off_live_123"))
    assert avail_ok.availability_status == "AVAILABLE"
    assert avail_ok.is_bookable is True
    assert avail_ok.provider_id == "duffel"
    assert avail_ok.checked_at is not None

    reg_exp, tr_exp = _duffel_registry_with_offer_and_verify(expired=True, verify_status=200)
    duffel_exp = DuffelFlightAdapter(reg_exp.get("duffel"), transport=tr_exp)
    avail_exp = asyncio.run(duffel_exp.verify_offer("off_live_123"))
    assert avail_exp.availability_status == "UNAVAILABLE"
    assert avail_exp.is_bookable is False

    reg_410, tr_410 = _duffel_registry_with_offer_and_verify(expired=False, verify_status=410)
    duffel_410 = DuffelFlightAdapter(reg_410.get("duffel"), transport=tr_410)
    avail_410 = asyncio.run(duffel_410.verify_offer("off_live_123"))
    assert avail_410.availability_status == "UNAVAILABLE"
    assert avail_410.is_bookable is False


def test_serpapi_offers_stay_unknown_while_duffel_offers_carry_live_availability(monkeypatch):
    monkeypatch.setenv("SERPAPI_API_KEY", "serp_test_key")
    monkeypatch.setenv("DUFFEL_API_TOKEN", "duffel_test_key")

    reg = create_default_registry(
        env_override={
            "SERPAPI_API_KEY": "serp_test_key",
            "DUFFEL_API_TOKEN": "duffel_test_key",
        }
    )

    dep_iso = _future_iso(10)

    def serp_handler(request: httpx.Request) -> httpx.Response:
        if "serpapi.com" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "best_flights": [
                        {
                            "price": 5200,
                            "total_duration": 135,
                            "flights": [
                                {
                                    "airline": "IndiGo",
                                    "flight_number": "6E 204",
                                    "departure_airport": {"id": "BOM", "name": "Mumbai", "time": f"{dep_iso} 08:00"},
                                    "arrival_airport": {"id": "DEL", "name": "Delhi", "time": f"{dep_iso} 10:15"},
                                }
                            ],
                        }
                    ],
                    "other_flights": [],
                },
            )
        return httpx.Response(404)

    agent = FlightResearchAgent(provider_registry=reg, transport=httpx.MockTransport(serp_handler))
    out = asyncio.run(
        agent.execute(
            {
                "source": "Mumbai (BOM)",
                "destination": "Delhi (DEL)",
                "departure_date": dep_iso,
                "travelers": 1,
                "currency": "INR",
            }
        )
    )
    serp_offer = out.state_updates["flight_research"]["offers"][0]
    assert serp_offer["availability_status"] == "UNKNOWN"
    assert serp_offer["availability_provider"] is None
    assert serp_offer["availability_checked_at"] is None

    # When Duffel is used (e.g., fallback), Duffel offers carry live availability + timestamp
    exp_ts = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()

    def duffel_fallback_handler(request: httpx.Request) -> httpx.Response:
        if "serpapi.com" in str(request.url):
            return httpx.Response(503)
        if request.url.path == "/air/offer_requests":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "live_mode": True,
                        "offers": [
                            {
                                "id": "off_6e_204",
                                "total_amount": "5400.00",
                                "total_currency": "INR",
                                "expires_at": exp_ts,
                                "slices": [
                                    {
                                        "segments": [
                                            {
                                                "marketing_carrier": {"iata_code": "6E", "name": "IndiGo"},
                                                "marketing_carrier_flight_number": "204",
                                                "origin": {"iata_code": "BOM"},
                                                "destination": {"iata_code": "DEL"},
                                                "departing_at": f"{dep_iso}T08:00:00",
                                                "arriving_at": f"{dep_iso}T10:15:00",
                                            }
                                        ]
                                    }
                                ],
                            }
                        ],
                    }
                },
            )
        return httpx.Response(404)

    agent_fb = FlightResearchAgent(
        provider_registry=reg, transport=httpx.MockTransport(duffel_fallback_handler)
    )
    out_fb = asyncio.run(
        agent_fb.execute(
            {
                "source": "Mumbai (BOM)",
                "destination": "Delhi (DEL)",
                "departure_date": dep_iso,
                "travelers": 1,
                "currency": "INR",
            }
        )
    )
    duffel_offer = out_fb.state_updates["flight_research"]["offers"][0]
    assert duffel_offer["availability_status"] == "AVAILABLE"
    assert duffel_offer["availability_provider"] == "duffel"
    assert duffel_offer["availability_checked_at"] is not None


def test_railcore_normalizes_all_train_availability_statuses(monkeypatch):
    monkeypatch.setenv("RAILCORE_API_KEY", "rail_secret_test")
    reg = create_default_registry(env_override={"RAILCORE_API_KEY": "rail_secret_test"})

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "train_number": "12951",
                    "from": "MMCT",
                    "to": "NDLS",
                    "date": _future_iso(10),
                    "quota": "GN",
                    "classes": [
                        {"class": "3A", "status": "AVAILABLE", "availability_text": "AVAILABLE-0042", "available_count": 42, "last_updated_at": "2026-12-13T05:00:00Z"},
                        {"class": "2A", "status": "RAC", "availability_text": "RAC 12", "rac_count": 12, "last_updated_at": "2026-12-13T05:00:00Z"},
                        {"class": "SL", "status": "GNWL", "availability_text": "GNWL 18/WL 10", "waitlist_count": 10},
                        {"class": "1A", "status": "NOT_AVAILABLE", "availability_text": "REGRET"},
                    ],
                },
            },
        )

    adapter = RailCoreTrainAdapter(reg.get("railcore"), transport=httpx.MockTransport(handler))
    records = asyncio.run(
        adapter.check_seat_availability(
            TrainAvailabilityQuery(
                train_number="12951",
                origin_station="MMCT",
                destination_station="NDLS",
                journey_date=date.today() + timedelta(days=10),
                travel_class="3A",
                quota="GN",
            )
        )
    )
    by_cls = {r.travel_class: r for r in records}
    assert by_cls["3A"].status == "AVAILABLE"
    assert by_cls["3A"].available_count == 42
    assert by_cls["2A"].status == "RAC"
    assert by_cls["SL"].status == "WAITLIST"
    assert by_cls["1A"].status == "UNAVAILABLE"


def test_scraped_bus_and_final_response_never_claim_confirmed_availability(monkeypatch):
    monkeypatch.setenv("APIFY_API_TOKEN", "apify_test_tok")
    reg = create_default_registry(env_override={"APIFY_API_TOKEN": "apify_test_tok"})

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=[
                {
                    "tripId": "bus_99",
                    "operator": "IntrCity",
                    "source": "Delhi",
                    "destination": "Jaipur",
                    "departureTime": "22:00",
                    "arrivalTime": "04:00",
                    "seatsAvailable": 14,
                    "fare": 899,
                    "currency": "INR",
                }
            ],
        )

    adapter = ApifyBusAdapter(reg.get("apify"), transport=httpx.MockTransport(handler))
    trips = asyncio.run(
        adapter.search_intercity_buses(
            IntercityBusSearchQuery(
                origin="Delhi",
                destination="Jaipur",
                travel_date=date.today() + timedelta(days=5),
                actor_id="demo/bus-actor",
            )
        )
    )
    assert trips[0].availability is not None
    assert trips[0].availability.seats_available == 14
    assert trips[0].availability.availability_status == "UNKNOWN"
    assert trips[0].availability.is_live_confirmed is False

    guarded, _ = guard_bus_research({"intercity_trips": [trips[0].model_dump(mode="json")]})
    assert guarded["intercity_trips"][0]["availability"]["availability_status"] == "UNKNOWN"

    final_agent = FinalResponseAgent()
    out = asyncio.run(
        final_agent.execute(
            {
                "request_id": "req_avail_1",
                "source": "Delhi",
                "destination": "Jaipur",
                "departure_date": _future_iso(5),
                "return_date": _future_iso(7),
                "trip_duration_days": 3,
                "travelers": 2,
                "currency": "INR",
                "bus_research": guarded,
                "agent_statuses": {"bus_research_agent": {"status": "completed"}},
            }
        )
    )
    bus_opt = out.state_updates["final_response"]["transport"]["options"][0]
    assert bus_opt["availability_status"] == "UNKNOWN"
    assert bus_opt["available_seats"] is None
    assert bus_opt["availability_provider"] is None


def test_fastapi_verify_flight_availability_endpoint(monkeypatch):
    from app.services import flights as flights_pkg

    reg_ok, tr_ok = _duffel_registry_with_offer_and_verify(expired=False, verify_status=200)
    duffel_ok = DuffelFlightAdapter(reg_ok.get("duffel"), transport=tr_ok)
    monkeypatch.setattr(flights_pkg, "get_flight_adapter", lambda pid: duffel_ok)

    client = TestClient(app)
    res = client.post("/api/trips/flights/verify", json={"offer_id": "off_live_123"})
    assert res.status_code == 200
    body = res.json()
    assert body["availability_status"] == "AVAILABLE"
    assert body["is_bookable"] is True
    assert body["provider_id"] == "duffel"
