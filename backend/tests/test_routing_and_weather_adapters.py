import asyncio

import httpx
import pytest
from pydantic import ValidationError

from app.services.providers import (
    ProviderAuthenticationError,
    ProviderCategory,
    ProviderConfigurationError,
    ProviderError,
    ProviderErrorCategory,
    ProviderRateLimitError,
    ProviderStatus,
    ProviderTimeoutError,
    create_default_registry,
)
from app.services.routing import (
    DirectionsQuery,
    GeoCoordinate,
    GeocodeQuery,
    MatrixQuery,
    RoutingCapability,
    TravelProfile,
    get_routing_adapter,
)
from app.services.weather import (
    WeatherCapability,
    WeatherForecastQuery,
    get_weather_adapter,
)


def _registry_heigit_only():
    return create_default_registry(
        env_override={"HEIGIT_API_KEY": "heigit_dummy_secret_token"}
    )


def _registry_both_routing():
    return create_default_registry(
        env_override={
            "HEIGIT_API_KEY": "heigit_dummy_secret_token",
            "OPENROUTESERVICE_API_KEY": "ors_dummy_secret_token",
        }
    )


def test_heigit_directions_matrix_geocode_and_fallback_mocked():
    reg = _registry_heigit_only()

    # Fallback selects heigit and excludes openrouteservice when OPENROUTESERVICE_API_KEY is missing
    candidates = [p.provider_id for p in reg.get_fallback_candidates(ProviderCategory.MAPS_AND_ROUTING)]
    assert candidates == ["heigit"]

    ors_missing = get_routing_adapter("openrouteservice", registry=reg)
    with pytest.raises(ProviderConfigurationError):
        asyncio.run(ors_missing.verify_connectivity())
    assert ors_missing.provider.get_health().status == ProviderStatus.MISSING_CREDENTIALS

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/geocode/search":
            assert request.url.params["api_key"] == "heigit_dummy_secret_token"
            return httpx.Response(
                200,
                json={
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "geometry": {"type": "Point", "coordinates": [73.8278, 15.4909]},
                            "properties": {"label": "Panaji, Goa, India", "name": "Panaji", "country": "India"},
                        }
                    ],
                },
            )

        assert request.headers["authorization"] == "heigit_dummy_secret_token"
        if request.method == "GET" and request.url.path == "/openrouteservice/v2/directions/driving-car/geojson":
            return httpx.Response(200, json={"type": "FeatureCollection", "features": []})

        if request.method == "POST" and request.url.path == "/openrouteservice/v2/directions/foot-walking/geojson":
            return httpx.Response(
                200,
                json={
                    "type": "FeatureCollection",
                    "bbox": [73.75, 15.49, 73.83, 15.56],
                    "features": [
                        {
                            "type": "Feature",
                            "geometry": {
                                "type": "LineString",
                                "coordinates": [[73.755, 15.555], [73.8278, 15.4909]],
                            },
                            "properties": {
                                "summary": {"distance": 11400.5, "duration": 8120.0},
                                "segments": [
                                    {
                                        "steps": [
                                            {
                                                "instruction": "Head south on Calangute Rd",
                                                "distance": 450.0,
                                                "duration": 320.0,
                                                "name": "Calangute Rd",
                                            }
                                        ]
                                    }
                                ],
                            },
                        }
                    ],
                },
            )

        if request.method == "POST" and request.url.path == "/openrouteservice/v2/matrix/driving-car":
            return httpx.Response(
                200,
                json={
                    "durations": [[0.0, 1250.5], [1280.0, 0.0]],
                    "distances": [[0.0, 11400.5], [11500.0, 0.0]],
                },
            )
        return httpx.Response(404)

    heigit = get_routing_adapter("heigit", registry=reg, transport=httpx.MockTransport(handler))
    assert heigit.provider.get_health().status == ProviderStatus.CONFIGURED_UNVERIFIED

    conn = asyncio.run(heigit.verify_connectivity())
    assert conn.verified_live is True
    assert conn.status == ProviderStatus.HEALTHY
    assert "heigit_dummy_secret_token" not in conn.model_dump_json()

    route = asyncio.run(
        heigit.get_directions(
            DirectionsQuery(
                waypoints=[
                    GeoCoordinate(latitude=15.555, longitude=73.755),
                    GeoCoordinate(latitude=15.4909, longitude=73.8278),
                ],
                profile=TravelProfile.FOOT_WALKING,
            )
        )
    )
    assert route.profile == TravelProfile.FOOT_WALKING
    assert route.distance_meters == 11400.5
    assert route.duration_seconds == 8120.0
    assert len(route.geometry_coordinates) == 2
    assert route.steps[0].name == "Calangute Rd"

    matrix = asyncio.run(
        heigit.get_distance_matrix(
            MatrixQuery(
                locations=[
                    GeoCoordinate(latitude=15.555, longitude=73.755),
                    GeoCoordinate(latitude=15.4909, longitude=73.8278),
                ]
            )
        )
    )
    assert matrix.durations_seconds[0][1] == 1250.5
    assert matrix.distances_meters[0][1] == 11400.5

    places = asyncio.run(heigit.geocode(GeocodeQuery(text="Panaji, Goa")))
    assert len(places) == 1
    assert places[0].coordinates.latitude == 15.4909
    assert heigit.supports(RoutingCapability.ISOCHRONES) is False


def test_openrouteservice_adapter_when_configured_mocked():
    reg = _registry_both_routing()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "ors_dummy_secret_token"
        assert request.url.host == "api.openrouteservice.org"
        return httpx.Response(200, json={"type": "FeatureCollection", "features": []})

    ors = get_routing_adapter("openrouteservice", registry=reg, transport=httpx.MockTransport(handler))
    conn = asyncio.run(ors.verify_connectivity())
    assert conn.verified_live is True
    assert "ors_dummy_secret_token" not in conn.model_dump_json()


def test_open_meteo_keyless_forecast_and_wmo_codes_mocked():
    # Empty env_override proves Open-Meteo requires zero API keys
    reg = create_default_registry(env_override={})
    weather = get_weather_adapter("open_meteo", registry=reg)

    assert weather.provider.has_credentials() is True
    assert weather.provider.get_health().status == ProviderStatus.CONFIGURED_UNVERIFIED
    assert weather.supports(WeatherCapability.CURRENT_WEATHER)
    assert weather.supports(WeatherCapability.HOURLY_FORECAST)
    assert weather.supports(WeatherCapability.DAILY_FORECAST)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/forecast"
        assert "apikey" not in request.url.params
        assert "api_key" not in request.url.params

        if request.url.params.get("forecast_days") == "1":
            return httpx.Response(
                200,
                json={"latitude": 28.625, "longitude": 77.25, "current": {"temperature_2m": 24.5, "weather_code": 0}},
            )

        return httpx.Response(
            200,
            json={
                "latitude": 15.5,
                "longitude": 73.8,
                "timezone": "Asia/Kolkata",
                "elevation": 12.0,
                "current": {
                    "time": "2026-12-07T12:00",
                    "temperature_2m": 29.4,
                    "precipitation": 0.0,
                    "wind_speed_10m": 11.2,
                    "relative_humidity_2m": 65,
                    "weather_code": 1,
                },
                "hourly": {
                    "time": ["2026-12-07T12:00", "2026-12-07T13:00"],
                    "temperature_2m": [29.4, 30.1],
                    "precipitation": [0.0, 0.2],
                    "precipitation_probability": [5, 20],
                    "wind_speed_10m": [11.2, 13.0],
                    "weather_code": [1, 63],
                },
                "daily": {
                    "time": ["2026-12-07"],
                    "temperature_2m_max": [31.5],
                    "temperature_2m_min": [22.0],
                    "precipitation_sum": [1.4],
                    "wind_speed_10m_max": [16.5],
                    "weather_code": [63],
                },
            },
        )

    adapter = get_weather_adapter("open_meteo", registry=reg, transport=httpx.MockTransport(handler))
    conn = asyncio.run(adapter.verify_connectivity())
    assert conn.verified_live is True
    assert conn.status == ProviderStatus.HEALTHY

    forecast = asyncio.run(
        adapter.get_forecast(WeatherForecastQuery(latitude=15.5, longitude=73.8, forecast_days=5))
    )
    assert forecast.advisories_supported is False
    assert forecast.current is not None
    assert forecast.current.weather_description == "Mainly clear"
    assert len(forecast.hourly) == 2
    assert forecast.hourly[1].weather_description == "Moderate rain"
    assert len(forecast.daily) == 1
    assert forecast.daily[0].temp_max_c == 31.5

    # Open-Meteo max forecast horizon is 16 days
    with pytest.raises(ValidationError):
        WeatherForecastQuery(latitude=15.5, longitude=73.8, forecast_days=20)


def test_routing_and_weather_error_handling():
    reg = _registry_heigit_only()

    def auth_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(403)

    heigit = get_routing_adapter("heigit", registry=reg, transport=httpx.MockTransport(auth_handler))
    with pytest.raises(ProviderAuthenticationError):
        asyncio.run(heigit.verify_connectivity())
    assert heigit.provider.get_health().verified_live is False

    def rate_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"retry-after": "60"})

    weather_rl = get_weather_adapter(
        "open_meteo",
        registry=create_default_registry(env_override={}),
        transport=httpx.MockTransport(rate_handler),
    )
    with pytest.raises(ProviderRateLimitError):
        asyncio.run(weather_rl.verify_connectivity())
    assert weather_rl.provider.get_health().verified_live is False

    def error_json_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"error": True, "reason": "Invalid coordinate"})

    weather_err = get_weather_adapter(
        "open_meteo",
        registry=create_default_registry(env_override={}),
        transport=httpx.MockTransport(error_json_handler),
    )
    with pytest.raises(ProviderError) as err_exc:
        asyncio.run(weather_err.verify_connectivity())
    assert err_exc.value.category == ProviderErrorCategory.INVALID_RESPONSE

    def timeout_handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout")

    heigit_to = get_routing_adapter(
        "heigit",
        registry=_registry_heigit_only(),
        transport=httpx.MockTransport(timeout_handler),
    )
    with pytest.raises(ProviderTimeoutError):
        asyncio.run(heigit_to.verify_connectivity())
    assert heigit_to.provider.get_health().verified_live is False

