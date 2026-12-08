import asyncio
from datetime import date, timedelta

import httpx
import pytest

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
from app.services.trains import (
    StationInfoQuery,
    TrainAvailabilityQuery,
    TrainCapability,
    TrainFareQuery,
    TrainLiveStatusQuery,
    TrainRouteQuery,
    TrainScheduleQuery,
    get_train_adapter,
)


def _registry_with_train_secrets():
    return create_default_registry(
        env_override={
            "RAILCORE_API_KEY": "rk_live_dummy_secret",
            "RAILRADAR_API_KEY": "rg_dummy_secret",
        }
    )


def test_railcore_connectivity_and_all_supported_capabilities_mocked():
    reg = _registry_with_train_secrets()

    def handler(request: httpx.Request) -> httpx.Response:
        # Must send strictly one auth header
        assert request.headers["x-railcore-key"] == "rk_live_dummy_secret"
        assert "authorization" not in request.headers

        path = request.url.path
        if path == "/v1/trains/search":
            return httpx.Response(200, json={"success": True, "data": [{"train_number": "12951"}]})
        if path == "/v1/routes/trains":
            assert request.url.params["from"] == "NDLS"
            assert request.url.params["to"] == "MMCT"
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "from_station_code": "NDLS",
                        "to_station_code": "MMCT",
                        "trains": [
                            {
                                "train_number": "12952",
                                "train_name": "Mumbai Rajdhani",
                                "departure_time": "16:55",
                                "arrival_time": "08:35",
                                "duration": "15h 40m",
                                "running_days": ["MON", "TUE", "WED"],
                                "classes": ["1A", "2A", "3A"],
                            }
                        ],
                    },
                },
            )
        if path == "/v1/trains/12952/schedule":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "train_number": "12952",
                        "train_name": "Mumbai Rajdhani",
                        "stops": [
                            {"station_code": "NDLS", "station_name": "New Delhi", "departure_time": "16:55"},
                            {"station_code": "MMCT", "station_name": "Mumbai Central", "arrival_time": "08:35"},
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
                        "train_number": "12952",
                        "from": "NDLS",
                        "to": "MMCT",
                        "date": "2026-12-20",
                        "class": "3A",
                        "quota": "GN",
                        "classes": [
                            {
                                "class": "3A",
                                "status": "AVAILABLE",
                                "availability_text": "AVAILABLE 42",
                                "available_count": 42,
                                "confirmation_probability": {"percentage": 100, "label": "HIGH"},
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
                        "train_number": "12952",
                        "from": "NDLS",
                        "to": "MMCT",
                        "quota": "GN",
                        "fare_breakdown": [
                            {
                                "class": "3A",
                                "base_fare": 2100,
                                "reservation_charge": 40,
                                "superfast_charge": 45,
                                "gst": 110,
                                "total_fare": 2295,
                            }
                        ],
                    },
                },
            )
        if path == "/v1/trains/12952/live":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "train_number": "12952",
                        "train_name": "Mumbai Rajdhani",
                        "current_station_code": "KOTA",
                        "status_note": "Running on time",
                        "delay_minutes": 0,
                    },
                },
            )
        return httpx.Response(404)

    adapter = get_train_adapter("railcore", registry=reg, transport=httpx.MockTransport(handler))
    assert adapter.provider.get_health().status == ProviderStatus.CONFIGURED_UNVERIFIED

    conn = asyncio.run(adapter.verify_connectivity())
    assert conn.verified_live is True
    assert conn.status == ProviderStatus.HEALTHY
    assert "rk_live_dummy_secret" not in conn.model_dump_json()

    jdate = date.today() + timedelta(days=7)
    routes = asyncio.run(
        adapter.search_trains_between_stations(
            TrainRouteQuery(origin_station="NDLS", destination_station="MMCT", journey_date=jdate)
        )
    )
    assert routes[0].train_number == "12952"
    assert routes[0].available_classes == ["1A", "2A", "3A"]

    sched = asyncio.run(adapter.get_train_schedule(TrainScheduleQuery(train_number="12952")))
    assert len(sched.stops) == 2

    avail = asyncio.run(
        adapter.check_seat_availability(
            TrainAvailabilityQuery(
                train_number="12952",
                origin_station="NDLS",
                destination_station="MMCT",
                journey_date=jdate,
                travel_class="3A",
            )
        )
    )
    assert avail[0].status == "AVAILABLE"
    assert avail[0].available_count == 42

    fares = asyncio.run(
        adapter.get_fare_estimate(
            TrainFareQuery(train_number="12952", origin_station="NDLS", destination_station="MMCT")
        )
    )
    assert fares[0].total_fare == 2295.0
    assert fares[0].currency == "INR"

    live = asyncio.run(adapter.get_live_status(TrainLiveStatusQuery(train_number="12952")))
    assert live.current_station_code == "KOTA"
    assert live.delay_minutes == 0

    assert not adapter.supports(TrainCapability.STATION_INFO)
    with pytest.raises(ProviderError) as exc_info:
        asyncio.run(adapter.get_station_info(StationInfoQuery(station_code="NDLS")))
    assert exc_info.value.category == ProviderErrorCategory.NOT_IMPLEMENTED


def test_railradar_connectivity_and_all_supported_capabilities_mocked():
    reg = _registry_with_train_secrets()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer rg_dummy_secret"
        path = request.url.path

        if path == "/v1/lookup/search/trains":
            return httpx.Response(200, json={"success": True, "data": [{"number": "12919"}]})
        if path == "/v1/trains/between/NDLS/BPL":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "fromStation": "NDLS",
                        "toStation": "BPL",
                        "trains": [
                            {
                                "number": "12919",
                                "name": "Malwa Express",
                                "type": "superfast",
                                "departureTime": "20:30",
                                "arrivalTime": "06:50",
                                "duration": "10h 20m",
                                "runningDays": {"Mon": True, "Tue": True},
                            }
                        ],
                    },
                },
            )
        if path == "/v1/trains/12919":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "number": "12919",
                        "name": "Malwa Express",
                        "stops": [{"stationCode": "NDLS", "departureTime": "20:30"}],
                    },
                },
            )
        if path == "/v1/trains/12919/seats":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "trainNumber": "12919",
                        "class": "3A",
                        "quota": "GN",
                        "availability": [{"date": "2026-12-20", "status": "RAC 5", "currentStatus": "RAC"}],
                    },
                },
            )
        if path == "/v1/trains/12919/fare":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "trainNumber": "12919",
                        "from": "NDLS",
                        "to": "BPL",
                        "fares": [
                            {
                                "classCode": "3A",
                                "className": "Third AC",
                                "totalFare": 1085.0,
                                "fareBreakdown": {"baseFare": 990, "reservationCharge": 40, "gst": 55},
                            }
                        ],
                    },
                },
            )
        if path == "/v1/trains/12919/live":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "trainNo": "12919",
                        "trainName": "Malwa Express",
                        "currentStationCode": "AGC",
                        "statusNote": "Departed Agra Cantt",
                        "delayMinutes": 12,
                        "progress": 42.5,
                        "timeline": [{"stationCode": "AGC", "platform": "2"}],
                    },
                },
            )
        if path == "/v1/stations/NDLS/live":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "stationCode": "NDLS",
                        "stationName": "New Delhi",
                        "trains": [{"trainNumber": "12919", "platform": "9", "delayMinutes": 0}],
                    },
                },
            )
        if path == "/v1/lookup/search/stations":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": [{"code": "NDLS", "name": "New Delhi", "city": "Delhi"}],
                },
            )
        return httpx.Response(404)

    adapter = get_train_adapter("railradar", registry=reg, transport=httpx.MockTransport(handler))
    conn = asyncio.run(adapter.verify_connectivity())
    assert conn.verified_live is True
    assert "rg_dummy_secret" not in conn.model_dump_json()

    jdate = date.today() + timedelta(days=7)
    routes = asyncio.run(
        adapter.search_trains_between_stations(
            TrainRouteQuery(origin_station="NDLS", destination_station="BPL", journey_date=jdate)
        )
    )
    assert routes[0].running_days == ["Mon", "Tue"]

    sched = asyncio.run(adapter.get_train_schedule(TrainScheduleQuery(train_number="12919")))
    assert sched.stops[0].station_code == "NDLS"

    avail = asyncio.run(
        adapter.check_seat_availability(
            TrainAvailabilityQuery(
                train_number="12919",
                origin_station="NDLS",
                destination_station="BPL",
                journey_date=jdate,
            )
        )
    )
    assert avail[0].status == "RAC"

    fares = asyncio.run(
        adapter.get_fare_estimate(
            TrainFareQuery(train_number="12919", origin_station="NDLS", destination_station="BPL")
        )
    )
    assert fares[0].total_fare == 1085.0

    live = asyncio.run(adapter.get_live_status(TrainLiveStatusQuery(train_number="12919")))
    assert live.delay_minutes == 12
    assert live.progress_percent == 42.5

    station_board = asyncio.run(adapter.get_station_info(StationInfoQuery(station_code="NDLS")))
    assert station_board[0].upcoming_trains[0].platform == "9"

    station_search = asyncio.run(adapter.get_station_info(StationInfoQuery(search_query="Delhi")))
    assert station_search[0].station_code == "NDLS"

    with pytest.raises(ProviderConfigurationError):
        asyncio.run(adapter.get_station_info(StationInfoQuery()))


def test_train_error_mapping_and_unverified_on_failure():
    reg = _registry_with_train_secrets()

    def auth_err_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"success": False, "error": {"code": "AMBIGUOUS_API_KEY", "message": "Ambiguous key"}},
        )

    railcore = get_train_adapter(
        "railcore", registry=reg, transport=httpx.MockTransport(auth_err_handler)
    )
    with pytest.raises(ProviderAuthenticationError):
        asyncio.run(railcore.verify_connectivity())
    assert railcore.provider.get_health().status == ProviderStatus.UNAVAILABLE
    assert railcore.provider.get_health().verified_live is False

    def rate_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"retry-after": "60"})

    railradar = get_train_adapter(
        "railradar", registry=reg, transport=httpx.MockTransport(rate_handler)
    )
    with pytest.raises(ProviderRateLimitError) as exc_info:
        asyncio.run(railradar.verify_connectivity())
    assert exc_info.value.metadata["retry_after_seconds"] == 60.0
    assert railradar.provider.get_health().verified_live is False

    def timeout_handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout")

    railcore2 = get_train_adapter(
        "railcore", registry=_registry_with_train_secrets(), transport=httpx.MockTransport(timeout_handler)
    )
    with pytest.raises(ProviderTimeoutError):
        asyncio.run(railcore2.verify_connectivity())
    assert railcore2.provider.get_health().verified_live is False

