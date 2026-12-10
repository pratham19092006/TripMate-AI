import os
from typing import Any, Dict, List, Optional

from app.services.places.base import BasePlacesAdapter
from app.services.places.models import (
    AccommodationPlaceRecord,
    AccommodationSearchQuery,
    PlaceAddress,
    PlaceCoordinates,
    PlacesCapability,
    PlacesConnectivityResult,
)
from app.services.providers.exceptions import (
    ProviderConfigurationError,
    ProviderError,
    ProviderErrorCategory,
)


class ApifyHotelsAdapter(BasePlacesAdapter):
    """Optional Apify hotel-actor adapter (skips cleanly unless APIFY_HOTEL_ACTOR_ID is configured)."""

    provider_id = "apify"
    base_url = "https://api.apify.com/v2"
    documentation_url = "https://docs.apify.com/api/v2"
    supported_capabilities = (
        PlacesCapability.ACCOMMODATION_DISCOVERY,
        PlacesCapability.LIVE_HOTEL_PRICING,
    )

    def __init__(self, *args: Any, default_actor_id: Optional[str] = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.default_actor_id = default_actor_id

    async def verify_connectivity(self) -> PlacesConnectivityResult:
        token = self._get_required_secret("APIFY_API_TOKEN")
        payload, resp_headers, latency_ms = await self._request_json(
            "GET",
            f"{self.base_url}/users/me",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        )
        if not isinstance(payload, dict) or "data" not in payload:
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected Apify /v2/users/me response.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err
        health = self.provider.record_verified_success()
        return PlacesConnectivityResult(
            provider_id=self.provider.provider_id,
            verified_live=True,
            status=health.status,
            endpoint_checked="/v2/users/me",
            latency_ms=latency_ms,
            message="Apify Hotels token verified via /v2/users/me.",
            rate_limit_info=self._extract_rate_limit_headers(resp_headers),
            checked_at=self._now_utc(),
        )

    async def search_accommodations(
        self, query: AccommodationSearchQuery
    ) -> List[AccommodationPlaceRecord]:
        self._require_capability(PlacesCapability.ACCOMMODATION_DISCOVERY)
        token = self._get_required_secret("APIFY_API_TOKEN")
        actor_id = self.default_actor_id or os.environ.get("APIFY_HOTEL_ACTOR_ID")
        if not actor_id:
            raise ProviderConfigurationError(
                self.provider.provider_id,
                "APIFY_HOTEL_ACTOR_ID is not configured; skipping Apify hotel actor run.",
            )

        city = (query.city or query.name_filter or "").strip()
        if not city:
            raise ProviderConfigurationError(
                self.provider.provider_id,
                "City name is required for Apify hotel search.",
            )

        payload, _, _ = await self._request_json(
            "POST",
            f"{self.base_url}/acts/{actor_id}/run-sync-get-dataset-items",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            json_body={
                "search": city,
                "checkIn": query.check_in_date,
                "checkOut": query.check_out_date,
                "adults": query.adults,
                "currency": query.currency,
                "maxItems": query.limit,
            },
        )
        if not isinstance(payload, list):
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected Apify hotel actor dataset response.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        self.provider.record_verified_success()
        records: List[AccommodationPlaceRecord] = []
        for idx, item in enumerate(payload[: query.limit]):
            if not isinstance(item, dict):
                continue
            name = item.get("name") or item.get("title")
            if not isinstance(name, str) or not name.strip():
                continue
            raw_price = item.get("price") or item.get("pricePerNight")
            price_val = (
                round(float(raw_price), 2)
                if isinstance(raw_price, (int, float)) and not isinstance(raw_price, bool) and raw_price > 0
                else None
            )
            lat = item.get("lat") or item.get("latitude")
            lng = item.get("lng") or item.get("longitude")
            coords = (
                PlaceCoordinates(latitude=float(lat), longitude=float(lng))
                if isinstance(lat, (int, float)) and isinstance(lng, (int, float))
                else None
            )
            url_raw = item.get("url") or item.get("link")
            safe_url = (
                url_raw.strip()
                if isinstance(url_raw, str) and url_raw.strip().startswith(("https://", "http://"))
                else None
            )
            records.append(
                AccommodationPlaceRecord(
                    provider_id=self.provider.provider_id,
                    place_id=str(item.get("id") or f"apify_hotel_{idx}"),
                    name=name.strip(),
                    categories=["Hotel"],
                    coordinates=coords,
                    address=PlaceAddress(formatted=item.get("address")) if item.get("address") else None,
                    price_per_night=price_val,
                    currency=str(item.get("currency") or query.currency) if price_val is not None else None,
                    rating=float(item["rating"]) if isinstance(item.get("rating"), (int, float)) else None,
                    link=safe_url,
                    supports_live_pricing=price_val is not None,
                    supports_live_availability=price_val is not None,
                    is_bookable=bool(safe_url),
                )
            )
        return records
