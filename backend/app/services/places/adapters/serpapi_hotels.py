from datetime import date, datetime, timedelta, timezone
import json
import logging
import re
import sqlite3
from typing import Any, Dict, List, Optional

from app.core.config import get_settings
from app.services.db import resolve_sqlite_path
from app.services.places.base import BasePlacesAdapter
from app.services.places.models import (
    AccommodationPlaceRecord,
    AccommodationSearchQuery,
    PlaceAddress,
    PlaceCoordinates,
    PlacesCapability,
    PlacesConnectivityResult,
)
from app.services.providers.exceptions import ProviderError, ProviderErrorCategory

logger = logging.getLogger(__name__)

_HOTEL_CACHE_TTL_SECONDS = 6 * 3600  # 6 hours to protect SerpApi quota
_CURRENCY_NUM_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)")


def _extract_numeric_price(rate_obj: Any) -> Optional[float]:
    if not isinstance(rate_obj, dict):
        return None
    for key in ("extracted_lowest", "extracted_before_taxes_fees", "extracted_price"):
        val = rate_obj.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
            return round(float(val), 2)
    for key in ("lowest", "before_taxes_fees"):
        raw = rate_obj.get(key)
        if isinstance(raw, str):
            cleaned = raw.replace(",", "")
            match = _CURRENCY_NUM_RE.search(cleaned)
            if match:
                parsed = float(match.group(1))
                if parsed > 0:
                    return round(parsed, 2)
    return None


def _extract_stars(prop: Dict[str, Any]) -> Optional[int]:
    val = prop.get("extracted_hotel_class")
    if isinstance(val, (int, float)) and not isinstance(val, bool) and 1 <= int(val) <= 5:
        return int(val)
    raw = prop.get("hotel_class")
    if isinstance(raw, str):
        m = re.search(r"([1-5])", raw)
        if m:
            return int(m.group(1))
    return None


class SerpApiHotelsAdapter(BasePlacesAdapter):
    """SerpApi Google Hotels adapter with 6-hour SQLite caching."""

    provider_id = "serpapi"
    base_url = "https://serpapi.com/search.json"
    documentation_url = "https://serpapi.com/google-hotels-api"
    supported_capabilities = (
        PlacesCapability.ACCOMMODATION_DISCOVERY,
        PlacesCapability.LIVE_HOTEL_PRICING,
    )

    def __init__(self, *args: Any, cache_db_path: Optional[str] = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._cache_db_path = cache_db_path

    def _get_cache_db_path(self) -> Optional[str]:
        if self._cache_db_path:
            return self._cache_db_path
        # Isolate mocked unit tests from disk cache unless explicit cache_db_path is provided
        if self._transport is not None:
            return None
        try:
            return resolve_sqlite_path(get_settings().database_url)
        except Exception:
            return None

    def _read_sqlite_cache(self, cache_key: str) -> Optional[List[Dict[str, Any]]]:
        db_path = self._get_cache_db_path()
        if not db_path:
            return None
        try:
            conn = sqlite3.connect(db_path, timeout=5.0)
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS hotel_search_cache (
                        cache_key TEXT PRIMARY KEY,
                        payload_json TEXT NOT NULL,
                        expires_at REAL NOT NULL
                    )
                    """
                )
                row = conn.execute(
                    "SELECT payload_json, expires_at FROM hotel_search_cache WHERE cache_key = ?",
                    (cache_key,),
                ).fetchone()
                if not row:
                    return None
                payload_json, expires_at = row
                if float(expires_at) <= datetime.now(timezone.utc).timestamp():
                    conn.execute("DELETE FROM hotel_search_cache WHERE cache_key = ?", (cache_key,))
                    conn.commit()
                    return None
                data = json.loads(payload_json)
                return data if isinstance(data, list) else None
            finally:
                conn.close()
        except Exception as exc:
            logger.debug("Hotel SQLite cache read skipped: %s", type(exc).__name__)
            return None

    def _write_sqlite_cache(self, cache_key: str, records: List[AccommodationPlaceRecord]) -> None:
        db_path = self._get_cache_db_path()
        if not db_path or not records:
            return
        try:
            conn = sqlite3.connect(db_path, timeout=5.0)
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS hotel_search_cache (
                        cache_key TEXT PRIMARY KEY,
                        payload_json TEXT NOT NULL,
                        expires_at REAL NOT NULL
                    )
                    """
                )
                expires_at = datetime.now(timezone.utc).timestamp() + _HOTEL_CACHE_TTL_SECONDS
                payload_json = json.dumps([r.model_dump(mode="json") for r in records])
                conn.execute(
                    """
                    INSERT OR REPLACE INTO hotel_search_cache (cache_key, payload_json, expires_at)
                    VALUES (?, ?, ?)
                    """,
                    (cache_key, payload_json, expires_at),
                )
                conn.commit()
            finally:
                conn.close()
        except Exception as exc:
            logger.debug("Hotel SQLite cache write skipped: %s", type(exc).__name__)

    async def verify_connectivity(self) -> PlacesConnectivityResult:
        api_key = self._get_required_secret("SERPAPI_API_KEY")
        payload, resp_headers, latency_ms = await self._request_json(
            "GET",
            "https://serpapi.com/account.json",
            params={"api_key": api_key},
        )
        if not isinstance(payload, dict) or payload.get("error"):
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message=str((payload or {}).get("error") or "SerpApi verification failed."),
                category=ProviderErrorCategory.AUTHENTICATION,
            )
            self.provider.record_failure(err)
            raise err
        health = self.provider.record_verified_success()
        return PlacesConnectivityResult(
            provider_id=self.provider.provider_id,
            verified_live=True,
            status=health.status,
            endpoint_checked="/account.json",
            latency_ms=latency_ms,
            message="SerpApi Google Hotels key verified.",
            rate_limit_info=self._extract_rate_limit_headers(resp_headers),
            checked_at=self._now_utc(),
        )

    async def search_accommodations(
        self, query: AccommodationSearchQuery
    ) -> List[AccommodationPlaceRecord]:
        self._require_capability(PlacesCapability.ACCOMMODATION_DISCOVERY)
        api_key = self._get_required_secret("SERPAPI_API_KEY")

        city = (query.city or query.name_filter or "").strip()
        if not city:
            raise ProviderError(
                provider_id=self.provider.provider_id,
                message="City name is required for SerpApi Google Hotels search.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )

        today = date.today()
        check_in = query.check_in_date or (today + timedelta(days=7)).isoformat()
        check_out = query.check_out_date or (date.fromisoformat(check_in) + timedelta(days=1)).isoformat()
        adults = max(1, int(query.adults or 2))
        currency = (query.currency or "INR").strip().upper()

        cache_key = f"serpapi_hotels:{city.lower()}:{check_in}:{check_out}:{adults}:{currency}"
        cached = self._read_sqlite_cache(cache_key)
        if cached is not None:
            return [AccommodationPlaceRecord.model_validate(item) for item in cached[: query.limit]]

        params = {
            "engine": "google_hotels",
            "q": f"{city} hotels",
            "check_in_date": check_in,
            "check_out_date": check_out,
            "adults": adults,
            "currency": currency,
            "gl": "in",
            "hl": "en",
            "api_key": api_key,
        }

        payload, _, _ = await self._request_json(
            "GET",
            self.base_url,
            params=params,
            cache_ttl_seconds=_HOTEL_CACHE_TTL_SECONDS,
        )

        if not isinstance(payload, dict):
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected SerpApi Google Hotels payload format.",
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
        raw_props = [p for p in (payload.get("properties") or []) if isinstance(p, dict)]
        if raw_props:
            sample = {
                k: raw_props[0].get(k)
                for k in (
                    "name",
                    "type",
                    "address",
                    "neighborhood",
                    "district",
                    "gps_coordinates",
                    "rate_per_night",
                    "total_rate",
                    "overall_rating",
                    "reviews",
                    "extracted_hotel_class",
                    "hotel_class",
                )
                if k in raw_props[0]
            }
            logger.info("SerpApi Google Hotels raw property sample=%s", sample)

        records: List[AccommodationPlaceRecord] = []
        for idx, prop in enumerate(raw_props):
            name = prop.get("name")
            if not isinstance(name, str) or not name.strip():
                continue

            gps = prop.get("gps_coordinates") if isinstance(prop.get("gps_coordinates"), dict) else {}
            lat = gps.get("latitude")
            lng = gps.get("longitude")
            coords = (
                PlaceCoordinates(latitude=float(lat), longitude=float(lng))
                if isinstance(lat, (int, float)) and isinstance(lng, (int, float))
                else None
            )

            price_per_night = _extract_numeric_price(prop.get("rate_per_night"))
            total_price = _extract_numeric_price(prop.get("total_rate"))
            has_price = price_per_night is not None or total_price is not None

            rating_raw = prop.get("overall_rating")
            rating = (
                round(float(rating_raw), 2)
                if isinstance(rating_raw, (int, float)) and not isinstance(rating_raw, bool)
                else None
            )
            reviews_raw = prop.get("reviews")
            reviews = (
                int(reviews_raw)
                if isinstance(reviews_raw, (int, float)) and not isinstance(reviews_raw, bool) and reviews_raw >= 0
                else None
            )

            amenities = [
                str(a).strip()
                for a in (prop.get("amenities") or [])
                if isinstance(a, str) and a.strip()
            ][:10]

            image_url: Optional[str] = None
            raw_imgs = prop.get("images")
            if isinstance(raw_imgs, list) and raw_imgs:
                first_img = raw_imgs[0] if isinstance(raw_imgs[0], dict) else {}
                cand = first_img.get("thumbnail") or first_img.get("original_image")
                if isinstance(cand, str) and cand.strip().startswith(("https://", "http://")):
                    image_url = cand.strip()

            link_raw = prop.get("link")
            safe_link = (
                link_raw.strip()
                if isinstance(link_raw, str) and link_raw.strip().startswith(("https://", "http://"))
                else None
            )

            prop_type = str(prop.get("type") or "Hotel").strip().title()
            place_id = str(prop.get("property_token") or f"serpapi_hotel_{idx}")

            raw_addr = (
                prop.get("address")
                or prop.get("neighborhood")
                or prop.get("district")
                or prop.get("area")
            )
            if not raw_addr and isinstance(prop.get("nearby_places"), list) and prop["nearby_places"]:
                first_nb = prop["nearby_places"][0]
                if isinstance(first_nb, dict) and first_nb.get("name"):
                    raw_addr = f"Near {first_nb['name']}"
            address = PlaceAddress(formatted=str(raw_addr).strip()) if isinstance(raw_addr, str) and raw_addr.strip() else None

            records.append(
                AccommodationPlaceRecord(
                    provider_id=self.provider.provider_id,
                    place_id=place_id,
                    name=name.strip(),
                    categories=[prop_type or "Hotel"],
                    coordinates=coords,
                    address=address,
                    stars=_extract_stars(prop),
                    image_url=image_url,
                    price_per_night=price_per_night,
                    total_price=total_price,
                    currency=currency if has_price else None,
                    rating=rating,
                    reviews=reviews,
                    amenities=amenities,
                    link=safe_link,
                    supports_live_pricing=has_price,
                    supports_live_availability=has_price,
                    is_bookable=bool(safe_link),
                )
            )

        if records:
            self._write_sqlite_cache(cache_key, records)

        return records[: query.limit]
