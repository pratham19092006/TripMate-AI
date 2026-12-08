from datetime import date
from typing import Any, Dict, List, Optional

from app.services.flights.base import BaseFlightAdapter
from app.services.flights.models import (
    FlightCapability,
    FlightScheduleQuery,
    FlightScheduleRecord,
    FlightStatusQuery,
    ProviderConnectivityResult,
)
from app.services.providers.exceptions import ProviderError, ProviderErrorCategory


def _format_oag_timestamp(node: Optional[Dict[str, Any]]) -> Optional[str]:
    if not isinstance(node, dict):
        return None
    local = node.get("local")
    if isinstance(local, dict) and local.get("date") and local.get("time"):
        return f"{local['date']} {local['time']}"
    return None


class OAGFlightAdapter(BaseFlightAdapter):
    """OAG Flight Info API v2 adapter (schedules and flight status; no ticket pricing)."""

    provider_id = "oag"
    base_url = "https://api.oag.com"
    documentation_url = "https://www.oag.com/flight-info-api"
    supported_capabilities = (
        FlightCapability.FLIGHT_SCHEDULES,
        FlightCapability.FLIGHT_STATUS,
    )

    def _build_headers(self) -> Dict[str, str]:
        subscription_key = self._get_required_secret("OAG_API_KEY")
        return {
            "Subscription-Key": subscription_key,
            "Accept": "application/json",
        }

    async def verify_connectivity(self) -> ProviderConnectivityResult:
        """Verify OAG subscription key via minimal /flight-instances query."""
        headers = self._build_headers()
        params: Dict[str, Any] = {
            "version": "v2",
            "DepartureDateTime": date.today().isoformat(),
            "DepartureAirport": "LHR",
            "Limit": 1,
        }
        payload, resp_headers, latency_ms = await self._request_json(
            "GET",
            f"{self.base_url}/flight-instances",
            params=params,
            headers=headers,
        )

        if not isinstance(payload, dict) or "data" not in payload:
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected OAG flight-instances response format.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        health = self.provider.record_verified_success()
        return ProviderConnectivityResult(
            provider_id=self.provider.provider_id,
            verified_live=True,
            status=health.status,
            endpoint_checked="/flight-instances?version=v2&Limit=1",
            latency_ms=latency_ms,
            message="OAG Flight Info API v2 connectivity verified.",
            rate_limit_info=self._extract_rate_limit_headers(resp_headers),
            checked_at=self._now_utc(),
        )

    async def _query_instances(
        self,
        *,
        capability: FlightCapability,
        origin_iata: Optional[str],
        destination_iata: Optional[str],
        departure_date: Optional[date],
        carrier_code: Optional[str],
        flight_number: Optional[str],
        limit: int,
        include_status: bool,
    ) -> List[FlightScheduleRecord]:
        headers = self._build_headers()
        params: Dict[str, Any] = {
            "version": "v2",
            "Limit": limit,
        }
        if origin_iata:
            params["DepartureAirport"] = origin_iata
        if destination_iata:
            params["ArrivalAirport"] = destination_iata
        if departure_date:
            params["DepartureDateTime"] = departure_date.isoformat()
        if carrier_code:
            params["CarrierCode"] = carrier_code
        if flight_number:
            params["FlightNumber"] = flight_number
        if include_status:
            params["Content"] = "Status"

        payload, _, _ = await self._request_json(
            "GET",
            f"{self.base_url}/flight-instances",
            params=params,
            headers=headers,
        )

        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected OAG /flight-instances response.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        self.provider.record_verified_success()
        records: List[FlightScheduleRecord] = []
        for item in payload["data"]:
            dep = item.get("departure") or {}
            arr = item.get("arrival") or {}
            status_obj = item.get("status") or {}
            aircraft_obj = item.get("aircraft") or {}
            records.append(
                FlightScheduleRecord(
                    provider_id=self.provider.provider_id,
                    capability=capability,
                    schedule_key=item.get("scheduleInstanceKey"),
                    carrier_code=item.get("carrier"),
                    flight_number=str(item.get("flightNumber")) if item.get("flightNumber") is not None else None,
                    origin_iata=dep.get("airport"),
                    destination_iata=arr.get("airport"),
                    scheduled_departure=_format_oag_timestamp(dep),
                    scheduled_arrival=_format_oag_timestamp(arr),
                    departure_terminal=dep.get("terminal"),
                    arrival_terminal=arr.get("terminal"),
                    departure_gate=status_obj.get("departureGate"),
                    arrival_gate=status_obj.get("arrivalGate"),
                    flight_status=status_obj.get("flightState") or item.get("flightType"),
                    aircraft_code=aircraft_obj.get("code"),
                )
            )
        return records

    async def search_schedules(self, query: FlightScheduleQuery) -> List[FlightScheduleRecord]:
        """Query published airline flight schedules from OAG /flight-instances."""
        self._require_capability(FlightCapability.FLIGHT_SCHEDULES)
        return await self._query_instances(
            capability=FlightCapability.FLIGHT_SCHEDULES,
            origin_iata=query.origin_iata,
            destination_iata=query.destination_iata,
            departure_date=query.departure_date,
            carrier_code=query.carrier_code,
            flight_number=query.flight_number,
            limit=query.limit,
            include_status=False,
        )

    async def get_flight_status(self, query: FlightStatusQuery) -> List[FlightScheduleRecord]:
        """Query operational flight status from OAG /flight-instances with Content=Status."""
        self._require_capability(FlightCapability.FLIGHT_STATUS)
        return await self._query_instances(
            capability=FlightCapability.FLIGHT_STATUS,
            origin_iata=query.origin_iata,
            destination_iata=query.destination_iata,
            departure_date=query.flight_date,
            carrier_code=query.carrier_iata,
            flight_number=query.flight_number,
            limit=query.limit,
            include_status=True,
        )


class OAGConnectionsFlightAdapter(BaseFlightAdapter):
    """OAG Flight Connections API adapter (multi-leg schedule connections; no pricing)."""

    provider_id = "oag_connections"
    base_url = "https://api.oag.com"
    documentation_url = "https://www.oag.com/flight-info-api"
    supported_capabilities = (FlightCapability.FLIGHT_SCHEDULES,)

    def _build_headers(self) -> Dict[str, str]:
        subscription_key = self._get_required_secret("OAG_CONNECTION_MASTERDATA_API_KEY")
        return {
            "Subscription-Key": subscription_key,
            "Accept": "application/json",
        }

    async def verify_connectivity(self) -> ProviderConnectivityResult:
        """Verify OAG Connections subscription key via GET /flight-connections."""
        headers = self._build_headers()
        params: Dict[str, Any] = {
            "version": "v1",
            "DepartureDate": date.today().isoformat(),
            "DepartureAirport": "JFK",
            "ArrivalAirport": "LHR",
        }
        payload, resp_headers, latency_ms = await self._request_json(
            "GET",
            f"{self.base_url}/flight-connections",
            params=params,
            headers=headers,
        )
        if not isinstance(payload, (dict, list)):
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected OAG connections payload.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        health = self.provider.record_verified_success()
        return ProviderConnectivityResult(
            provider_id=self.provider.provider_id,
            verified_live=True,
            status=health.status,
            endpoint_checked="/flight-connections?version=v1",
            latency_ms=latency_ms,
            message="OAG Flight Connections API connectivity verified.",
            rate_limit_info=self._extract_rate_limit_headers(resp_headers),
            checked_at=self._now_utc(),
        )

    async def search_schedules(self, query: FlightScheduleQuery) -> List[FlightScheduleRecord]:
        """Query multi-leg flight connections via OAG /flight-connections."""
        self._require_capability(FlightCapability.FLIGHT_SCHEDULES)
        headers = self._build_headers()
        params: Dict[str, Any] = {"version": "v1"}
        if query.departure_date:
            params["DepartureDate"] = query.departure_date.isoformat()
        if query.origin_iata:
            params["DepartureAirport"] = query.origin_iata
        if query.destination_iata:
            params["ArrivalAirport"] = query.destination_iata

        payload, _, _ = await self._request_json(
            "GET",
            f"{self.base_url}/flight-connections",
            params=params,
            headers=headers,
        )

        raw_items = payload.get("data", []) if isinstance(payload, dict) else []
        if not isinstance(raw_items, list):
            raw_items = []

        self.provider.record_verified_success()
        records: List[FlightScheduleRecord] = []
        for item in raw_items[: query.limit]:
            dep = item.get("departure") or {}
            arr = item.get("arrival") or {}
            records.append(
                FlightScheduleRecord(
                    provider_id=self.provider.provider_id,
                    capability=FlightCapability.FLIGHT_SCHEDULES,
                    schedule_key=item.get("scheduleInstanceKey") or item.get("id"),
                    carrier_code=item.get("carrier"),
                    flight_number=str(item.get("flightNumber")) if item.get("flightNumber") is not None else None,
                    origin_iata=dep.get("airport") or query.origin_iata,
                    destination_iata=arr.get("airport") or query.destination_iata,
                    scheduled_departure=_format_oag_timestamp(dep),
                    scheduled_arrival=_format_oag_timestamp(arr),
                    flight_status="Connection",
                )
            )
        return records

