from typing import Any, Dict, List, Optional

from app.services.places.base import BasePlacesAdapter
from app.services.places.models import (
    AccommodationPlaceRecord,
    AccommodationSearchQuery,
    AttractionSearchQuery,
    PlaceAddress,
    PlaceContact,
    PlaceCoordinates,
    PlaceDetailsQuery,
    PlaceFacilities,
    PlaceGeocodeResult,
    PlaceRecord,
    PlacesCapability,
    PlacesConnectivityResult,
    PlaceSearchQuery,
)
from app.services.providers.exceptions import ProviderError, ProviderErrorCategory


def _coerce_optional_str(value: Any) -> Optional[str]:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    return text or None


_GENERIC_NOISE_TAGS = {"natural", "building", "commercial", "catering", "accommodation", "tourism", "entertainment", "leisure"}

_CATEGORY_LABEL_MAP: Dict[str, str] = {
    "accommodation.hotel": "Hotel",
    "accommodation.resort": "Resort",
    "accommodation.guest_house": "Guest House",
    "accommodation.hostel": "Hostel",
    "accommodation.apartment": "Apartment",
    "tourism.attraction": "Attraction",
    "tourism.sights": "Landmark",
    "entertainment.museum": "Museum",
    "entertainment.zoo": "Zoo",
    "entertainment.theme_park": "Theme Park",
    "leisure.park": "Park",
    "leisure.park.nature_reserve": "Nature Reserve",
    "beach": "Beach",
    "beach.beach_resort": "Beach Resort",
}


def _clean_geoapify_categories(raw_categories: Any) -> List[str]:
    if not isinstance(raw_categories, list):
        return []
    cleaned: List[str] = []
    for raw in raw_categories:
        tok = str(raw).strip().lower()
        if not tok or tok in _GENERIC_NOISE_TAGS:
            continue
        label = _CATEGORY_LABEL_MAP.get(tok)
        if not label:
            leaf = tok.split(".")[-1].replace("_", " ").strip()
            if not leaf or leaf in _GENERIC_NOISE_TAGS:
                continue
            label = leaf.title()
        if label not in cleaned:
            cleaned.append(label)
    return cleaned


class GeoapifyPlacesAdapter(BasePlacesAdapter):
    """Geoapify Places & Place Details v2 adapter (discovery only; no live room rates/booking)."""

    provider_id = "geoapify"
    base_url = "https://api.geoapify.com/v2"
    documentation_url = "https://apidocs.geoapify.com/docs/places/"
    supported_capabilities = (
        PlacesCapability.ACCOMMODATION_DISCOVERY,
        PlacesCapability.ATTRACTION_DISCOVERY,
        PlacesCapability.PLACE_DETAILS,
    )

    def _build_places_params(self, query: PlaceSearchQuery, api_key: str) -> Dict[str, Any]:
        params: Dict[str, Any] = {
            "categories": ",".join(query.categories),
            "limit": query.limit,
            "offset": query.offset,
            "apiKey": api_key,
        }
        if query.place_id_filter:
            params["filter"] = f"place:{query.place_id_filter}"
        elif query.latitude is not None and query.longitude is not None:
            # Geoapify circle filter order: longitude,latitude,radius_in_meters
            params["filter"] = (
                f"circle:{query.longitude},{query.latitude},{query.radius_meters}"
            )
            params["bias"] = f"proximity:{query.longitude},{query.latitude}"

        if query.name_filter:
            params["name"] = query.name_filter.strip()
        if query.conditions:
            params["conditions"] = ",".join(query.conditions)
        return params

    def _parse_feature(
        self, feature: Dict[str, Any], *, require_name: bool = False
    ) -> Optional[Dict[str, Any]]:
        props = feature.get("properties")
        if not isinstance(props, dict):
            return None
        raw_name = props.get("name")
        if require_name and (not isinstance(raw_name, str) or not raw_name.strip()):
            return None

        geom = feature.get("geometry") or {}
        coords = geom.get("coordinates") if isinstance(geom, dict) else None

        lat = props.get("lat")
        lon = props.get("lon")
        if (lat is None or lon is None) and isinstance(coords, list) and len(coords) >= 2:
            if isinstance(coords[0], (int, float)) and isinstance(coords[1], (int, float)):
                lon, lat = coords[0], coords[1]

        coordinates = (
            PlaceCoordinates(latitude=float(lat), longitude=float(lon))
            if isinstance(lat, (int, float)) and isinstance(lon, (int, float))
            else None
        )

        address = PlaceAddress(
            formatted=props.get("formatted"),
            address_line1=props.get("address_line1"),
            address_line2=props.get("address_line2"),
            street=props.get("street"),
            housenumber=props.get("housenumber"),
            suburb=props.get("suburb"),
            city=props.get("city"),
            state=props.get("state"),
            postcode=props.get("postcode"),
            country=props.get("country"),
            country_code=props.get("country_code"),
        )

        raw_contact = props.get("contact") if isinstance(props.get("contact"), dict) else {}
        website = _coerce_optional_str(props.get("website") or raw_contact.get("website"))
        contact_phone = _coerce_optional_str(raw_contact.get("phone"))
        contact_email = _coerce_optional_str(raw_contact.get("email"))
        contact_fax = _coerce_optional_str(raw_contact.get("fax"))
        contact = (
            PlaceContact(
                phone=contact_phone,
                email=contact_email,
                fax=contact_fax,
                website=website,
            )
            if any((contact_phone, contact_email, contact_fax, website))
            else None
        )

        raw_fac = props.get("facilities") if isinstance(props.get("facilities"), dict) else {}
        facilities = (
            PlaceFacilities(
                internet_access=raw_fac.get("internet_access"),
                wheelchair=raw_fac.get("wheelchair"),
            )
            if raw_fac
            else None
        )

        datasource = props.get("datasource") if isinstance(props.get("datasource"), dict) else {}
        place_id = str(props.get("place_id") or props.get("id") or "")

        accom_meta = props.get("accommodation") if isinstance(props.get("accommodation"), dict) else {}
        raw_meta = datasource.get("raw") if isinstance(datasource.get("raw"), dict) else {}
        raw_stars = accom_meta.get("stars") if accom_meta.get("stars") is not None else raw_meta.get("stars")
        stars: Optional[int] = None
        if isinstance(raw_stars, (int, float)) and not isinstance(raw_stars, bool) and 1 <= int(raw_stars) <= 5:
            stars = int(raw_stars)
        elif isinstance(raw_stars, str) and raw_stars.strip().isdigit() and 1 <= int(raw_stars.strip()) <= 5:
            stars = int(raw_stars.strip())

        wiki_media = props.get("wiki_and_media") if isinstance(props.get("wiki_and_media"), dict) else {}
        candidate_img = props.get("image") or wiki_media.get("image")
        image_url: Optional[str] = None
        if isinstance(candidate_img, str) and candidate_img.strip().startswith(("https://", "http://")):
            image_url = candidate_img.strip()

        return {
            "provider_id": self.provider.provider_id,
            "place_id": place_id,
            "name": raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else None,
            "categories": [
                str(c).strip()
                for c in (props.get("categories") or [])
                if str(c).strip() and str(c).strip().lower() not in _GENERIC_NOISE_TAGS
            ],
            "coordinates": coordinates,
            "address": address,
            "distance_meters": props.get("distance"),
            "opening_hours": _coerce_optional_str(props.get("opening_hours")),
            "contact": contact,
            "facilities": facilities,
            "stars": stars,
            "image_url": image_url,
            "datasource_name": datasource.get("sourcename"),
            "attribution": datasource.get("attribution"),
        }

    async def verify_connectivity(self) -> PlacesConnectivityResult:
        """Verify GEOAPIFY_API_KEY via a minimal 1-result /v2/places query (1 credit)."""
        api_key = self._get_required_secret("GEOAPIFY_API_KEY")
        params = {
            "categories": "tourism.sights",
            "filter": "circle:77.2090,28.6139,1000",
            "limit": 1,
            "apiKey": api_key,
        }

        payload, resp_headers, latency_ms = await self._request_json(
            "GET",
            f"{self.base_url}/places",
            params=params,
        )

        if (
            not isinstance(payload, dict)
            or payload.get("type") != "FeatureCollection"
            or not isinstance(payload.get("features"), list)
        ):
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected Geoapify /v2/places GeoJSON response.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        health = self.provider.record_verified_success()
        return PlacesConnectivityResult(
            provider_id=self.provider.provider_id,
            verified_live=True,
            status=health.status,
            endpoint_checked="/v2/places?limit=1",
            latency_ms=latency_ms,
            message="Geoapify Places API v2 connectivity verified.",
            rate_limit_info=self._extract_rate_limit_headers(resp_headers),
            checked_at=self._now_utc(),
        )

    async def _execute_places_query(self, query: PlaceSearchQuery) -> List[Dict[str, Any]]:
        api_key = self._get_required_secret("GEOAPIFY_API_KEY")
        params = self._build_places_params(query, api_key)
        resilience_cfg = getattr(self.provider, "resilience_config", None)
        places_ttl = resilience_cfg.cache_places_ttl_seconds if resilience_cfg else 900.0

        payload, _, _ = await self._request_json(
            "GET",
            f"{self.base_url}/places",
            params=params,
            cache_ttl_seconds=places_ttl,
        )

        if not isinstance(payload, dict) or not isinstance(payload.get("features"), list):
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected Geoapify /v2/places payload.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        self.provider.record_verified_success()
        parsed: List[Dict[str, Any]] = []
        for feature in payload["features"]:
            if not isinstance(feature, dict):
                continue
            try:
                item = self._parse_feature(feature, require_name=True)
            except Exception:
                continue
            if item is not None:
                parsed.append(item)
        return parsed

    async def search_places(self, query: PlaceSearchQuery) -> List[PlaceRecord]:
        """Search generic points of interest via Geoapify /v2/places."""
        self._require_capability(PlacesCapability.ATTRACTION_DISCOVERY)
        items = await self._execute_places_query(query)
        return [PlaceRecord(**item) for item in items]

    async def search_accommodations(
        self, query: AccommodationSearchQuery
    ) -> List[AccommodationPlaceRecord]:
        """Discover hotels/stays via Geoapify /v2/places (no live prices or room availability)."""
        self._require_capability(PlacesCapability.ACCOMMODATION_DISCOVERY)
        generic_query = PlaceSearchQuery(
            categories=query.categories,
            latitude=query.latitude,
            longitude=query.longitude,
            radius_meters=query.radius_meters,
            place_id_filter=query.place_id_filter,
            name_filter=query.name_filter,
            conditions=query.conditions,
            limit=query.limit,
            offset=query.offset,
        )
        items = await self._execute_places_query(generic_query)
        return [
            AccommodationPlaceRecord(
                **item,
                supports_live_pricing=False,
                supports_live_availability=False,
            )
            for item in items
        ]

    async def search_attractions(self, query: AttractionSearchQuery) -> List[PlaceRecord]:
        """Discover tourist attractions and sights via Geoapify /v2/places."""
        self._require_capability(PlacesCapability.ATTRACTION_DISCOVERY)
        generic_query = PlaceSearchQuery(
            categories=query.categories,
            latitude=query.latitude,
            longitude=query.longitude,
            radius_meters=query.radius_meters,
            place_id_filter=query.place_id_filter,
            name_filter=query.name_filter,
            conditions=query.conditions,
            limit=query.limit,
            offset=query.offset,
        )
        items = await self._execute_places_query(generic_query)
        return [PlaceRecord(**item) for item in items]

    async def get_place_details(self, query: PlaceDetailsQuery) -> Optional[PlaceRecord]:
        """Fetch enriched place metadata (website, opening_hours, contact, facilities)."""
        self._require_capability(PlacesCapability.PLACE_DETAILS)
        api_key = self._get_required_secret("GEOAPIFY_API_KEY")
        resilience_cfg = getattr(self.provider, "resilience_config", None)
        places_ttl = resilience_cfg.cache_places_ttl_seconds if resilience_cfg else 900.0

        payload, _, _ = await self._request_json(
            "GET",
            f"{self.base_url}/place-details",
            params={"id": query.place_id, "features": "details", "apiKey": api_key},
            cache_ttl_seconds=places_ttl,
        )

        if not isinstance(payload, dict) or not isinstance(payload.get("features"), list):
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected Geoapify /v2/place-details payload.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        self.provider.record_verified_success()
        features = payload["features"]
        if not features or not isinstance(features[0], dict):
            return None

        parsed = self._parse_feature(features[0])
        return PlaceRecord(**parsed) if parsed is not None else None

    async def geocode_location(self, text: str) -> Optional[PlaceGeocodeResult]:
        """Resolve free-form destination text via Geoapify /v1/geocode/search."""
        api_key = self._get_required_secret("GEOAPIFY_API_KEY")
        resilience_cfg = getattr(self.provider, "resilience_config", None)
        geocode_ttl = resilience_cfg.cache_geocode_ttl_seconds if resilience_cfg else 3600.0
        payload, _, _ = await self._request_json(
            "GET",
            "https://api.geoapify.com/v1/geocode/search",
            params={"text": text, "format": "geojson", "limit": 1, "apiKey": api_key},
            cache_ttl_seconds=geocode_ttl,
        )

        if not isinstance(payload, dict) or not isinstance(payload.get("features"), list):
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected Geoapify /v1/geocode/search payload.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        self.provider.record_verified_success()
        features = payload["features"]
        if not features or not isinstance(features[0], dict):
            return None

        parsed = self._parse_feature(features[0])
        if parsed is None or parsed["coordinates"] is None:
            return None

        return PlaceGeocodeResult(
            provider_id=self.provider.provider_id,
            place_id=parsed["place_id"] or None,
            formatted=(parsed["address"].formatted if parsed["address"] else None),
            coordinates=parsed["coordinates"],
            attribution=parsed["attribution"],
        )

    async def reverse_geocode(
        self, latitude: float, longitude: float
    ) -> Optional[PlaceGeocodeResult]:
        """Resolve coordinates to a street/neighborhood address via Geoapify /v1/geocode/reverse."""
        api_key = self._get_required_secret("GEOAPIFY_API_KEY")
        resilience_cfg = getattr(self.provider, "resilience_config", None)
        geocode_ttl = resilience_cfg.cache_geocode_ttl_seconds if resilience_cfg else 3600.0
        payload, _, _ = await self._request_json(
            "GET",
            "https://api.geoapify.com/v1/geocode/reverse",
            params={
                "lat": latitude,
                "lon": longitude,
                "format": "geojson",
                "limit": 1,
                "apiKey": api_key,
            },
            cache_ttl_seconds=geocode_ttl,
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("features"), list):
            return None
        features = payload["features"]
        if not features or not isinstance(features[0], dict):
            return None
        parsed = self._parse_feature(features[0], require_name=False)
        if parsed is None or parsed["coordinates"] is None:
            return None
        return PlaceGeocodeResult(
            provider_id=self.provider.provider_id,
            place_id=parsed["place_id"] or None,
            formatted=(parsed["address"].formatted if parsed["address"] else None),
            coordinates=parsed["coordinates"],
            attribution=parsed["attribution"],
        )

