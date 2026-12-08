import asyncio
from datetime import date, timedelta

import httpx
import pytest

from app.services.flights import (
    AircraftTrackingQuery,
    FlightCapability,
    FlightOfferQuery,
    FlightScheduleQuery,
    FlightStatusQuery,
    get_flight_adapter,
)
from app.services.providers import (
    ProviderAuthenticationError,
    ProviderConfigurationError,
    ProviderError,
    ProviderErrorCategory,
    ProviderRateLimitError,
    ProviderStatus,
    ProviderTimeoutError,
    create_default_registry,
)


def _registry_with_dummy_secrets():
    return create_default_registry(
        env_override={
            "SERPAPI_API_KEY": "serp_dummy_secret_value",
            "DUFFEL_API_TOKEN": "duffel_test_dummy_secret",
            "OAG_API_KEY": "oag_dummy_secret_value",
            "OAG_CONNECTION_MASTERDATA_API_KEY": "oag_conn_dummy_secret",
            "AVIATIONSTACK_API_KEY": "av_dummy_secret_value",
            "OPENSKY_CLIENT_ID": "opensky_dummy_id",
            "OPENSKY_CLIENT_SECRET": "opensky_dummy_secret",
        }
    )


def test_capability_boundaries_enforced():
    reg = _registry_with_dummy_secrets()

    serpapi = get_flight_adapter("serpapi", registry=reg)
    assert serpapi.supports(FlightCapability.COMMERCIAL_OFFERS)
    assert not serpapi.supports(FlightCapability.AIRCRAFT_TRACKING)

    oag = get_flight_adapter("oag", registry=reg)
    assert oag.supports(FlightCapability.FLIGHT_SCHEDULES)
    assert oag.supports(FlightCapability.FLIGHT_STATUS)
    assert not oag.supports(FlightCapability.COMMERCIAL_OFFERS)

    opensky = get_flight_adapter("opensky", registry=reg)
    assert opensky.supports(FlightCapability.AIRCRAFT_TRACKING)
    assert not opensky.supports(FlightCapability.COMMERCIAL_OFFERS)

    with pytest.raises(ProviderError) as exc_info:
        asyncio.run(
            opensky.search_offers(
                FlightOfferQuery(
                    origin_iata="DEL",
                    destination_iata="GOI",
                    departure_date=date.today() + timedelta(days=5),
                )
            )
        )
    assert exc_info.value.category == ProviderErrorCategory.NOT_IMPLEMENTED


def test_serpapi_connectivity_and_offer_search_mocked():
    reg = _registry_with_dummy_secrets()
    seen_urls = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.url.path == "/account.json":
            assert request.url.params["api_key"] == "serp_dummy_secret_value"
            return httpx.Response(
                200,
                json={
                    "plan_name": "Developer",
                    "plan_searches_left": 4950,
                    "account_rate_limit_per_hour": 1000,
                },
            )
        if request.url.path == "/search.json":
            assert request.url.params["engine"] == "google_flights"
            assert request.url.params["departure_id"] == "DEL"
            assert request.url.params["arrival_id"] == "GOI"
            assert request.url.params["stops"] == "1"
            return httpx.Response(
                200,
                json={
                    "best_flights": [
                        {
                            "total_duration": 160,
                            "price": 9450,
                            "flights": [
                                {
                                    "airline": "IndiGo",
                                    "flight_number": "6E 2041",
                                    "duration": 160,
                                    "airplane": "Airbus A320",
                                    "departure_airport": {"id": "DEL", "name": "Delhi", "time": "2026-12-20 06:15"},
                                    "arrival_airport": {"id": "GOI", "name": "Goa", "time": "2026-12-20 08:55"},
                                }
                            ],
                        }
                    ],
                    "other_flights": [],
                },
            )
        return httpx.Response(404)

    adapter = get_flight_adapter("serpapi", registry=reg, transport=httpx.MockTransport(handler))
    assert adapter.provider.get_health().status == ProviderStatus.CONFIGURED_UNVERIFIED

    conn = asyncio.run(adapter.verify_connectivity())
    assert conn.verified_live is True
    assert conn.status == ProviderStatus.HEALTHY
    assert conn.rate_limit_info["plan_searches_left"] == 4950
    assert "serp_dummy_secret_value" not in conn.model_dump_json()

    offers = asyncio.run(
        adapter.search_offers(
            FlightOfferQuery(
                origin_iata="DEL",
                destination_iata="GOI",
                departure_date=date.today() + timedelta(days=5),
                adults=2,
                currency="INR",
                max_stops=0,
            )
        )
    )
    assert len(offers) == 1
    assert offers[0].total_price == 9450.0
    assert offers[0].currency == "INR"
    assert offers[0].segments[0].carrier_name == "IndiGo"
    assert len(seen_urls) == 2


def test_duffel_connectivity_and_offer_search_mocked():
    reg = _registry_with_dummy_secrets()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer duffel_test_dummy_secret"
        assert request.headers["duffel-version"] == "v2"
        if request.method == "GET" and request.url.path == "/air/offer_requests":
            return httpx.Response(
                200,
                headers={"ratelimit-limit": "60", "ratelimit-remaining": "59"},
                json={"data": []},
            )
        if request.method == "POST" and request.url.path == "/air/offer_requests":
            return httpx.Response(
                201,
                json={
                    "data": {
                        "id": "orq_test_1",
                        "live_mode": False,
                        "offers": [
                            {
                                "id": "off_test_1",
                                "total_amount": "450.00",
                                "total_currency": "GBP",
                                "expires_at": "2026-12-20T12:00:00Z",
                                "slices": [
                                    {
                                        "segments": [
                                            {
                                                "marketing_carrier": {"iata_code": "BA", "name": "British Airways"},
                                                "marketing_carrier_flight_number": "177",
                                                "origin": {"iata_code": "LHR", "name": "Heathrow"},
                                                "destination": {"iata_code": "JFK", "name": "JFK"},
                                                "departing_at": "2026-12-20T10:00:00",
                                                "arriving_at": "2026-12-20T13:00:00",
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

    adapter = get_flight_adapter("duffel", registry=reg, transport=httpx.MockTransport(handler))
    conn = asyncio.run(adapter.verify_connectivity())
    assert conn.verified_live is True
    assert conn.rate_limit_info["ratelimit-remaining"] == "59"

    offers = asyncio.run(
        adapter.search_offers(
            FlightOfferQuery(
                origin_iata="LHR",
                destination_iata="JFK",
                departure_date=date.today() + timedelta(days=10),
                currency="GBP",
            )
        )
    )
    assert len(offers) == 1
    assert offers[0].is_live_mode is False
    assert offers[0].total_price == 450.0
    assert offers[0].segments[0].carrier_code == "BA"


def test_oag_instances_and_connections_mocked():
    reg = _registry_with_dummy_secrets()

    def oag_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["subscription-key"] == "oag_dummy_secret_value"
        assert request.url.path == "/flight-instances"
        assert request.url.params["version"] == "v2"
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "carrier": "UA",
                        "flightNumber": 100,
                        "flightType": "Scheduled",
                        "scheduleInstanceKey": "key_ua_100",
                        "departure": {"airport": "JFK", "terminal": "7", "local": {"date": "2026-12-20", "time": "0800"}},
                        "arrival": {"airport": "LAX", "terminal": "B", "local": {"date": "2026-12-20", "time": "1115"}},
                        "aircraft": {"code": "77W"},
                        "status": {"flightState": "inAir", "departureGate": "B22"},
                    }
                ]
            },
        )

    def conn_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["subscription-key"] == "oag_conn_dummy_secret"
        assert request.url.path == "/flight-connections"
        return httpx.Response(200, json={"data": []})

    oag = get_flight_adapter("oag", registry=reg, transport=httpx.MockTransport(oag_handler))
    assert asyncio.run(oag.verify_connectivity()).verified_live is True
    statuses = asyncio.run(oag.get_flight_status(FlightStatusQuery(origin_iata="JFK", carrier_iata="UA")))
    assert len(statuses) == 1
    assert statuses[0].capability == FlightCapability.FLIGHT_STATUS
    assert statuses[0].departure_gate == "B22"

    oag_conn = get_flight_adapter(
        "oag_connections", registry=reg, transport=httpx.MockTransport(conn_handler)
    )
    assert asyncio.run(oag_conn.verify_connectivity()).verified_live is True


def test_aviationstack_http_protocol_and_error_mapping():
    reg = _registry_with_dummy_secrets()

    def ok_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.scheme == "http"
        assert request.url.params["access_key"] == "av_dummy_secret_value"
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "flight_status": "active",
                        "departure": {"iata": "DEL", "scheduled": "2026-12-20T10:00:00+00:00", "delay": 10},
                        "arrival": {"iata": "GOI", "scheduled": "2026-12-20T12:40:00+00:00"},
                        "airline": {"name": "Air India", "iata": "AI"},
                        "flight": {"number": "883", "iata": "AI883"},
                    }
                ]
            },
        )

    adapter = get_flight_adapter("aviationstack", registry=reg, transport=httpx.MockTransport(ok_handler))
    assert asyncio.run(adapter.verify_connectivity()).verified_live is True
    records = asyncio.run(adapter.get_flight_status(FlightStatusQuery(origin_iata="DEL", destination_iata="GOI")))
    assert records[0].flight_number == "AI883"
    assert records[0].delay_minutes == 10

    def restricted_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "error": {
                    "code": "function_access_restricted",
                    "message": "Your current subscription plan does not support this API function.",
                }
            },
        )

    restricted = get_flight_adapter(
        "aviationstack",
        registry=_registry_with_dummy_secrets(),
        transport=httpx.MockTransport(restricted_handler),
    )
    with pytest.raises(ProviderConfigurationError):
        asyncio.run(restricted.search_schedules(FlightScheduleQuery(origin_iata="DEL")))
    assert restricted.provider.get_health().verified_live is False


def test_opensky_oauth2_token_cache_and_tracking_mocked():
    reg = _registry_with_dummy_secrets()
    token_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_calls
        if "openid-connect/token" in str(request.url):
            token_calls += 1
            body = request.content.decode("utf-8")
            assert "grant_type=client_credentials" in body
            assert "client_id=opensky_dummy_id" in body
            return httpx.Response(200, json={"access_token": "tok_xyz", "expires_in": 1800})

        assert request.headers["authorization"] == "Bearer tok_xyz"
        if request.url.path == "/api/states/all":
            return httpx.Response(
                200,
                headers={"X-Rate-Limit-Remaining": "3999"},
                json={
                    "time": 1700000000,
                    "states": [
                        ["3c675a", "DLH123  ", "Germany", 1699999999, 1699999999, 8.55, 50.03, 10000.0, False, 220.5]
                    ],
                },
            )
        if request.url.path == "/api/flights/arrival":
            assert request.url.params["airport"] == "EDDF"
            return httpx.Response(
                200,
                json=[
                    {
                        "icao24": "3c675a",
                        "callsign": "DLH123  ",
                        "estDepartureAirport": "EDDM",
                        "estArrivalAirport": "EDDF",
                        "lastSeen": 1700000000,
                    }
                ],
            )
        return httpx.Response(404)

    adapter = get_flight_adapter("opensky", registry=reg, transport=httpx.MockTransport(handler))
    conn = asyncio.run(adapter.verify_connectivity())
    assert conn.verified_live is True
    assert conn.rate_limit_info["x-rate-limit-remaining"] == "3999"

    # Second call reuses cached token
    arrivals = asyncio.run(
        adapter.track_aircraft(
            AircraftTrackingQuery(
                airport_icao="EDDF",
                direction="arrival",
                begin_epoch=1700000000,
                end_epoch=1700003600,
            )
        )
    )
    assert token_calls == 1
    assert arrivals[0].est_arrival_airport_icao == "EDDF"

    with pytest.raises(ProviderConfigurationError):
        asyncio.run(adapter.track_aircraft(AircraftTrackingQuery(airport_icao="EDDF")))


def test_http_failures_mark_provider_unverified_and_classify_errors():
    reg = _registry_with_dummy_secrets()

    def rate_limit_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"retry-after": "15"})

    serpapi = get_flight_adapter("serpapi", registry=reg, transport=httpx.MockTransport(rate_limit_handler))
    with pytest.raises(ProviderRateLimitError) as rl_exc:
        asyncio.run(serpapi.verify_connectivity())
    assert rl_exc.value.metadata["retry_after_seconds"] == 15.0
    assert serpapi.provider.get_health().verified_live is False

    def auth_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(401)

    duffel = get_flight_adapter("duffel", registry=reg, transport=httpx.MockTransport(auth_handler))
    with pytest.raises(ProviderAuthenticationError):
        asyncio.run(duffel.verify_connectivity())
    assert duffel.provider.get_health().status == ProviderStatus.UNAVAILABLE

    def timeout_handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    oag = get_flight_adapter("oag", registry=reg, transport=httpx.MockTransport(timeout_handler))
    with pytest.raises(ProviderTimeoutError):
        asyncio.run(oag.verify_connectivity())
    assert oag.provider.get_health().verified_live is False

