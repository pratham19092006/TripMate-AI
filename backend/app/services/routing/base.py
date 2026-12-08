from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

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
from app.services.routing.models import (
    DirectionsQuery,
    DistanceMatrixResult,
    GeocodeQuery,
    GeocodeResult,
    MatrixQuery,
    RouteResult,
    RoutingCapability,
    RoutingConnectivityResult,
)


class BaseRoutingAdapter(ABC):
    """Common contract for maps and routing adapters backed by ProviderRegistry."""

    provider_id: str
    base_url: str
    documentation_url: str
    supported_capabilities: Tuple[RoutingCapability, ...]

    def __init__(
        self,
        provider: BaseProvider,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.provider = provider
        self._transport = transport

    def supports(self, capability: RoutingCapability) -> bool:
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
            headers=headers,
            json_body=json_body,
            cache=self.provider.get_response_cache(),
            cache_ttl_seconds=cache_ttl_seconds,
            cacheable=cacheable,
            response_validator=response_validator,
        )

    def _require_capability(self, capability: RoutingCapability) -> None:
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
    async def verify_connectivity(self) -> RoutingConnectivityResult:
        """Verify routing provider credentials and live API connectivity."""

    async def get_directions(self, query: DirectionsQuery) -> RouteResult:
        self._require_capability(RoutingCapability.DIRECTIONS)
        raise ProviderError(
            provider_id=self.provider.provider_id,
            message="Directions not implemented.",
            category=ProviderErrorCategory.NOT_IMPLEMENTED,
        )

    async def get_distance_matrix(self, query: MatrixQuery) -> DistanceMatrixResult:
        self._require_capability(RoutingCapability.DISTANCE_MATRIX)
        raise ProviderError(
            provider_id=self.provider.provider_id,
            message="Distance matrix not implemented.",
            category=ProviderErrorCategory.NOT_IMPLEMENTED,
        )

    async def geocode(self, query: GeocodeQuery) -> List[GeocodeResult]:
        self._require_capability(RoutingCapability.GEOCODING)
        raise ProviderError(
            provider_id=self.provider.provider_id,
            message="Geocoding not implemented.",
            category=ProviderErrorCategory.NOT_IMPLEMENTED,
        )

    @staticmethod
    def _now_utc() -> datetime:
        return datetime.now(timezone.utc)

