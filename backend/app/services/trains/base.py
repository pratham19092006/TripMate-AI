from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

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
from app.services.trains.models import (
    StationInfoQuery,
    StationInfoRecord,
    TrainAvailabilityQuery,
    TrainAvailabilityRecord,
    TrainCapability,
    TrainConnectivityResult,
    TrainFareQuery,
    TrainFareRecord,
    TrainLiveStatusQuery,
    TrainLiveStatusRecord,
    TrainRouteQuery,
    TrainScheduleQuery,
    TrainScheduleRecord,
)


class BaseTrainAdapter(ABC):
    """Common contract for train provider adapters backed by ProviderRegistry."""

    provider_id: str
    base_url: str
    documentation_url: str
    supported_capabilities: Tuple[TrainCapability, ...]

    def __init__(
        self,
        provider: BaseProvider,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.provider = provider
        self._transport = transport

    def supports(self, capability: TrainCapability) -> bool:
        """Return True if this provider supports the requested train capability."""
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

    def _require_capability(self, capability: TrainCapability) -> None:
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
    async def verify_connectivity(self) -> TrainConnectivityResult:
        """Execute an explicit API check to verify credentials and live connectivity."""

    async def search_trains_between_stations(
        self, query: TrainRouteQuery
    ) -> List[TrainScheduleRecord]:
        self._require_capability(TrainCapability.TRAIN_SEARCH)
        raise ProviderError(
            provider_id=self.provider.provider_id,
            message="Train route search not implemented.",
            category=ProviderErrorCategory.NOT_IMPLEMENTED,
        )

    async def get_train_schedule(self, query: TrainScheduleQuery) -> TrainScheduleRecord:
        self._require_capability(TrainCapability.TRAIN_SCHEDULES)
        raise ProviderError(
            provider_id=self.provider.provider_id,
            message="Train schedule lookup not implemented.",
            category=ProviderErrorCategory.NOT_IMPLEMENTED,
        )

    async def check_seat_availability(
        self, query: TrainAvailabilityQuery
    ) -> List[TrainAvailabilityRecord]:
        self._require_capability(TrainCapability.SEAT_AVAILABILITY)
        raise ProviderError(
            provider_id=self.provider.provider_id,
            message="Seat availability lookup not implemented.",
            category=ProviderErrorCategory.NOT_IMPLEMENTED,
        )

    async def get_fare_estimate(self, query: TrainFareQuery) -> List[TrainFareRecord]:
        self._require_capability(TrainCapability.FARES)
        raise ProviderError(
            provider_id=self.provider.provider_id,
            message="Fare estimate lookup not implemented.",
            category=ProviderErrorCategory.NOT_IMPLEMENTED,
        )

    async def get_live_status(self, query: TrainLiveStatusQuery) -> TrainLiveStatusRecord:
        self._require_capability(TrainCapability.LIVE_STATUS)
        raise ProviderError(
            provider_id=self.provider.provider_id,
            message="Live train status lookup not implemented.",
            category=ProviderErrorCategory.NOT_IMPLEMENTED,
        )

    async def get_station_info(self, query: StationInfoQuery) -> List[StationInfoRecord]:
        self._require_capability(TrainCapability.STATION_INFO)
        raise ProviderError(
            provider_id=self.provider.provider_id,
            message="Station info lookup not implemented.",
            category=ProviderErrorCategory.NOT_IMPLEMENTED,
        )

    @staticmethod
    def _now_utc() -> datetime:
        return datetime.now(timezone.utc)

