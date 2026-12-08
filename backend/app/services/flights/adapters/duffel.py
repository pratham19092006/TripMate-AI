from typing import Any, Dict, List

from app.services.flights.base import BaseFlightAdapter
from app.services.flights.models import (
    FlightCapability,
    FlightOffer,
    FlightOfferQuery,
    FlightSegment,
    ProviderConnectivityResult,
)
from app.services.providers.exceptions import ProviderError, ProviderErrorCategory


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

            offers.append(
                FlightOffer(
                    provider_id=self.provider.provider_id,
                    offer_id=raw_offer.get("id"),
                    total_price=float(raw_offer.get("total_amount", 0.0)),
                    currency=str(raw_offer.get("total_currency", query.currency)),
                    stops=max(len(segments) - 1, 0),
                    is_live_mode=live_mode,
                    expires_at=raw_offer.get("expires_at"),
                    segments=segments,
                )
            )
        return offers

