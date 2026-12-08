from typing import Dict, Optional, Type

import httpx

from app.services.providers import ProviderNotFoundError, ProviderRegistry, get_provider_registry
from app.services.weather.adapters import OpenMeteoWeatherAdapter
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

WEATHER_ADAPTER_CLASSES: Dict[str, Type[BaseWeatherAdapter]] = {
    "open_meteo": OpenMeteoWeatherAdapter,
}


def get_weather_adapter(
    provider_id: str = "open_meteo",
    registry: Optional[ProviderRegistry] = None,
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> BaseWeatherAdapter:
    """Instantiate a weather adapter backed by ProviderRegistry."""
    reg = registry or get_provider_registry()
    adapter_cls = WEATHER_ADAPTER_CLASSES.get(provider_id)
    if adapter_cls is None:
        raise ProviderNotFoundError(provider_id)
    provider = reg.get(provider_id)
    return adapter_cls(provider=provider, transport=transport)


__all__ = [
    "BaseWeatherAdapter",
    "CurrentWeather",
    "DailyForecastPoint",
    "HourlyForecastPoint",
    "OpenMeteoWeatherAdapter",
    "WEATHER_ADAPTER_CLASSES",
    "WeatherCapability",
    "WeatherConnectivityResult",
    "WeatherForecastQuery",
    "WeatherForecastResult",
    "get_weather_adapter",
]

