from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx

from app.services.flights.models import (
    AircraftStateRecord,
    AircraftTrackingQuery,
    FlightCapability,
    FlightOffer,
    FlightOfferQuery,
    FlightScheduleQuery,
    FlightScheduleRecord,
    FlightStatusQuery,
    ProviderConnectivityResult,
)
from app.services.providers.base import BaseProvider
from app.services.providers.exceptions import (
    ProviderConfigurationError,
    ProviderDisabledError,
    ProviderError,
    ProviderErrorCategory,
)
from app.services.providers.resilience import (
    execute_resilient_http_json,
    map_http_status_error,
)


class BaseFlightAdapter(ABC):
    """Common contract for all flight provider adapters backed by ProviderRegistry."""

    provider_id: str
    base_url: str
    documentation_url: str
    supported_capabilities: Tuple[FlightCapability, ...]

    def __init__(
        self,
        provider: BaseProvider,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.provider = provider
        self._transport = transport

    def supports(self, capability: FlightCapability) -> bool:
        """Return True if this provider supports the requested flight-data capability."""
        return capability in self.supported_capabilities

    def _ensure_ready(self) -> None:
        """Validate provider enablement and credential readiness prior to I/O."""
        if not self.provider.is_enabled:
            raise ProviderDisabledError(self.provider.provider_id)
        validation = self.provider.validate_configuration()
        if not validation.valid:
            detail = "; ".join(validation.issues) or "Invalid provider configuration."
            raise ProviderConfigurationError(self.provider.provider_id, detail)

    def _get_required_secret(self, env_var: str) -> str:
        """Retrieve a required credential safely for outbound auth only."""
        value = self.provider._get_credential(env_var)
        if not value:
            raise ProviderConfigurationError(
                self.provider.provider_id,
                f"Missing required credential '{env_var}'.",
            )
        return value

    def _extract_rate_limit_headers(self, headers: httpx.Headers) -> Dict[str, Any]:
        """Extract standard rate-limit header values when present."""
        interesting = (
            "ratelimit-limit",
            "ratelimit-remaining",
            "ratelimit-reset",
            "x-rate-limit-remaining",
            "x-rate-limit-retry-after-seconds",
            "retry-after",
        )
        extracted: Dict[str, Any] = {}
        for key in interesting:
            if key in headers:
                extracted[key] = headers[key]
        return extracted

    def _map_http_status_error(self, response: httpx.Response) -> ProviderError:
        """Map non-2xx HTTP status codes into the unified provider error taxonomy."""
        return map_http_status_error(
            self.provider.provider_id,
            response,
            timeout_seconds=self.provider.timeout_seconds,
        )

    async def _request_json(
        self,
        method: str,
        url: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        form_data: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Any, httpx.Headers, float]:
        """Execute HTTP request with timeouts, Retry-After backoff, and circuit breaker (never caches live fares/status)."""
        self._ensure_ready()
        return await execute_resilient_http_json(
            self.provider,
            method,
            url,
            transport=self._transport,
            params=params,
            headers=headers,
            json_body=json_body,
            form_data=form_data,
            cache=None,
            cache_ttl_seconds=0.0,
        )

    def _require_capability(self, capability: FlightCapability) -> None:
        if not self.supports(capability):
            raise ProviderError(
                provider_id=self.provider.provider_id,
                message=(
                    f"Provider '{self.provider.provider_id}' does not support "
                    f"'{capability.value}'."
                ),
                category=ProviderErrorCategory.NOT_IMPLEMENTED,
                retryable=False,
            )

    @abstractmethod
    async def verify_connectivity(self) -> ProviderConnectivityResult:
        """Perform an explicit API check to verify configuration and live connectivity."""

    async def search_offers(self, query: FlightOfferQuery) -> List[FlightOffer]:
        self._require_capability(FlightCapability.COMMERCIAL_OFFERS)
        raise ProviderError(
            provider_id=self.provider.provider_id,
            message="Commercial offer search not implemented.",
            category=ProviderErrorCategory.NOT_IMPLEMENTED,
        )

    async def search_schedules(self, query: FlightScheduleQuery) -> List[FlightScheduleRecord]:
        self._require_capability(FlightCapability.FLIGHT_SCHEDULES)
        raise ProviderError(
            provider_id=self.provider.provider_id,
            message="Schedule search not implemented.",
            category=ProviderErrorCategory.NOT_IMPLEMENTED,
        )

    async def get_flight_status(self, query: FlightStatusQuery) -> List[FlightScheduleRecord]:
        self._require_capability(FlightCapability.FLIGHT_STATUS)
        raise ProviderError(
            provider_id=self.provider.provider_id,
            message="Flight status lookup not implemented.",
            category=ProviderErrorCategory.NOT_IMPLEMENTED,
        )

    async def track_aircraft(self, query: AircraftTrackingQuery) -> List[AircraftStateRecord]:
        self._require_capability(FlightCapability.AIRCRAFT_TRACKING)
        raise ProviderError(
            provider_id=self.provider.provider_id,
            message="Aircraft tracking not implemented.",
            category=ProviderErrorCategory.NOT_IMPLEMENTED,
        )

    @staticmethod
    def _now_utc() -> datetime:
        return datetime.now(timezone.utc)

