from typing import Dict, Optional, Type

import httpx

from app.services.providers import ProviderNotFoundError, ProviderRegistry, get_provider_registry
from app.services.routing.adapters import (
    HeiGITRoutingAdapter,
    OpenRouteServiceRoutingAdapter,
)
from app.services.routing.base import BaseRoutingAdapter
from app.services.routing.models import (
    DirectionsQuery,
    DistanceMatrixResult,
    GeoCoordinate,
    GeocodeQuery,
    GeocodeResult,
    MatrixQuery,
    RouteResult,
    RouteStep,
    RoutingCapability,
    RoutingConnectivityResult,
    TravelProfile,
)

ROUTING_ADAPTER_CLASSES: Dict[str, Type[BaseRoutingAdapter]] = {
    "heigit": HeiGITRoutingAdapter,
    "openrouteservice": OpenRouteServiceRoutingAdapter,
}


def get_routing_adapter(
    provider_id: str = "heigit",
    registry: Optional[ProviderRegistry] = None,
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> BaseRoutingAdapter:
    """Instantiate a maps/routing adapter backed by ProviderRegistry."""
    reg = registry or get_provider_registry()
    adapter_cls = ROUTING_ADAPTER_CLASSES.get(provider_id)
    if adapter_cls is None:
        raise ProviderNotFoundError(provider_id)
    provider = reg.get(provider_id)
    return adapter_cls(provider=provider, transport=transport)


__all__ = [
    "BaseRoutingAdapter",
    "DirectionsQuery",
    "DistanceMatrixResult",
    "GeoCoordinate",
    "GeocodeQuery",
    "GeocodeResult",
    "HeiGITRoutingAdapter",
    "MatrixQuery",
    "OpenRouteServiceRoutingAdapter",
    "ROUTING_ADAPTER_CLASSES",
    "RouteResult",
    "RouteStep",
    "RoutingCapability",
    "RoutingConnectivityResult",
    "TravelProfile",
    "get_routing_adapter",
]

