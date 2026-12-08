from typing import Any, Dict, List, Optional

from app.services.providers.exceptions import ProviderError, ProviderErrorCategory
from app.services.weather.base import BaseWeatherAdapter
from app.services.weather.models import (
    CurrentWeather,
    DailyForecastPoint,
    HourlyForecastPoint,
    WeatherCapability,
    WeatherConnectivityResult,
    WeatherForecastQuery,
    WeatherForecastResult,
)

# Official WMO Weather Interpretation Codes (WW) used by Open-Meteo
_WMO_CODES: Dict[int, str] = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    56: "Light freezing drizzle",
    57: "Dense freezing drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    66: "Light freezing rain",
    67: "Heavy freezing rain",
    71: "Slight snowfall",
    73: "Moderate snowfall",
    75: "Heavy snowfall",
    77: "Snow grains",
    80: "Slight rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    85: "Slight snow showers",
    86: "Heavy snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with slight hail",
    99: "Thunderstorm with heavy hail",
}


def _describe_wmo_code(code: Optional[int]) -> Optional[str]:
    if code is None:
        return None
    return _WMO_CODES.get(code, f"WMO code {code}")


def _safe_index(arr: Optional[List[Any]], idx: int) -> Any:
    if not isinstance(arr, list) or idx >= len(arr):
        return None
    return arr[idx]


class OpenMeteoWeatherAdapter(BaseWeatherAdapter):
    """Open-Meteo free keyless Forecast API v1 adapter."""

    provider_id = "open_meteo"
    base_url = "https://api.open-meteo.com/v1"
    documentation_url = "https://open-meteo.com/en/docs"
    supported_capabilities = (
        WeatherCapability.CURRENT_WEATHER,
        WeatherCapability.HOURLY_FORECAST,
        WeatherCapability.DAILY_FORECAST,
    )

    def _raise_if_error_payload(self, payload: Any) -> None:
        if isinstance(payload, dict) and payload.get("error"):
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message=str(payload.get("reason") or "Open-Meteo returned an error."),
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

    async def verify_connectivity(self) -> WeatherConnectivityResult:
        """Verify keyless Open-Meteo /v1/forecast reachability."""
        payload, _, latency_ms = await self._request_json(
            "GET",
            f"{self.base_url}/forecast",
            params={
                "latitude": 28.6139,
                "longitude": 77.2090,
                "current": "temperature_2m,weather_code",
                "forecast_days": 1,
            },
        )
        self._raise_if_error_payload(payload)

        if not isinstance(payload, dict) or "latitude" not in payload:
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected Open-Meteo /v1/forecast payload.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        health = self.provider.record_verified_success()
        return WeatherConnectivityResult(
            provider_id=self.provider.provider_id,
            verified_live=True,
            status=health.status,
            endpoint_checked="/v1/forecast?forecast_days=1",
            latency_ms=latency_ms,
            message="Open-Meteo Forecast API (keyless) verified.",
            rate_limit_info={"tier": "free_non_commercial", "daily_limit": 10000},
            checked_at=self._now_utc(),
        )

    async def get_forecast(self, query: WeatherForecastQuery) -> WeatherForecastResult:
        """Fetch current, hourly, and/or daily forecast from Open-Meteo /v1/forecast."""
        params: Dict[str, Any] = {
            "latitude": query.latitude,
            "longitude": query.longitude,
            "forecast_days": query.forecast_days,
            "timezone": query.timezone,
        }
        if query.include_current:
            params["current"] = (
                "temperature_2m,precipitation,wind_speed_10m,relative_humidity_2m,weather_code"
            )
        if query.include_hourly:
            params["hourly"] = (
                "temperature_2m,precipitation,precipitation_probability,wind_speed_10m,weather_code"
            )
        if query.include_daily:
            params["daily"] = (
                "temperature_2m_max,temperature_2m_min,precipitation_sum,wind_speed_10m_max,weather_code"
            )

        resilience_cfg = getattr(self.provider, "resilience_config", None)
        weather_ttl = resilience_cfg.cache_weather_ttl_seconds if resilience_cfg else 600.0
        payload, _, _ = await self._request_json(
            "GET",
            f"{self.base_url}/forecast",
            params=params,
            cache_ttl_seconds=weather_ttl,
            response_validator=self._raise_if_error_payload,
        )
        self._raise_if_error_payload(payload)

        if not isinstance(payload, dict):
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected Open-Meteo response type.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        self.provider.record_verified_success()

        current_obj: Optional[CurrentWeather] = None
        if isinstance(payload.get("current"), dict):
            cur = payload["current"]
            wcode = cur.get("weather_code")
            current_obj = CurrentWeather(
                observed_at=cur.get("time"),
                temperature_c=cur.get("temperature_2m"),
                precipitation_mm=cur.get("precipitation"),
                wind_speed_kmh=cur.get("wind_speed_10m"),
                relative_humidity_percent=cur.get("relative_humidity_2m"),
                weather_code=wcode,
                weather_description=_describe_wmo_code(wcode),
            )

        hourly_points: List[HourlyForecastPoint] = []
        if isinstance(payload.get("hourly"), dict):
            hr = payload["hourly"]
            times = hr.get("time") or []
            for idx, timestamp in enumerate(times):
                wcode = _safe_index(hr.get("weather_code"), idx)
                hourly_points.append(
                    HourlyForecastPoint(
                        time=str(timestamp),
                        temperature_c=_safe_index(hr.get("temperature_2m"), idx),
                        precipitation_mm=_safe_index(hr.get("precipitation"), idx),
                        precipitation_probability_percent=_safe_index(
                            hr.get("precipitation_probability"), idx
                        ),
                        wind_speed_kmh=_safe_index(hr.get("wind_speed_10m"), idx),
                        weather_code=wcode,
                        weather_description=_describe_wmo_code(wcode),
                    )
                )

        daily_points: List[DailyForecastPoint] = []
        if isinstance(payload.get("daily"), dict):
            dy = payload["daily"]
            dates = dy.get("time") or []
            for idx, day_str in enumerate(dates):
                wcode = _safe_index(dy.get("weather_code"), idx)
                daily_points.append(
                    DailyForecastPoint(
                        date=str(day_str),
                        temp_max_c=_safe_index(dy.get("temperature_2m_max"), idx),
                        temp_min_c=_safe_index(dy.get("temperature_2m_min"), idx),
                        precipitation_sum_mm=_safe_index(dy.get("precipitation_sum"), idx),
                        wind_speed_max_kmh=_safe_index(dy.get("wind_speed_10m_max"), idx),
                        weather_code=wcode,
                        weather_description=_describe_wmo_code(wcode),
                    )
                )

        return WeatherForecastResult(
            provider_id=self.provider.provider_id,
            latitude=float(payload.get("latitude", query.latitude)),
            longitude=float(payload.get("longitude", query.longitude)),
            timezone=payload.get("timezone"),
            elevation_m=payload.get("elevation"),
            current=current_obj,
            hourly=hourly_points,
            daily=daily_points,
            advisories_supported=False,
        )

