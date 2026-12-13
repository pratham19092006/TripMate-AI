from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from app.services.flights.base import BaseFlightAdapter
from app.services.flights.models import (
    FlightCapability,
    FlightOffer,
    FlightOfferAvailability,
    FlightOfferQuery,
    FlightSegment,
    ProviderConnectivityResult,
)
from app.services.providers.exceptions import ProviderError, ProviderErrorCategory


def _is_offer_expired(expires_at: Optional[str], now_utc: datetime) -> bool:
    if not expires_at or not isinstance(expires_at, str):
        return False
    try:
        parsed = datetime.fromisoformat(expires_at.strip().replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed <= now_utc
    except ValueError:
        return False


class DuffelFlightAdapter(BaseFlightAdapter):
    """Duffel Flights API adapter (commercial flight offers and pricing)."""

    provider_id = "duffel"
    base_url = "https://api.duffel.com"
    documentation_url = "https://duffel.com/docs/api/offer-requests/create-offer-request"
    supported_capabilities = (FlightCapability.COMMERCIAL_OFFERS,)
    api_version = "v2"

    def _build_headers(self) -> Dict[str, str]:
        token = self._get_required_secret("DUFFEL_API_TOKEN")
        return {
            "Authorization": f"Bearer {token}",
            "Duffel-Version": self.api_version,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    async def verify_connectivity(self) -> ProviderConnectivityResult:
        """Verify Duffel token & API headers via GET /air/offer_requests?limit=1."""
        headers = self._build_headers()
        payload, resp_headers, latency_ms = await self._request_json(
            "GET",
            f"{self.base_url}/air/offer_requests",
            params={"limit": 1},
            headers=headers,
        )

        if not isinstance(payload, dict) or "data" not in payload:
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected Duffel response structure.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        health = self.provider.record_verified_success()
        rate_info = self._extract_rate_limit_headers(resp_headers)
        return ProviderConnectivityResult(
            provider_id=self.provider.provider_id,
            verified_live=True,
            status=health.status,
            endpoint_checked="/air/offer_requests?limit=1",
            latency_ms=latency_ms,
            message="Duffel API v2 connectivity verified.",
            rate_limit_info=rate_info,
            checked_at=self._now_utc(),
        )

    async def search_offers(self, query: FlightOfferQuery) -> List[FlightOffer]:
        """Create a Duffel Offer Request and normalize returned flight offers."""
        self._require_capability(FlightCapability.COMMERCIAL_OFFERS)
        headers = self._build_headers()

        slices: List[Dict[str, str]] = [
            {
                "origin": query.origin_iata,
                "destination": query.destination_iata,
                "departure_date": query.departure_date.isoformat(),
            }
        ]
        if query.return_date:
            slices.append(
                {
                    "origin": query.destination_iata,
                    "destination": query.origin_iata,
                    "departure_date": query.return_date.isoformat(),
                }
            )

        body: Dict[str, Any] = {
            "data": {
                "cabin_class": query.cabin_class,
                "passengers": [{"type": "adult"} for _ in range(query.adults)],
                "slices": slices,
            }
        }
        if query.max_stops is not None:
            body["data"]["max_connections"] = query.max_stops

        payload, _, _ = await self._request_json(
            "POST",
            f"{self.base_url}/air/offer_requests",
            params={"return_offers": "true"},
            headers=headers,
            json_body=body,
        )

        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected Duffel offer_requests payload.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        self.provider.record_verified_success()
        live_mode = data.get("live_mode")
        offers: List[FlightOffer] = []

        for raw_offer in data.get("offers") or []:
            segments: List[FlightSegment] = []
            for sl in raw_offer.get("slices") or []:
                for seg in sl.get("segments") or []:
                    carrier = seg.get("marketing_carrier") or seg.get("operating_carrier") or {}
                    origin = seg.get("origin") or {}
                    dest = seg.get("destination") or {}
                    aircraft = seg.get("aircraft") or {}
                    segments.append(
                        FlightSegment(
                            carrier_code=carrier.get("iata_code"),
                            carrier_name=carrier.get("name"),
                            flight_number=seg.get("marketing_carrier_flight_number"),
                            origin_iata=origin.get("iata_code", query.origin_iata),
                            origin_name=origin.get("name"),
                            destination_iata=dest.get("iata_code", query.destination_iata),
                            destination_name=dest.get("name"),
                            departure_time=seg.get("departing_at"),
                            arrival_time=seg.get("arriving_at"),
                            aircraft=aircraft.get("name") or aircraft.get("iata_code"),
                        )
                    )

            checked_at = self._now_utc()
            expires_at = raw_offer.get("expires_at")
            expired = _is_offer_expired(expires_at, checked_at)
            offer_id = raw_offer.get("id")
            avail_status = (
                "UNAVAILABLE"
                if expired
                else ("AVAILABLE" if offer_id and float(raw_offer.get("total_amount", 0.0)) > 0 else "UNKNOWN")
            )
            offers.append(
                FlightOffer(
                    provider_id=self.provider.provider_id,
                    offer_id=offer_id,
                    total_price=float(raw_offer.get("total_amount", 0.0)),
                    currency=str(raw_offer.get("total_currency", query.currency)),
                    stops=max(len(segments) - 1, 0),
                    is_live_mode=live_mode,
                    expires_at=expires_at,
                    availability_status=avail_status,
                    availability_provider=self.provider.provider_id if avail_status != "UNKNOWN" else None,
                    availability_checked_at=checked_at if avail_status != "UNKNOWN" else None,
                    segments=segments,
                )
            )
        return offers

    async def verify_offer(self, offer_id: str) -> FlightOfferAvailability:
        """Refresh a Duffel offer via GET /air/offers/{offer_id} to verify live bookability."""
        self._require_capability(FlightCapability.COMMERCIAL_OFFERS)
        headers = self._build_headers()
        checked_at = self._now_utc()
        try:
            payload, _, _ = await self._request_json(
                "GET",
                f"{self.base_url}/air/offers/{offer_id}",
                headers=headers,
            )
        except ProviderError as exc:
            if exc.status_code in (404, 410, 422):
                return FlightOfferAvailability(
                    provider_id=self.provider.provider_id,
                    offer_id=offer_id,
                    availability_status="UNAVAILABLE",
                    is_bookable=False,
                    checked_at=checked_at,
                )
            raise

        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            return FlightOfferAvailability(
                provider_id=self.provider.provider_id,
                offer_id=offer_id,
                availability_status="UNKNOWN",
                is_bookable=None,
                checked_at=checked_at,
            )

        self.provider.record_verified_success()
        expires_at = data.get("expires_at")
        expired = _is_offer_expired(expires_at, checked_at)
        raw_amount = data.get("total_amount")
        total_price: Optional[float] = None
        if raw_amount is not None:
            try:
                total_price = float(raw_amount)
            except (TypeError, ValueError):
                total_price = None

        is_bookable = bool(data.get("id")) and not expired and (total_price is None or total_price > 0)
        available_seats: Optional[int] = None
        total_seats: Optional[int] = None
        if is_bookable:
            available_seats, total_seats = await self.fetch_seat_map_counts(str(data.get("id") or offer_id))

        return FlightOfferAvailability(
            provider_id=self.provider.provider_id,
            offer_id=str(data.get("id") or offer_id),
            availability_status="AVAILABLE" if is_bookable else "UNAVAILABLE",
            is_bookable=is_bookable,
            available_seats=available_seats,
            total_seats=total_seats,
            total_price=total_price,
            currency=str(data["total_currency"]) if data.get("total_currency") else None,
            expires_at=expires_at,
            is_live_mode=data.get("live_mode"),
            checked_at=checked_at,
        )

    async def fetch_seat_map_counts(self, offer_id: str) -> tuple[Optional[int], Optional[int]]:
        """Fetch Duffel seat map for an offer and count (available_seats, total_seats)."""
        headers = self._build_headers()
        try:
            payload, _, _ = await self._request_json(
                "GET",
                f"{self.base_url}/air/seat_maps",
                params={"offer_id": offer_id},
                headers=headers,
            )
        except ProviderError:
            return None, None

        seat_maps = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(seat_maps, list) or not seat_maps:
            return None, None

        total_seats = 0
        available_seats = 0
        for sm in seat_maps:
            if not isinstance(sm, dict):
                continue
            for cabin in sm.get("cabins") or []:
                if not isinstance(cabin, dict):
                    continue
                for row in cabin.get("rows") or []:
                    if not isinstance(row, dict):
                        continue
                    for section in row.get("sections") or []:
                        if not isinstance(section, dict):
                            continue
                        for el in section.get("elements") or []:
                            if isinstance(el, dict) and el.get("type") == "seat":
                                total_seats += 1
                                if el.get("available_services"):
                                    available_seats += 1
        if total_seats <= 0:
            return None, None
        return available_seats, total_seats

