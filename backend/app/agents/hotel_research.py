from datetime import date, datetime, timezone
import math
from typing import Any, Callable, Dict, List, Mapping, Optional

import httpx

from app.agents.base import AgentExecutionError, BaseAgent
from app.agents.utils import (
    normalize_destination_name,
    resolve_destination_location,
    sanitize_secret_message,
)
from app.graph.state import HotelResearchState
from app.services.places import get_places_adapter
from app.services.places.base import BasePlacesAdapter
from app.services.places.models import (
    AccommodationPlaceRecord,
    AccommodationSearchQuery,
    PlaceAddress,
    PlaceCoordinates,
    PlaceDetailsQuery,
    PlacesCapability,
)
from app.services.providers import (
    ProviderCategory,
    ProviderError,
    ProviderRegistry,
    get_provider_registry,
)

class HotelResearchAgent(BaseAgent):
    """Operational Hotel & Accommodation Discovery Agent backed by Geoapify."""

    agent_id = "hotel_research_agent"
    display_name = "Hotel Research Agent"
    description = (
        "Discovers accommodation properties near the destination using Geoapify "
        "(place discovery only; no live room rates or booking inventory)."
    )
    implemented = True
    required_state_fields = ("destination", "departure_date", "return_date", "travelers")
    output_state_fields = ("hotel_research",)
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
        if state.get("include_hotel_recommendations") is False:
            return "Skipped because include_hotel_recommendations is false."
        return None

    async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
        destination_name = normalize_destination_name(str(state["destination"]))
        departure_dt = date.fromisoformat(str(state["departure_date"]))
        return_dt = date.fromisoformat(str(state["return_date"]))
        if return_dt < departure_dt:
            raise ValueError("Return date must not precede departure date.")
        if int(state["travelers"]) < 1:
            raise ValueError("Traveler count must be at least 1.")

        radius_meters = min(max(int(state.get("hotel_search_radius_meters") or 8000), 5000), 10000)
        limit = int(state.get("hotel_search_limit") or 15)
        currency = str(state.get("currency") or "INR").strip().upper()
        adults = int(state["travelers"])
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
                if adapter.supports(PlacesCapability.ACCOMMODATION_DISCOVERY):
                    adapters.append(adapter)
            except ProviderError:
                continue

        if not adapters:
            failed_state = HotelResearchState(
                search_status="failed",
                destination=destination_name,
                searched_at=searched_at,
                warnings=["No eligible accommodation discovery providers are configured."],
                provider_errors=[
                    {
                        "provider_id": "places_registry",
                        "category": "configuration",
                        "message": "No configured accommodation discovery providers available.",
                    }
                ],
            )
            raise AgentExecutionError(
                "No eligible accommodation discovery providers available in ProviderRegistry.",
                state_updates={"hotel_research": failed_state.model_dump(mode="json")},
            )

        search_coords: Optional[PlaceCoordinates] = None
        providers_queried: List[str] = []
        provider_errors: List[Dict[str, Any]] = []
        warnings: List[str] = []
        accommodations: List[AccommodationPlaceRecord] = []
        primary_provider: Optional[str] = None
        attribution: Optional[str] = None

        for adapter in adapters:
            pid = adapter.provider.provider_id
            if pid not in providers_queried:
                providers_queried.append(pid)

            is_city_dated_provider = pid in ("serpapi", "apify") or adapter.supports(
                PlacesCapability.LIVE_HOTEL_PRICING
            )
            current_coords = None
            current_place_filter = None

            if not is_city_dated_provider:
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
                        f"Could not geocode destination '{destination_name}' via '{pid}'."
                    )
                    continue

                if current_coords is not None:
                    search_coords = current_coords
                if geo_attr and not attribution:
                    attribution = geo_attr

            try:
                results = await adapter.search_accommodations(
                    AccommodationSearchQuery(
                        city=destination_name,
                        check_in_date=departure_dt.isoformat(),
                        check_out_date=return_dt.isoformat(),
                        adults=adults,
                        currency=currency,
                        latitude=current_coords.latitude if current_coords else None,
                        longitude=current_coords.longitude if current_coords else None,
                        place_id_filter=current_place_filter if not current_coords else None,
                        radius_meters=radius_meters,
                        categories=[
                            "accommodation.hotel",
                            "accommodation.guest_house",
                            "accommodation.hostel",
                            "accommodation.apartment",
                        ],
                        conditions=["named"],
                        limit=limit,
                    )
                )
            except ProviderError as exc:
                provider_errors.append(
                    {
                        "provider_id": pid,
                        "capability": PlacesCapability.ACCOMMODATION_DISCOVERY.value,
                        "category": exc.category.value,
                        "retryable": exc.retryable,
                        "message": sanitize_secret_message(str(exc)),
                    }
                )
                warnings.append(
                    f"Accommodation search failed on '{pid}' ({exc.category.value}): {sanitize_secret_message(str(exc))}"
                )
                continue

            primary_provider = pid
            accommodations = [h for h in results if h.name and h.name.strip()]

            # Broaden search radius once for spatial discovery providers if 0 properties found
            if not accommodations and not is_city_dated_provider:
                broad_radius = 10000
                try:
                    broad_results = await adapter.search_accommodations(
                        AccommodationSearchQuery(
                            city=destination_name,
                            latitude=current_coords.latitude if current_coords else None,
                            longitude=current_coords.longitude if current_coords else None,
                            place_id_filter=current_place_filter if not current_coords else None,
                            radius_meters=broad_radius,
                            categories=[
                                "accommodation.hotel",
                                "accommodation.guest_house",
                                "accommodation.hostel",
                                "accommodation.apartment",
                            ],
                            conditions=["named"],
                            limit=limit,
                        )
                    )
                    broad_named = [h for h in broad_results if h.name and h.name.strip()]
                    if broad_named:
                        accommodations = broad_named
                        warnings.append(
                            f"Expanded accommodation search radius to {round(broad_radius / 1000)} km around '{destination_name}'."
                        )
                except ProviderError:
                    pass

            # Enrich top properties with Place Details if contact/hours/facilities are missing
            if (
                accommodations
                and self._max_details_to_enrich > 0
                and adapter.supports(PlacesCapability.PLACE_DETAILS)
            ):
                for idx, hotel in enumerate(accommodations[: self._max_details_to_enrich]):
                    if not hotel.place_id:
                        continue
                    if hotel.contact and hotel.opening_hours and hotel.facilities:
                        continue
                    try:
                        details = await adapter.get_place_details(
                            PlaceDetailsQuery(place_id=hotel.place_id)
                        )
                    except ProviderError as exc:
                        warnings.append(
                            f"Place details enrichment skipped for '{hotel.place_id}' ({exc.category.value})."
                        )
                        continue

                    if details is not None:
                        accommodations[idx] = hotel.model_copy(
                            update={
                                "contact": hotel.contact or details.contact,
                                "opening_hours": hotel.opening_hours or details.opening_hours,
                                "facilities": hotel.facilities or details.facilities,
                                "stars": hotel.stars or details.stars,
                                "image_url": hotel.image_url or details.image_url,
                                "attribution": hotel.attribution or details.attribution,
                            }
                        )

            if accommodations:
                # Reverse-geocode missing addresses via Geoapify and compute distance from center
                geo_adapter = next(
                    (a for a in adapters if hasattr(a, "reverse_geocode")),
                    None,
                )
                if search_coords is None and geo_adapter is not None:
                    try:
                        search_coords, _, geo_attr = await resolve_destination_location(
                            state, geo_adapter, destination_name
                        )
                        if geo_attr and not attribution:
                            attribution = geo_attr
                    except ProviderError:
                        pass

                enriched_accoms: List[AccommodationPlaceRecord] = []
                reverse_count = 0
                for hotel in accommodations:
                    updates: Dict[str, Any] = {}
                    if (
                        (not hotel.address or not hotel.address.formatted)
                        and hotel.coordinates is not None
                        and geo_adapter is not None
                        and reverse_count < 5
                    ):
                        reverse_count += 1
                        try:
                            rev = await geo_adapter.reverse_geocode(  # type: ignore[attr-defined]
                                hotel.coordinates.latitude, hotel.coordinates.longitude
                            )
                            if rev and rev.formatted:
                                updates["address"] = PlaceAddress(formatted=rev.formatted)
                        except ProviderError:
                            pass
                    if (
                        hotel.distance_meters is None
                        and search_coords is not None
                        and hotel.coordinates is not None
                    ):
                        lat1, lon1 = math.radians(search_coords.latitude), math.radians(search_coords.longitude)
                        lat2, lon2 = math.radians(hotel.coordinates.latitude), math.radians(hotel.coordinates.longitude)
                        dlat, dlon = lat2 - lat1, lon2 - lon1
                        a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
                        updates["distance_meters"] = round(6371000.0 * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a)), 1)
                    enriched_accoms.append(hotel.model_copy(update=updates) if updates else hotel)

                accommodations = sorted(
                    enriched_accoms,
                    key=lambda h: (
                        0 if (h.price_per_night is not None or h.total_price is not None) else 1,
                        h.price_per_night
                        if h.price_per_night is not None
                        else (h.total_price if h.total_price is not None else float("inf")),
                    ),
                )
                for item in accommodations:
                    if item.attribution:
                        attribution = item.attribution
                        break
                break

            warnings.append(
                f"Provider '{pid}' returned 0 accommodation properties near '{destination_name}'."
            )

        if not accommodations and provider_errors and primary_provider is None:
            failed_state = HotelResearchState(
                search_status="failed",
                destination=destination_name,
                search_location=search_coords,
                searched_at=searched_at,
                providers_queried=providers_queried,
                warnings=warnings,
                provider_errors=provider_errors,
            )
            raise AgentExecutionError(
                "Accommodation discovery failed across configured places providers.",
                state_updates={"hotel_research": failed_state.model_dump(mode="json")},
            )

        has_live_pricing = any(a.supports_live_pricing for a in accommodations)
        has_live_avail = any(a.supports_live_availability for a in accommodations)
        if accommodations and not has_live_pricing:
            warnings.append(
                f"Accommodation discovery via '{primary_provider or 'geoapify'}' does not include live room rates or booking inventory."
            )

        if not accommodations:
            search_status = "no_results"
        elif provider_errors:
            search_status = "partial_failure"
        else:
            search_status = "completed"

        research_state = HotelResearchState(
            search_status=search_status,
            destination=destination_name,
            search_location=search_coords,
            searched_at=searched_at,
            primary_provider=primary_provider,
            attribution=attribution,
            supports_live_pricing=has_live_pricing,
            supports_live_availability=has_live_avail,
            accommodations=accommodations,
            providers_queried=providers_queried,
            warnings=warnings,
            provider_errors=provider_errors,
        )
        return {"hotel_research": research_state.model_dump(mode="json")}

