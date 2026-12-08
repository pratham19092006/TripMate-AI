from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from app.services.providers.health import ProviderStatus


class WeatherCapability(str, Enum):
    """Supported weather forecast capabilities."""

    CURRENT_WEATHER = "current_weather"
    HOURLY_FORECAST = "hourly_forecast"
    DAILY_FORECAST = "daily_forecast"


class WeatherForecastQuery(BaseModel):
    """Geographic weather forecast query (Open-Meteo supports up to 16 forecast days)."""

    latitude: float = Field(..., ge=-90.0, le=90.0)
    longitude: float = Field(..., ge=-180.0, le=180.0)
    forecast_days: int = Field(default=7, ge=1, le=16)
    timezone: str = Field(default="auto")
    include_current: bool = True
    include_hourly: bool = True
    include_daily: bool = True


class CurrentWeather(BaseModel):
    """Current observed/modeled conditions at coordinates."""

    observed_at: Optional[str] = None
    temperature_c: Optional[float] = None
    precipitation_mm: Optional[float] = None
    wind_speed_kmh: Optional[float] = None
    relative_humidity_percent: Optional[float] = None
    weather_code: Optional[int] = None
    weather_description: Optional[str] = None


class HourlyForecastPoint(BaseModel):
    """Hourly weather forecast data point."""

    time: str
    temperature_c: Optional[float] = None
    precipitation_mm: Optional[float] = None
    precipitation_probability_percent: Optional[float] = None
    wind_speed_kmh: Optional[float] = None
    weather_code: Optional[int] = None
    weather_description: Optional[str] = None


class DailyForecastPoint(BaseModel):
    """Daily weather forecast summary."""

    date: str
    temp_max_c: Optional[float] = None
    temp_min_c: Optional[float] = None
    precipitation_sum_mm: Optional[float] = None
    wind_speed_max_kmh: Optional[float] = None
    weather_code: Optional[int] = None
    weather_description: Optional[str] = None


class WeatherForecastResult(BaseModel):
    """Normalized weather forecast response (kept separate from routing data)."""

    provider_id: str
    latitude: float
    longitude: float
    timezone: Optional[str] = None
    elevation_m: Optional[float] = None
    current: Optional[CurrentWeather] = None
    hourly: List[HourlyForecastPoint] = Field(default_factory=list)
    daily: List[DailyForecastPoint] = Field(default_factory=list)
    advisories_supported: bool = False


class WeatherConnectivityResult(BaseModel):
    """Result of an explicit weather API connectivity check."""

    provider_id: str
    verified_live: bool
    status: ProviderStatus
    endpoint_checked: str
    latency_ms: Optional[float] = None
    message: str
    rate_limit_info: Dict[str, Any] = Field(default_factory=dict)
    checked_at: datetime

