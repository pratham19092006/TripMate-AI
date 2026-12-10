import re
from datetime import date, datetime, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

import httpx

from app.agents.base import AgentExecutionError, BaseAgent
from app.agents.utils import (
    normalize_destination_name,
    resolve_destination_location,
    sanitize_secret_message,
)
from app.graph.state import DestinationResearchState
from app.services.places import get_places_adapter
from app.services.places.base import BasePlacesAdapter
from app.services.places.models import (
    PlaceCoordinates,
    PlaceDetailsQuery,
    PlaceRecord,
    PlacesCapability,
    PlaceSearchQuery,
)
from app.services.providers import (
    ProviderCategory,
    ProviderError,
    ProviderRegistry,
    get_provider_registry,
)

# Verified Geoapify Places v2 categories mapped from TravelPreference values (no bare natural/building noise)
_PREFERENCE_CATEGORY_MAP: Dict[str, Tuple[str, ...]] = {
    "sightseeing": ("tourism.attraction", "tourism.sights"),
    "heritage & culture": ("tourism.sights", "entertainment.museum"),
    "nature & wildlife": ("leisure.park.nature_reserve", "leisure.park", "entertainment.zoo"),
    "adventure": ("tourism.attraction", "sport", "leisure.park"),
    "relaxation": ("leisure.park", "beach"),
    "beaches": ("beach", "beach.beach_resort"),
    "local food": ("catering.restaurant", "catering.cafe"),
    "nightlife": ("adult.nightclub", "catering.restaurant"),
    "shopping": ("commercial.shopping_mall",),
    "family friendly": ("entertainment.theme_park", "entertainment.zoo", "leisure.park"),
}

_DEFAULT_CATEGORIES: Tuple[str, ...] = (
    "tourism.attraction",
    "tourism.sights",
    "entertainment.museum",
    "leisure.park",
)

_HEX_ID_RE = re.compile(r"^[0-9a-f]{20,}$", re.IGNORECASE)


def map_preferences_to_geoapify_categories(preferences: Sequence[str]) -> List[str]:
    """Map traveler preferences to deduplicated Geoapify Places v2 categories."""
    categories: List[str] = []
    seen = set()
    for pref in preferences:
        key = str(pref).strip().lower()
        for cat in _PREFERENCE_CATEGORY_MAP.get(key, ()):
            if cat not in seen:
                seen.add(cat)
                categories.append(cat)

    if not categories:
        return list(_DEFAULT_CATEGORIES)
    return categories


def _deduplicate_places(places: List[PlaceRecord]) -> List[PlaceRecord]:
    """Remove duplicate places by place_id or normalized name + coordinates."""
    deduped: List[PlaceRecord] = []
    seen_ids = set()
    seen_geo_names = set()

    for place in places:
        clean_name = (place.name or "").strip()
        if not clean_name or _HEX_ID_RE.match(clean_name):
            continue
        if place.place_id:
            if place.place_id in seen_ids:
                continue
            seen_ids.add(place.place_id)
        if place.name and place.coordinates:
            geo_key = (
                place.name.strip().lower(),
                round(place.coordinates.latitude, 4),
                round(place.coordinates.longitude, 4),
            )
            if geo_key in seen_geo_names:
                continue
            seen_geo_names.add(geo_key)
        deduped.append(place)
    return deduped


def _rank_places(
    places: List[PlaceRecord],
    requested_categories: Sequence[str],
) -> List[PlaceRecord]:
    """Rank places deterministically using verifiable metadata and distance only."""
    req_set = set(requested_categories)

    def sort_key(place: PlaceRecord) -> Tuple[int, int, int, float]:
        place_cats = set(place.categories)
        overlap = sum(
            1
            for req in req_set
            if req in place_cats or any(pc.startswith(f"{req}.") for pc in place_cats)
        )
        has_name = 1 if (place.name and place.name.strip()) else 0
        metadata_completeness = sum(
            [
                1 if (place.address and place.address.formatted) else 0,
                1 if place.contact else 0,
                1 if place.opening_hours else 0,
            ]
        )
        distance = place.distance_meters if place.distance_meters is not None else float("inf")
        # Descending on overlap, has_name, metadata_completeness; ascending on distance
        return (-overlap, -has_name, -metadata_completeness, distance)

    return sorted(places, key=sort_key)


class DestinationActivitiesAgent(BaseAgent):
    """Operational Destination & Activities Discovery Agent backed by Geoapify."""

    agent_id = "destination_activities_agent"
    display_name = "Destination & Activities Agent"
    description = (
        "Discovers destination sights, museums, parks, beaches, dining, and activities "
        "tailored to traveler preferences via Geoapify Places."
    )
    implemented = True
    required_state_fields = ("destination", "departure_date", "return_date")
    output_state_fields = ("destination_research",)
    provider_categories = (ProviderCategory.HOTELS_AND_PLACES,)

    def __init__(
        self,
        provider_registry: Optional[ProviderRegistry] = None,
        adapter_factory: Optional[Callable[..., BasePlacesAdapter]] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        max_details_to_enrich: int = 3,
    ) -> None:
        self._provider_registry = provider_registry
        self._adapter_factory = adapter_factory or get_places_adapter
        self._transport = transport
        self._max_details_to_enrich = max(0, max_details_to_enrich)

    def should_skip(self, state: Mapping[str, Any]) -> Optional[str]:
        if (
            state.get("include_destination_activities") is False
            or state.get("skip_destination_research") is True
        ):
            return "Skipped because destination research is disabled in request state."
        return None

    async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
        destination_name = normalize_destination_name(str(state["destination"]))
        departure_dt = date.fromisoformat(str(state["departure_date"]))
        return_dt = date.fromisoformat(str(state["return_date"]))
        if return_dt < departure_dt:
            raise ValueError("Return date must not precede departure date.")

        raw_prefs = state.get("travel_preferences") or []
        if not isinstance(raw_prefs, list):
            raise ValueError("travel_preferences must be a list of preference strings.")
        categories = map_preferences_to_geoapify_categories(raw_prefs)

        radius_meters = min(max(int(state.get("destination_search_radius_meters") or 8000), 5000), 10000)
        fetch_limit = min(int(state.get("destination_fetch_limit") or 20), 40)
        max_results = int(state.get("destination_results_limit") or 15)
        searched_at = datetime.now(timezone.utc)

        registry = self._provider_registry or get_provider_registry()
        candidates = registry.get_fallback_candidates(ProviderCategory.HOTELS_AND_PLACES)

        adapters: List[BasePlacesAdapter] = []
        for provider in candidates:
            try:
                adapter = self._adapter_factory(
                    provider.provider_id,
                    registry=registry,
                    transport=self._transport,
                )
                if adapter.supports(PlacesCapability.ATTRACTION_DISCOVERY):
                    adapters.append(adapter)
            except ProviderError:
                continue

        if not adapters:
            failed_state = DestinationResearchState(
                search_status="failed",
                destination=destination_name,
                searched_at=searched_at,
                categories_queried=categories,
                warnings=["No eligible destination discovery providers are configured."],
                provider_errors=[
                    {
                        "provider_id": "places_registry",
                        "category": "configuration",
                        "message": "No configured destination discovery providers available.",
                    }
                ],
            )
            raise AgentExecutionError(
                "No eligible destination discovery providers available in ProviderRegistry.",
                state_updates={"destination_research": failed_state.model_dump(mode="json")},
            )

        search_coords: Optional[PlaceCoordinates] = None
        providers_queried: List[str] = []
        provider_errors: List[Dict[str, Any]] = []
        warnings: List[str] = []
        attractions: List[PlaceRecord] = []
        primary_provider: Optional[str] = None
        attribution: Optional[str] = None

        for adapter in adapters:
            pid = adapter.provider.provider_id
            if pid not in providers_queried:
                providers_queried.append(pid)

            try:
                current_coords, current_place_filter, geo_attr = await resolve_destination_location(
                    state, adapter, destination_name
                )
            except ProviderError as exc:
                provider_errors.append(
                    {
                        "provider_id": pid,
                        "capability": "geocode_location",
                        "category": exc.category.value,
                        "retryable": exc.retryable,
                        "message": sanitize_secret_message(str(exc)),
                    }
                )
                warnings.append(
                    f"Destination geocoding failed on '{pid}' ({exc.category.value})."
                )
                continue

            if current_coords is None and not current_place_filter:
                warnings.append(
                    f"Could not resolve coordinates for destination '{destination_name}' via '{pid}'."
                )
                continue

            if current_coords is not None:
                search_coords = current_coords
            if geo_attr and not attribution:
                attribution = geo_attr

            try:
                raw_places = await adapter.search_places(
                    PlaceSearchQuery(
                        categories=categories,
                        latitude=current_coords.latitude if current_coords else None,
                        longitude=current_coords.longitude if current_coords else None,
                        place_id_filter=current_place_filter if not current_coords else None,
                        radius_meters=radius_meters,
                        conditions=["named"],
                        limit=fetch_limit,
                    )
                )
            except ProviderError as exc:
                provider_errors.append(
                    {
                        "provider_id": pid,
                        "capability": PlacesCapability.ATTRACTION_DISCOVERY.value,
                        "category": exc.category.value,
                        "retryable": exc.retryable,
                        "message": sanitize_secret_message(str(exc)),
                    }
                )
                warnings.append(
                    f"Destination places query failed on '{pid}' ({exc.category.value})."
                )
                continue

            primary_provider = pid
            filtered = [
                p
                for p in raw_places
                if p.distance_meters is None or p.distance_meters <= radius_meters
            ]
            deduped = _deduplicate_places(filtered)
            ranked = _rank_places(deduped, categories)[:max_results]
            attractions = ranked

            # If preference-specific categories returned 0 sights, retry once with general sightseeing
            if not attractions and categories != list(_DEFAULT_CATEGORIES):
                broad_radius = min(max(radius_meters * 2, 15000), 25000)
                try:
                    fallback_raw = await adapter.search_places(
                        PlaceSearchQuery(
                            categories=list(_DEFAULT_CATEGORIES),
                            latitude=current_coords.latitude if current_coords else None,
                            longitude=current_coords.longitude if current_coords else None,
                            place_id_filter=current_place_filter if not current_coords else None,
                            radius_meters=broad_radius,
                            conditions=["named"],
                            limit=fetch_limit,
                        )
                    )
                    fallback_deduped = _deduplicate_places(fallback_raw)
                    attractions = _rank_places(fallback_deduped, _DEFAULT_CATEGORIES)[:max_results]
                    if attractions:
                        warnings.append(
                            f"Broadened attraction categories to general sights around '{destination_name}'."
                        )
                except ProviderError:
                    pass

            if (
                attractions
                and self._max_details_to_enrich > 0
                and adapter.supports(PlacesCapability.PLACE_DETAILS)
            ):
                for idx, place in enumerate(attractions[: self._max_details_to_enrich]):
                    if not place.place_id:
                        continue
                    if place.contact and place.opening_hours and place.facilities:
                        continue
                    try:
                        details = await adapter.get_place_details(
                            PlaceDetailsQuery(place_id=place.place_id)
                        )
                    except ProviderError as exc:
                        warnings.append(
                            f"Place details enrichment skipped for '{place.place_id}' ({exc.category.value})."
                        )
                        continue

                    if details is not None:
                        attractions[idx] = place.model_copy(
                            update={
                                "contact": place.contact or details.contact,
                                "opening_hours": place.opening_hours or details.opening_hours,
                                "facilities": place.facilities or details.facilities,
                                "image_url": place.image_url or details.image_url,
                                "attribution": place.attribution or details.attribution,
                            }
                        )

            if attractions:
                for item in attractions:
                    if item.attribution:
                        attribution = item.attribution
                        break
                break

            warnings.append(
                f"Provider '{pid}' returned 0 attractions matching preferences near '{destination_name}'."
            )

        if not attractions and provider_errors and primary_provider is None:
            failed_state = DestinationResearchState(
                search_status="failed",
                destination=destination_name,
                search_location=search_coords,
                searched_at=searched_at,
                categories_queried=categories,
                providers_queried=providers_queried,
                warnings=warnings,
                provider_errors=provider_errors,
            )
            raise AgentExecutionError(
                "Destination & activities discovery failed across configured providers.",
                state_updates={"destination_research": failed_state.model_dump(mode="json")},
            )

        if not attractions:
            search_status = "no_results"
        elif provider_errors:
            search_status = "partial_failure"
        else:
            search_status = "completed"

        research_state = DestinationResearchState(
            search_status=search_status,
            destination=destination_name,
            search_location=search_coords,
            searched_at=searched_at,
            primary_provider=primary_provider,
            attribution=attribution,
            categories_queried=categories,
            attractions=attractions,
            providers_queried=providers_queried,
            warnings=warnings,
            provider_errors=provider_errors,
        )
        return {"destination_research": research_state.model_dump(mode="json")}

