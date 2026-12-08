from typing import Dict, Optional, Type

import httpx

from app.services.flights.adapters import (
    AviationstackFlightAdapter,
    DuffelFlightAdapter,
    OAGConnectionsFlightAdapter,
    OAGFlightAdapter,
    OpenSkyFlightAdapter,
    SerpApiFlightAdapter,
)
from app.services.flights.base import BaseFlightAdapter
from app.services.flights.models import (
    AircraftStateRecord,
    AircraftTrackingQuery,
    FlightCapability,
    FlightOffer,
    FlightOfferQuery,
    FlightScheduleQuery,
    FlightScheduleRecord,
    FlightSegment,
    FlightStatusQuery,
    ProviderConnectivityResult,
)
from app.services.providers import ProviderNotFoundError, ProviderRegistry, get_provider_registry

FLIGHT_ADAPTER_CLASSES: Dict[str, Type[BaseFlightAdapter]] = {
    "serpapi": SerpApiFlightAdapter,
    "duffel": DuffelFlightAdapter,
    "oag": OAGFlightAdapter,
    "oag_connections": OAGConnectionsFlightAdapter,
    "aviationstack": AviationstackFlightAdapter,
    "opensky": OpenSkyFlightAdapter,
}


def get_flight_adapter(
    provider_id: str,
    registry: Optional[ProviderRegistry] = None,
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> BaseFlightAdapter:
    """Instantiate a flight adapter backed by the centralized ProviderRegistry."""
    reg = registry or get_provider_registry()
    adapter_cls = FLIGHT_ADAPTER_CLASSES.get(provider_id)
    if adapter_cls is None:
        raise ProviderNotFoundError(provider_id)
    provider = reg.get(provider_id)
    return adapter_cls(provider=provider, transport=transport)


__all__ = [
    "AircraftStateRecord",
    "AircraftTrackingQuery",
    "AviationstackFlightAdapter",
    "BaseFlightAdapter",
    "DuffelFlightAdapter",
    "FLIGHT_ADAPTER_CLASSES",
    "FlightCapability",
    "FlightOffer",
    "FlightOfferQuery",
    "FlightScheduleQuery",
    "FlightScheduleRecord",
    "FlightSegment",
    "FlightStatusQuery",
    "OAGConnectionsFlightAdapter",
    "OAGFlightAdapter",
    "OpenSkyFlightAdapter",
    "ProviderConnectivityResult",
    "SerpApiFlightAdapter",
    "get_flight_adapter",
]

