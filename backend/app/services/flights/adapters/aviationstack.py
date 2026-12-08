from typing import Any, Dict, List, Optional

from app.services.flights.base import BaseFlightAdapter
from app.services.flights.models import (
    FlightCapability,
    FlightScheduleQuery,
    FlightScheduleRecord,
    FlightStatusQuery,
    ProviderConnectivityResult,
)
from app.services.providers.base import BaseProvider
from app.services.providers.exceptions import (
    ProviderAuthenticationError,
    ProviderConfigurationError,
    ProviderError,
    ProviderErrorCategory,
    ProviderRateLimitError,
)


class AviationstackFlightAdapter(BaseFlightAdapter):
    """Aviationstack v1 API adapter (real-time flight status & paid-tier schedules)."""

    provider_id = "aviationstack"
    base_url = "http://api.aviationstack.com/v1"
    documentation_url = "https://aviationstack.com/documentation"
    supported_capabilities = (
        FlightCapability.FLIGHT_STATUS,
        FlightCapability.FLIGHT_SCHEDULES,
    )

    def __init__(
        self,
        provider: BaseProvider,
        transport=None,
        use_https: bool = False,
    ) -> None:
        super().__init__(provider=provider, transport=transport)
        # Free tier rejects HTTPS with `https_access_restricted`; paid plans may enable HTTPS.
        self.base_url = (
            "https://api.aviationstack.com/v1" if use_https else "http://api.aviationstack.com/v1"
        )

    def _raise_for_embedded_error(self, payload: Any) -> None:
        if not isinstance(payload, dict):
            return

        err_block = payload.get("error")
        code: Optional[str] = None
        message: Optional[str] = None
        if isinstance(err_block, dict):
            code = err_block.get("code")
            message = err_block.get("message")
        elif payload.get("code") and payload.get("message"):
            code = payload.get("code")
            message = payload.get("message")

        if not code:
            return

        pid = self.provider.provider_id
        msg = str(message or code)
        if code in ("invalid_access_key", "missing_access_key", "inactive_user"):
            err: ProviderError = ProviderAuthenticationError(provider_id=pid, message=msg)
        elif code in ("usage_limit_reached", "rate_limit_reached"):
            err = ProviderRateLimitError(provider_id=pid)
        elif code in ("https_access_restricted", "function_access_restricted"):
            err = ProviderConfigurationError(provider_id=pid, message=msg)
        else:
            err = ProviderError(
                provider_id=pid,
                message=msg,
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
        self.provider.record_failure(err)
        raise err

    async def verify_connectivity(self) -> ProviderConnectivityResult:
        """Verify Aviationstack access key via minimal /v1/flights?limit=1 call."""
        access_key = self._get_required_secret("AVIATIONSTACK_API_KEY")
        payload, resp_headers, latency_ms = await self._request_json(
            "GET",
            f"{self.base_url}/flights",
            params={"access_key": access_key, "limit": 1},
        )

        self._raise_for_embedded_error(payload)
        if not isinstance(payload, dict) or "data" not in payload:
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected Aviationstack /flights response structure.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        health = self.provider.record_verified_success()
        return ProviderConnectivityResult(
            provider_id=self.provider.provider_id,
            verified_live=True,
            status=health.status,
            endpoint_checked="/v1/flights?limit=1",
            latency_ms=latency_ms,
            message="Aviationstack /v1/flights connectivity verified.",
            rate_limit_info=self._extract_rate_limit_headers(resp_headers),
            checked_at=self._now_utc(),
        )

    def _parse_flight_items(
        self,
        items: List[Dict[str, Any]],
        capability: FlightCapability,
    ) -> List[FlightScheduleRecord]:
        records: List[FlightScheduleRecord] = []
        for item in items:
            dep = item.get("departure") or {}
            arr = item.get("arrival") or {}
            airline = item.get("airline") or {}
            flight = item.get("flight") or {}
            aircraft = item.get("aircraft") or {}
            records.append(
                FlightScheduleRecord(
                    provider_id=self.provider.provider_id,
                    capability=capability,
                    carrier_code=airline.get("iata"),
                    carrier_name=airline.get("name"),
                    flight_number=flight.get("iata") or flight.get("number"),
                    origin_iata=dep.get("iata"),
                    destination_iata=arr.get("iata"),
                    scheduled_departure=dep.get("scheduled"),
                    scheduled_arrival=arr.get("scheduled"),
                    estimated_departure=dep.get("estimated"),
                    estimated_arrival=arr.get("estimated"),
                    departure_terminal=dep.get("terminal"),
                    departure_gate=dep.get("gate"),
                    arrival_terminal=arr.get("terminal"),
                    arrival_gate=arr.get("gate"),
                    delay_minutes=dep.get("delay") if dep.get("delay") is not None else arr.get("delay"),
                    flight_status=item.get("flight_status"),
                    aircraft_code=aircraft.get("iata") or aircraft.get("icao"),
                )
            )
        return records

    async def get_flight_status(self, query: FlightStatusQuery) -> List[FlightScheduleRecord]:
        """Fetch live/operational flight status via Aviationstack /v1/flights."""
        self._require_capability(FlightCapability.FLIGHT_STATUS)
        access_key = self._get_required_secret("AVIATIONSTACK_API_KEY")

        params: Dict[str, Any] = {"access_key": access_key, "limit": query.limit}
        if query.origin_iata:
            params["dep_iata"] = query.origin_iata
        if query.destination_iata:
            params["arr_iata"] = query.destination_iata
        if query.carrier_iata:
            params["airline_iata"] = query.carrier_iata
        if query.flight_number:
            params["flight_number"] = query.flight_number
        if query.flight_date:
            # Restricted on free plan; Aviationstack returns function_access_restricted if unsupported.
            params["flight_date"] = query.flight_date.isoformat()

        payload, _, _ = await self._request_json(
            "GET",
            f"{self.base_url}/flights",
            params=params,
        )
        self._raise_for_embedded_error(payload)

        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, list):
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected Aviationstack /flights payload.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        self.provider.record_verified_success()
        return self._parse_flight_items(data, FlightCapability.FLIGHT_STATUS)

    async def search_schedules(self, query: FlightScheduleQuery) -> List[FlightScheduleRecord]:
        """Fetch future schedules via /v1/flight_schedules (requires Basic plan or higher)."""
        self._require_capability(FlightCapability.FLIGHT_SCHEDULES)
        access_key = self._get_required_secret("AVIATIONSTACK_API_KEY")

        params: Dict[str, Any] = {"access_key": access_key, "limit": query.limit}
        if query.origin_iata:
            params["iataCode"] = query.origin_iata
            params["type"] = "departure"
        elif query.destination_iata:
            params["iataCode"] = query.destination_iata
            params["type"] = "arrival"

        payload, _, _ = await self._request_json(
            "GET",
            f"{self.base_url}/flight_schedules",
            params=params,
        )
        self._raise_for_embedded_error(payload)

        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, list):
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected Aviationstack /flight_schedules payload.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        self.provider.record_verified_success()
        return self._parse_flight_items(data, FlightCapability.FLIGHT_SCHEDULES)

