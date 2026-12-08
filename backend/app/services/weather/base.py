from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional, Tuple

import httpx

from app.services.providers.base import BaseProvider
from app.services.providers.exceptions import (
    ProviderConfigurationError,
    ProviderDisabledError,
)
from app.services.providers.resilience import execute_resilient_http_json
from app.services.weather.models import (
    WeatherCapability,
    WeatherConnectivityResult,
    WeatherForecastQuery,
    WeatherForecastResult,
)


class BaseWeatherAdapter(ABC):
    """Common contract for weather provider adapters backed by ProviderRegistry."""

    provider_id: str
    base_url: str
    documentation_url: str
    supported_capabilities: Tuple[WeatherCapability, ...]

    def __init__(
        self,
        provider: BaseProvider,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.provider = provider
        self._transport = transport

    def supports(self, capability: WeatherCapability) -> bool:
        return capability in self.supported_capabilities

    def _ensure_ready(self) -> None:
        if not self.provider.is_enabled:
            raise ProviderDisabledError(self.provider.provider_id)
        validation = self.provider.validate_configuration()
        if not validation.valid:
            detail = "; ".join(validation.issues) or "Invalid provider configuration."
            raise ProviderConfigurationError(self.provider.provider_id, detail)

    async def _request_json(
        self,
        method: str,
        url: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        cache_ttl_seconds: float = 0.0,
        cacheable: Optional[bool] = None,
        response_validator: Optional[Callable[[Any], None]] = None,
    ) -> Tuple[Any, httpx.Headers, float]:
        self._ensure_ready()
        return await execute_resilient_http_json(
            self.provider,
            method,
            url,
            transport=self._transport,
            params=params,
            cache=self.provider.get_response_cache(),
            cache_ttl_seconds=cache_ttl_seconds,
            cacheable=cacheable,
            response_validator=response_validator,
        )

    @abstractmethod
    async def verify_connectivity(self) -> WeatherConnectivityResult:
        """Verify live weather API reachability."""

    @abstractmethod
    async def get_forecast(self, query: WeatherForecastQuery) -> WeatherForecastResult:
        """Fetch current, hourly, and/or daily forecast data."""

    @staticmethod
    def _now_utc() -> datetime:
        return datetime.now(timezone.utc)

