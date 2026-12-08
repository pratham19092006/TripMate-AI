from typing import Dict, Optional, Type

import httpx

from app.services.buses.adapters import (
    ApifyBusAdapter,
    RedBusBusAdapter,
    TransitlandBusAdapter,
)
from app.services.buses.base import BaseBusAdapter
from app.services.buses.models import (
    BoardingPoint,
    BusCapability,
    BusConnectivityResult,
    BusFareRecord,
    BusOperatorInfo,
    BusScheduleRecord,
    BusSeatAvailability,
    GtfsRealtimeFeedRecord,
    IntercityBusSearchQuery,
    IntercityBusTrip,
    PublicTransitDepartureRecord,
    PublicTransitQuery,
    PublicTransitRouteRecord,
    PublicTransitStopRecord,
)
from app.services.providers import ProviderNotFoundError, ProviderRegistry, get_provider_registry

BUS_ADAPTER_CLASSES: Dict[str, Type[BaseBusAdapter]] = {
    "redbus": RedBusBusAdapter,
    "apify": ApifyBusAdapter,
    "transitland": TransitlandBusAdapter,
}


def get_bus_adapter(
    provider_id: str,
    registry: Optional[ProviderRegistry] = None,
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> BaseBusAdapter:
    """Instantiate a bus/transit adapter backed by the centralized ProviderRegistry."""
    reg = registry or get_provider_registry()
    adapter_cls = BUS_ADAPTER_CLASSES.get(provider_id)
    if adapter_cls is None:
        raise ProviderNotFoundError(provider_id)
    provider = reg.get(provider_id)
    return adapter_cls(provider=provider, transport=transport)


__all__ = [
    "ApifyBusAdapter",
    "BUS_ADAPTER_CLASSES",
    "BaseBusAdapter",
    "BoardingPoint",
    "BusCapability",
    "BusConnectivityResult",
    "BusFareRecord",
    "BusOperatorInfo",
    "BusScheduleRecord",
    "BusSeatAvailability",
    "GtfsRealtimeFeedRecord",
    "IntercityBusSearchQuery",
    "IntercityBusTrip",
    "PublicTransitDepartureRecord",
    "PublicTransitQuery",
    "PublicTransitRouteRecord",
    "PublicTransitStopRecord",
    "RedBusBusAdapter",
    "TransitlandBusAdapter",
    "get_bus_adapter",
]

