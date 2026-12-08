from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx

from app.services.buses.models import (
    BusCapability,
    BusConnectivityResult,
    BusOperatorInfo,
    GtfsRealtimeFeedRecord,
    IntercityBusSearchQuery,
    IntercityBusTrip,
    PublicTransitDepartureRecord,
    PublicTransitQuery,
    PublicTransitRouteRecord,
    PublicTransitStopRecord,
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


class BaseBusAdapter(ABC):
    """Common contract for bus and public-transit provider adapters."""

    provider_id: str
    base_url: str
    documentation_url: str
    supported_capabilities: Tuple[BusCapability, ...]

    def __init__(
        self,
        provider: BaseProvider,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.provider = provider
        self._transport = transport

    def supports(self, capability: BusCapability) -> bool:
        """Return True if this provider supports the requested bus/transit capability."""
        return capability in self.supported_capabilities

    def _ensure_ready(self) -> None:
        if not self.provider.is_enabled:
            raise ProviderDisabledError(self.provider.provider_id)
        validation = self.provider.validate_configuration()
        if not validation.valid:
            detail = "; ".join(validation.issues) or "Invalid provider configuration."
            raise ProviderConfigurationError(self.provider.provider_id, detail)

    def _get_required_secret(self, env_var: str) -> str:
        value = self.provider._get_credential(env_var)
        if not value:
            raise ProviderConfigurationError(
                self.provider.provider_id,
                f"Missing required credential '{env_var}'.",
            )
        return value

    def _extract_rate_limit_headers(self, headers: httpx.Headers) -> Dict[str, Any]:
        keys = (
            "ratelimit-limit",
            "ratelimit-remaining",
            "ratelimit-reset",
            "x-ratelimit-limit",
            "x-ratelimit-remaining",
            "retry-after",
        )
        return {k: headers[k] for k in keys if k in headers}

    def _map_http_status_error(self, response: httpx.Response) -> ProviderError:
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
    ) -> Tuple[Any, httpx.Headers, float]:
        self._ensure_ready()
        return await execute_resilient_http_json(
            self.provider,
            method,
            url,
            transport=self._transport,
            params=params,
            headers=headers,
            json_body=json_body,
            cache=None,
            cache_ttl_seconds=0.0,
        )

    def _require_capability(self, capability: BusCapability) -> None:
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
    async def verify_connectivity(self) -> BusConnectivityResult:
        """Verify provider credentials and live API connectivity."""

    async def search_intercity_buses(
        self, query: IntercityBusSearchQuery
    ) -> List[IntercityBusTrip]:
        self._require_capability(BusCapability.INTERCITY_BUS_SEARCH)
        raise ProviderError(
            provider_id=self.provider.provider_id,
            message="Intercity bus search not implemented.",
            category=ProviderErrorCategory.NOT_IMPLEMENTED,
        )

    async def search_operators(self, name_query: str = "", limit: int = 20) -> List[BusOperatorInfo]:
        self._require_capability(BusCapability.BUS_OPERATORS)
        raise ProviderError(
            provider_id=self.provider.provider_id,
            message="Operator lookup not implemented.",
            category=ProviderErrorCategory.NOT_IMPLEMENTED,
        )

    async def search_public_transit_routes(
        self, query: PublicTransitQuery
    ) -> List[PublicTransitRouteRecord]:
        self._require_capability(BusCapability.PUBLIC_TRANSIT_GTFS)
        raise ProviderError(
            provider_id=self.provider.provider_id,
            message="Public transit route search not implemented.",
            category=ProviderErrorCategory.NOT_IMPLEMENTED,
        )

    async def search_public_transit_stops(
        self, query: PublicTransitQuery
    ) -> List[PublicTransitStopRecord]:
        self._require_capability(BusCapability.PUBLIC_TRANSIT_GTFS)
        raise ProviderError(
            provider_id=self.provider.provider_id,
            message="Public transit stop search not implemented.",
            category=ProviderErrorCategory.NOT_IMPLEMENTED,
        )

    async def get_stop_departures(
        self, query: PublicTransitQuery
    ) -> List[PublicTransitDepartureRecord]:
        self._require_capability(BusCapability.PUBLIC_TRANSIT_GTFS)
        raise ProviderError(
            provider_id=self.provider.provider_id,
            message="Stop departures lookup not implemented.",
            category=ProviderErrorCategory.NOT_IMPLEMENTED,
        )

    async def list_gtfs_rt_feeds(self, limit: int = 20) -> List[GtfsRealtimeFeedRecord]:
        self._require_capability(BusCapability.PUBLIC_TRANSIT_GTFS)
        raise ProviderError(
            provider_id=self.provider.provider_id,
            message="GTFS-RT feed discovery not implemented.",
            category=ProviderErrorCategory.NOT_IMPLEMENTED,
        )

    @staticmethod
    def _now_utc() -> datetime:
        return datetime.now(timezone.utc)

