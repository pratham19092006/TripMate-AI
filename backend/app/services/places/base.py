from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

from app.services.places.models import (
    AccommodationPlaceRecord,
    AccommodationSearchQuery,
    AttractionSearchQuery,
    PlaceDetailsQuery,
    PlaceGeocodeResult,
    PlaceRecord,
    PlacesCapability,
    PlacesConnectivityResult,
    PlaceSearchQuery,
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


class BasePlacesAdapter(ABC):
    """Common contract for places and accommodation discovery adapters."""

    provider_id: str
    base_url: str
    documentation_url: str
    supported_capabilities: Tuple[PlacesCapability, ...]

    def __init__(
        self,
        provider: BaseProvider,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.provider = provider
        self._transport = transport

    def supports(self, capability: PlacesCapability) -> bool:
        """Return True if this provider supports the requested places capability."""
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
        json_body: Optional[Any] = None,
        headers: Optional[Dict[str, str]] = None,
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
            json_body=json_body,
            headers=headers,
            cache=self.provider.get_response_cache(),
            cache_ttl_seconds=cache_ttl_seconds,
            cacheable=cacheable,
            response_validator=response_validator,
        )

    def _require_capability(self, capability: PlacesCapability) -> None:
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
    async def verify_connectivity(self) -> PlacesConnectivityResult:
        """Verify provider credentials and live API connectivity."""

    async def search_places(self, query: PlaceSearchQuery) -> List[PlaceRecord]:
        self._require_capability(PlacesCapability.ATTRACTION_DISCOVERY)
        raise ProviderError(
            provider_id=self.provider.provider_id,
            message="Place search not implemented.",
            category=ProviderErrorCategory.NOT_IMPLEMENTED,
        )

    async def search_accommodations(
        self, query: AccommodationSearchQuery
    ) -> List[AccommodationPlaceRecord]:
        self._require_capability(PlacesCapability.ACCOMMODATION_DISCOVERY)
        raise ProviderError(
            provider_id=self.provider.provider_id,
            message="Accommodation discovery not implemented.",
            category=ProviderErrorCategory.NOT_IMPLEMENTED,
        )

    async def search_attractions(self, query: AttractionSearchQuery) -> List[PlaceRecord]:
        self._require_capability(PlacesCapability.ATTRACTION_DISCOVERY)
        raise ProviderError(
            provider_id=self.provider.provider_id,
            message="Attraction discovery not implemented.",
            category=ProviderErrorCategory.NOT_IMPLEMENTED,
        )

    async def get_place_details(self, query: PlaceDetailsQuery) -> Optional[PlaceRecord]:
        self._require_capability(PlacesCapability.PLACE_DETAILS)
        raise ProviderError(
            provider_id=self.provider.provider_id,
            message="Place details lookup not implemented.",
            category=ProviderErrorCategory.NOT_IMPLEMENTED,
        )

    async def geocode_location(self, text: str) -> Optional[PlaceGeocodeResult]:
        """Resolve a free-form destination string to coordinates using the places provider."""
        raise ProviderError(
            provider_id=self.provider.provider_id,
            message="Location geocoding not implemented.",
            category=ProviderErrorCategory.NOT_IMPLEMENTED,
        )

    async def check_live_room_availability(self, place_id: str) -> None:
        self._require_capability(PlacesCapability.LIVE_ROOM_AVAILABILITY)

    async def get_live_hotel_rates(self, place_id: str) -> None:
        self._require_capability(PlacesCapability.LIVE_HOTEL_PRICING)

    @staticmethod
    def _now_utc() -> datetime:
        return datetime.now(timezone.utc)

