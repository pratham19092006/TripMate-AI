from typing import Dict, Optional, Type

import httpx

from app.services.places.adapters import (
    ApifyHotelsAdapter,
    GeoapifyPlacesAdapter,
    SerpApiHotelsAdapter,
)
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
from app.services.providers import ProviderNotFoundError, ProviderRegistry, get_provider_registry

PLACES_ADAPTER_CLASSES: Dict[str, Type[BasePlacesAdapter]] = {
    "serpapi": SerpApiHotelsAdapter,
    "apify": ApifyHotelsAdapter,
    "geoapify": GeoapifyPlacesAdapter,
}


def get_places_adapter(
    provider_id: str = "geoapify",
    registry: Optional[ProviderRegistry] = None,
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> BasePlacesAdapter:
    """Instantiate a places/accommodation adapter backed by ProviderRegistry."""
    reg = registry or get_provider_registry()
    adapter_cls = PLACES_ADAPTER_CLASSES.get(provider_id)
    if adapter_cls is None:
        raise ProviderNotFoundError(provider_id)
    provider = reg.get(provider_id)
    return adapter_cls(provider=provider, transport=transport)


__all__ = [
    "AccommodationPlaceRecord",
    "AccommodationSearchQuery",
    "AttractionSearchQuery",
    "BasePlacesAdapter",
    "GeoapifyPlacesAdapter",
    "PLACES_ADAPTER_CLASSES",
    "PlaceAddress",
    "PlaceContact",
    "PlaceCoordinates",
    "PlaceDetailsQuery",
    "PlaceFacilities",
    "PlaceGeocodeResult",
    "PlaceRecord",
    "PlacesCapability",
    "PlacesConnectivityResult",
    "PlaceSearchQuery",
    "get_places_adapter",
]

