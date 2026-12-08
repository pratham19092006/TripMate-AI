import asyncio
from datetime import date, timedelta

import httpx
import pytest

from app.services.buses import (
    BusCapability,
    IntercityBusSearchQuery,
    PublicTransitQuery,
    get_bus_adapter,
)
from app.services.providers import (
    ProviderConfigurationError,
    ProviderError,
    ProviderErrorCategory,
    ProviderRateLimitError,
    ProviderStatus,
    ProviderTimeoutError,
    create_default_registry,
)


def _registry_with_bus_secrets():
    return create_default_registry(
        env_override={
            "REDBUS_API_KEY": "apify_api_dummy_shared_token",
            "APIFY_API_TOKEN": "apify_api_dummy_secret_token",
            "TRANSITLAND_API_KEY": "tl_dummy_secret_key",
        }
    )


def test_redbus_reports_closed_partner_and_apify_token_limitation():
    reg = _registry_with_bus_secrets()
    redbus = get_bus_adapter("redbus", registry=reg)

    assert redbus.supports(BusCapability.INTERCITY_BUS_SEARCH) is False

    with pytest.raises(ProviderConfigurationError) as exc_info:
        asyncio.run(redbus.verify_connectivity())
    assert "Apify token" in str(exc_info.value)
    assert redbus.provider.get_health().verified_live is False
    assert redbus.provider.get_health().status == ProviderStatus.MISSING_CREDENTIALS

    with pytest.raises(ProviderError) as cap_exc:
        asyncio.run(
            redbus.search_intercity_buses(
                IntercityBusSearchQuery(
                    origin="Delhi",
                    destination="Jaipur",
                    travel_date=date.today() + timedelta(days=5),
                )
            )
        )
    assert cap_exc.value.category == ProviderErrorCategory.NOT_IMPLEMENTED


def test_apify_connectivity_requires_actor_and_normalizes_dataset_mocked():
    reg = _registry_with_bus_secrets()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer apify_api_dummy_secret_token"
        if request.method == "GET" and request.url.path == "/v2/users/me":
            return httpx.Response(
                200,
                json={"data": {"id": "usr_123", "plan": {"id": "FREE"}}},
            )
        if request.method == "POST" and "/acts/rl1987~redbus-api-scraper/run-sync-get-dataset-items" in request.url.path:
            return httpx.Response(
                200,
                json=[
                    {
                        "tripId": "rb_101",
                        "operator": "IntrCity SmartBus",
                        "rating": 4.5,
                        "reviewCount": 320,
                        "busType": "AC Sleeper (2+1)",
                        "source": "Delhi",
                        "destination": "Jaipur",
                        "departureTime": "2026-12-20T22:00:00",
                        "arrivalTime": "2026-12-21T04:00:00",
                        "duration": "6h 00m",
                        "fare": 899,
                        "currency": "INR",
                        "seatsAvailable": 14,
                        "boardingPoints": [{"location": "Kashmere Gate", "time": "22:00"}],
                        "droppingPoints": [{"location": "Sindhi Camp", "time": "04:00"}],
                        "amenities": ["WiFi", "Charging Point"],
                        "cancellationPolicy": "Flexible",
                    }
                ],
            )
        return httpx.Response(404)

    apify = get_bus_adapter("apify", registry=reg, transport=httpx.MockTransport(handler))
    conn = asyncio.run(apify.verify_connectivity())
    assert conn.verified_live is True
    assert conn.status == ProviderStatus.HEALTHY
    assert conn.rate_limit_info["plan_id"] == "FREE"
    assert "apify_api_dummy_secret_token" not in conn.model_dump_json()

    # Without explicit actor_id, Apify refuses to invent a scraping run
    with pytest.raises(ProviderConfigurationError):
        asyncio.run(
            apify.search_intercity_buses(
                IntercityBusSearchQuery(
                    origin="Delhi",
                    destination="Jaipur",
                    travel_date=date.today() + timedelta(days=5),
                )
            )
        )

    # With explicit actor_id, normalizes distinct operator, schedule, seat, and fare models
    trips = asyncio.run(
        apify.search_intercity_buses(
            IntercityBusSearchQuery(
                origin="Delhi",
                destination="Jaipur",
                travel_date=date.today() + timedelta(days=5),
                actor_id="rl1987~redbus-api-scraper",
            )
        )
    )
    assert len(trips) == 1
    assert trips[0].operator.operator_name == "IntrCity SmartBus"
    assert trips[0].schedule.bus_type == "AC Sleeper (2+1)"
    assert trips[0].availability is not None
    assert trips[0].availability.seats_available == 14
    assert trips[0].fare is not None
    assert trips[0].fare.fare_amount == 899.0

    with pytest.raises(ProviderError) as gtfs_exc:
        asyncio.run(apify.search_public_transit_routes(PublicTransitQuery()))
    assert gtfs_exc.value.category == ProviderErrorCategory.NOT_IMPLEMENTED


def test_transitland_gtfs_capabilities_and_no_ticketing_mocked():
    reg = _registry_with_bus_secrets()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["apikey"] == "tl_dummy_secret_key"
        path = request.url.path
        if path == "/api/v2/rest/agencies":
            return httpx.Response(
                200,
                json={"agencies": [{"onestop_id": "o-9q9-actransit", "agency_name": "AC Transit"}]},
            )
        if path == "/api/v2/rest/routes":
            return httpx.Response(
                200,
                json={
                    "routes": [
                        {
                            "onestop_id": "r-9q9-51a",
                            "route_short_name": "51A",
                            "route_long_name": "Rockridge - Broadway",
                            "route_type": 3,
                            "agency": {"onestop_id": "o-9q9-actransit", "agency_name": "AC Transit"},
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
                            "onestop_id": "s-9q9p-broadway",
                            "stop_name": "Broadway & 14th",
                            "geometry": {"type": "Point", "coordinates": [-122.271, 37.804]},
                            "routes_serving_stop": [{"route_onestop_id": "r-9q9-51a"}],
                        }
                    ]
                },
            )
        if path == "/api/v2/rest/stops/s-9q9p-broadway/departures":
            return httpx.Response(
                200,
                json={
                    "stops": [
                        {
                            "onestop_id": "s-9q9p-broadway",
                            "departures": [
                                {
                                    "departure": {"scheduled": "10:15:00", "estimated": "10:17:00", "delay": 120},
                                    "trip": {
                                        "route": {
                                            "onestop_id": "r-9q9-51a",
                                            "route_short_name": "51A",
                                            "agency": {"agency_name": "AC Transit"},
                                        }
                                    },
                                }
                            ],
                        }
                    ]
                },
            )
        if path == "/api/v2/rest/feeds":
            return httpx.Response(
                200,
                json={
                    "feeds": [
                        {
                            "onestop_id": "f-actransit~rt",
                            "spec": "gtfs-rt",
                            "urls": {"realtime_vehicle_positions": "https://api.actransit.org/gtfsrt/vehicles"},
                        }
                    ]
                },
            )
        return httpx.Response(404)

    tl = get_bus_adapter("transitland", registry=reg, transport=httpx.MockTransport(handler))
    conn = asyncio.run(tl.verify_connectivity())
    assert conn.verified_live is True
    assert "tl_dummy_secret_key" not in conn.model_dump_json()

    operators = asyncio.run(tl.search_operators("AC Transit"))
    assert operators[0].operator_name == "AC Transit"

    routes = asyncio.run(tl.search_public_transit_routes(PublicTransitQuery(latitude=37.8, longitude=-122.27)))
    assert routes[0].route_short_name == "51A"

    stops = asyncio.run(tl.search_public_transit_stops(PublicTransitQuery(latitude=37.8, longitude=-122.27)))
    assert stops[0].serving_route_ids == ["r-9q9-51a"]

    deps = asyncio.run(tl.get_stop_departures(PublicTransitQuery(stop_key="s-9q9p-broadway")))
    assert deps[0].delay_seconds == 120

    feeds = asyncio.run(tl.list_gtfs_rt_feeds())
    assert feeds[0].spec == "gtfs-rt"

    # Transitland does NOT provide commercial intercity bus ticketing/seats/fares
    assert tl.supports(BusCapability.INTERCITY_BUS_SEARCH) is False
    assert tl.supports(BusCapability.SEAT_AVAILABILITY) is False
    assert tl.supports(BusCapability.FARES_AND_PRICING) is False
    with pytest.raises(ProviderError) as exc_info:
        asyncio.run(
            tl.search_intercity_buses(
                IntercityBusSearchQuery(
                    origin="Oakland",
                    destination="Berkeley",
                    travel_date=date.today() + timedelta(days=2),
                )
            )
        )
    assert exc_info.value.category == ProviderErrorCategory.NOT_IMPLEMENTED


def test_bus_error_mapping_timeout_and_rate_limit():
    reg = _registry_with_bus_secrets()

    def timeout_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(408)

    apify = get_bus_adapter("apify", registry=reg, transport=httpx.MockTransport(timeout_handler))
    with pytest.raises(ProviderTimeoutError):
        asyncio.run(apify.verify_connectivity())
    assert apify.provider.get_health().verified_live is False

    def rate_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"retry-after": "30"})

    tl = get_bus_adapter("transitland", registry=reg, transport=httpx.MockTransport(rate_handler))
    with pytest.raises(ProviderRateLimitError) as rl_exc:
        asyncio.run(tl.verify_connectivity())
    assert rl_exc.value.metadata["retry_after_seconds"] == 30.0
    assert tl.provider.get_health().verified_live is False

