from datetime import date, datetime, timezone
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

        radius_meters = int(state.get("hotel_search_radius_meters") or 5000)
        limit = int(state.get("hotel_search_limit") or 10)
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
                        latitude=current_coords.latitude if current_coords else None,
                        longitude=current_coords.longitude if current_coords else None,
                        place_id_filter=current_place_filter if not current_coords else None,
                        radius_meters=radius_meters,
                        categories=[
                            "accommodation.hotel",
                            "accommodation.resort",
                            "accommodation.guest_house",
                            "accommodation.hostel",
                        ],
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
                    f"Accommodation discovery failed on '{pid}' ({exc.category.value})."
                )
                continue

            primary_provider = pid
            accommodations = results

            # Broaden search radius/category once if strict initial circle search found 0 properties
            if not accommodations:
                broad_radius = min(max(radius_meters * 2, 10000), 15000)
                try:
                    broad_results = await adapter.search_accommodations(
                        AccommodationSearchQuery(
                            latitude=current_coords.latitude if current_coords else None,
                            longitude=current_coords.longitude if current_coords else None,
                            place_id_filter=current_place_filter if not current_coords else None,
                            radius_meters=broad_radius,
                            categories=["accommodation"],
                            limit=limit,
                        )
                    )
                    if broad_results:
                        accommodations = broad_results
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

        warnings.append(
            "Accommodation discovery only: Geoapify does not provide live room availability, nightly prices, or booking inventory."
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
            supports_live_pricing=False,
            supports_live_availability=False,
            accommodations=accommodations,
            providers_queried=providers_queried,
            warnings=warnings,
            provider_errors=provider_errors,
        )
        return {"hotel_research": research_state.model_dump(mode="json")}

