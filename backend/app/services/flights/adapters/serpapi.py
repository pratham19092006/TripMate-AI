from typing import Any, Dict, List

from app.services.flights.base import BaseFlightAdapter
from app.services.flights.models import (
    FlightCapability,
    FlightOffer,
    FlightOfferQuery,
    FlightSegment,
    ProviderConnectivityResult,
)
from app.services.providers.exceptions import (
    ProviderAuthenticationError,
    ProviderError,
    ProviderErrorCategory,
)


class SerpApiFlightAdapter(BaseFlightAdapter):
    """SerpApi Google Flights adapter (commercial flight offers and pricing)."""

    provider_id = "serpapi"
    base_url = "https://serpapi.com"
    documentation_url = "https://serpapi.com/google-flights-api"
    supported_capabilities = (FlightCapability.COMMERCIAL_OFFERS,)

    async def verify_connectivity(self) -> ProviderConnectivityResult:
        """Verify SerpApi key and quota via /account.json (0 search credit cost)."""
        api_key = self._get_required_secret("SERPAPI_API_KEY")
        endpoint = f"{self.base_url}/account.json"

        payload, headers, latency_ms = await self._request_json(
            "GET",
            endpoint,
            params={"api_key": api_key},
        )

        if isinstance(payload, dict) and payload.get("error"):
            err = ProviderAuthenticationError(
                provider_id=self.provider.provider_id,
                message=str(payload["error"]),
            )
            self.provider.record_failure(err)
            raise err

        health = self.provider.record_verified_success()
        rate_info: Dict[str, Any] = self._extract_rate_limit_headers(headers)
        if isinstance(payload, dict):
            for field in (
                "plan_name",
                "plan_searches_left",
                "searches_left",
                "this_month_usage",
                "account_rate_limit_per_hour",
            ):
                if field in payload:
                    rate_info[field] = payload[field]

        return ProviderConnectivityResult(
            provider_id=self.provider.provider_id,
            verified_live=True,
            status=health.status,
            endpoint_checked="/account.json",
            latency_ms=latency_ms,
            message="SerpApi account verified via /account.json.",
            rate_limit_info=rate_info,
            checked_at=self._now_utc(),
        )

    async def search_offers(self, query: FlightOfferQuery) -> List[FlightOffer]:
        """Search commercial flight offers via Google Flights engine."""
        self._require_capability(FlightCapability.COMMERCIAL_OFFERS)
        api_key = self._get_required_secret("SERPAPI_API_KEY")

        params: Dict[str, Any] = {
            "engine": "google_flights",
            "api_key": api_key,
            "departure_id": query.origin_iata,
            "arrival_id": query.destination_iata,
            "outbound_date": query.departure_date.isoformat(),
            "type": 1 if query.return_date else 2,
            "adults": query.adults,
            "currency": query.currency,
            "hl": "en",
        }
        if query.return_date:
            params["return_date"] = query.return_date.isoformat()
        if query.max_stops is not None:
            # SerpApi Google Flights: 0=any, 1=nonstop, 2=<=1 stop, 3=<=2 stops
            params["stops"] = min(query.max_stops + 1, 3)

        payload, _, _ = await self._request_json(
            "GET",
            f"{self.base_url}/search.json",
            params=params,
        )

        if not isinstance(payload, dict):
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected SerpApi payload format.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        if payload.get("error"):
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message=str(payload["error"]),
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        self.provider.record_verified_success()
        offers: List[FlightOffer] = []
        raw_groups = [
            *(payload.get("best_flights") or []),
            *(payload.get("other_flights") or []),
        ]

        for idx, item in enumerate(raw_groups):
            price = item.get("price")
            if price is None:
                continue
            raw_legs = item.get("flights") or []
            segments = [
                FlightSegment(
                    carrier_name=leg.get("airline"),
                    flight_number=leg.get("flight_number"),
                    origin_iata=(leg.get("departure_airport") or {}).get("id", query.origin_iata),
                    origin_name=(leg.get("departure_airport") or {}).get("name"),
                    destination_iata=(leg.get("arrival_airport") or {}).get(
                        "id", query.destination_iata
                    ),
                    destination_name=(leg.get("arrival_airport") or {}).get("name"),
                    departure_time=(leg.get("departure_airport") or {}).get("time"),
                    arrival_time=(leg.get("arrival_airport") or {}).get("time"),
                    duration_minutes=leg.get("duration"),
                    aircraft=leg.get("airplane"),
                )
                for leg in raw_legs
            ]
            offers.append(
                FlightOffer(
                    provider_id=self.provider.provider_id,
                    offer_id=item.get("booking_token") or f"serpapi_{idx}",
                    total_price=float(price),
                    currency=query.currency,
                    total_duration_minutes=item.get("total_duration"),
                    stops=max(len(segments) - 1, 0),
                    segments=segments,
                )
            )
        return offers

