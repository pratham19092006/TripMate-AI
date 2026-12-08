from typing import Dict, Optional, Type

import httpx

from app.services.providers import ProviderNotFoundError, ProviderRegistry, get_provider_registry
from app.services.trains.adapters import RailCoreTrainAdapter, RailRadarTrainAdapter
from app.services.trains.base import BaseTrainAdapter
from app.services.trains.models import (
    StationBoardTrain,
    StationInfoQuery,
    StationInfoRecord,
    TrainAvailabilityQuery,
    TrainAvailabilityRecord,
    TrainCapability,
    TrainConnectivityResult,
    TrainFareQuery,
    TrainFareRecord,
    TrainLiveStatusQuery,
    TrainLiveStatusRecord,
    TrainRouteQuery,
    TrainScheduleQuery,
    TrainScheduleRecord,
    TrainStop,
)

TRAIN_ADAPTER_CLASSES: Dict[str, Type[BaseTrainAdapter]] = {
    "railcore": RailCoreTrainAdapter,
    "railradar": RailRadarTrainAdapter,
}


def get_train_adapter(
    provider_id: str,
    registry: Optional[ProviderRegistry] = None,
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> BaseTrainAdapter:
    """Instantiate a train adapter backed by the centralized ProviderRegistry."""
    reg = registry or get_provider_registry()
    adapter_cls = TRAIN_ADAPTER_CLASSES.get(provider_id)
    if adapter_cls is None:
        raise ProviderNotFoundError(provider_id)
    provider = reg.get(provider_id)
    return adapter_cls(provider=provider, transport=transport)


__all__ = [
    "BaseTrainAdapter",
    "RailCoreTrainAdapter",
    "RailRadarTrainAdapter",
    "StationBoardTrain",
    "StationInfoQuery",
    "StationInfoRecord",
    "TRAIN_ADAPTER_CLASSES",
    "TrainAvailabilityQuery",
    "TrainAvailabilityRecord",
    "TrainCapability",
    "TrainConnectivityResult",
    "TrainFareQuery",
    "TrainFareRecord",
    "TrainLiveStatusQuery",
    "TrainLiveStatusRecord",
    "TrainRouteQuery",
    "TrainScheduleQuery",
    "TrainScheduleRecord",
    "TrainStop",
    "get_train_adapter",
]

