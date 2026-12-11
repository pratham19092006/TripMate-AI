import logging
from typing import Any, Dict, List, Optional

from app.services.flights.base import BaseFlightAdapter
from app.services.flights.models import (
    FlightCapability,
    FlightOffer,
    FlightOfferQuery,
    FlightSegment,
    ProviderConnectivityResult,
    resolve_airport_timezone,
)
from app.services.providers.exceptions import (
    ProviderAuthenticationError,
    ProviderError,
    ProviderErrorCategory,
)

logger = logging.getLogger(__name__)

_TRAVEL_CLASS_MAP: Dict[str, int] = {
    "economy": 1,
    "premium_economy": 2,
    "premium economy": 2,
    "business": 3,
    "first": 4,
}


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
        """Search commercial one-way flight offers via Google Flights engine (type=2)."""
        self._require_capability(FlightCapability.COMMERCIAL_OFFERS)
        api_key = self._get_required_secret("SERPAPI_API_KEY")

        cabin_norm = (query.cabin_class or "economy").strip().lower()
        travel_class = _TRAVEL_CLASS_MAP.get(cabin_norm, 1)

        params: Dict[str, Any] = {
            "engine": "google_flights",
            "api_key": api_key,
            "departure_id": query.origin_iata,
            "arrival_id": query.destination_iata,
            "outbound_date": query.departure_date.isoformat(),
            "type": 2,
            "adults": query.adults,
            "travel_class": travel_class,
            "currency": query.currency,
            "gl": "in",
            "hl": "en",
        }
        if query.max_stops is not None:
            # SerpApi Google Flights: 0=any, 1=nonstop, 2=<=1 stop, 3=<=2 stops
            params["stops"] = min(query.max_stops + 1, 3)

        safe_params = {k: v for k, v in params.items() if k != "api_key"}

        try:
            payload, _, _ = await self._request_json(
                "GET",
                f"{self.base_url}/search.json",
                params=params,
            )
        except ProviderError as exc:
            logger.warning(
                "SerpApi google_flights leg=%s->%s params=%s http_status=%s error=%s",
                query.origin_iata,
                query.destination_iata,
                safe_params,
                getattr(exc, "status_code", None),
                exc.category.value,
            )
            raise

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
        best_list = list(payload.get("best_flights") or [])
        other_list = list(payload.get("other_flights") or [])

        # Handle pagination / next_page_token if SerpApi returns one
        pagination = payload.get("serpapi_pagination")
        next_token: Optional[str] = None
        if isinstance(pagination, dict):
            next_token = pagination.get("next_page_token")
        if isinstance(next_token, str) and next_token.strip():
            try:
                page2_payload, _, _ = await self._request_json(
                    "GET",
                    f"{self.base_url}/search.json",
                    params={**params, "next_page_token": next_token.strip()},
                )
                if isinstance(page2_payload, dict) and not page2_payload.get("error"):
                    best_list.extend(page2_payload.get("best_flights") or [])
                    other_list.extend(page2_payload.get("other_flights") or [])
            except ProviderError:
                pass

        offers: List[FlightOffer] = []
        raw_groups = [*best_list, *other_list]

        for idx, item in enumerate(raw_groups):
            if not isinstance(item, dict):
                continue
            price = item.get("price")
            if price is None or isinstance(price, bool):
                continue
            try:
                numeric_price = float(price)
            except (TypeError, ValueError):
                continue
            if numeric_price <= 0:
                continue

            raw_legs = item.get("flights") or []
            segments = []
            for leg in raw_legs:
                if not isinstance(leg, dict):
                    continue
                dep_ap = leg.get("departure_airport") or {}
                arr_ap = leg.get("arrival_airport") or {}
                dep_iata = dep_ap.get("id", query.origin_iata)
                arr_iata = arr_ap.get("id", query.destination_iata)
                segments.append(
                    FlightSegment(
                        carrier_name=leg.get("airline"),
                        flight_number=leg.get("flight_number"),
                        origin_iata=dep_iata,
                        origin_name=dep_ap.get("name"),
                        destination_iata=arr_iata,
                        destination_name=arr_ap.get("name"),
                        departure_time=dep_ap.get("time"),
                        arrival_time=arr_ap.get("time"),
                        departure_timezone=resolve_airport_timezone(dep_iata),
                        arrival_timezone=resolve_airport_timezone(arr_iata),
                        duration_minutes=leg.get("duration"),
                        aircraft=leg.get("airplane"),
                    )
                )
            offers.append(
                FlightOffer(
                    provider_id=self.provider.provider_id,
                    offer_id=item.get("booking_token") or f"serpapi_{idx}",
                    total_price=numeric_price,
                    currency=query.currency,
                    cabin_class=query.cabin_class,
                    total_duration_minutes=item.get("total_duration"),
                    stops=max(len(segments) - 1, 0),
                    segments=segments,
                )
            )

        offers.sort(key=lambda o: o.total_price if o.total_price is not None else float("inf"))
        logger.info(
            "SerpApi google_flights leg=%s->%s params=%s http_status=200 best_flights=%d other_flights=%d priced_options=%d",
            query.origin_iata,
            query.destination_iata,
            safe_params,
            len(best_list),
            len(other_list),
            len(offers),
        )
        return offers

