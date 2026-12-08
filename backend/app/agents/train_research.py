import re
from datetime import date, datetime, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional

import httpx

from app.agents.base import AgentExecutionError, BaseAgent
from app.graph.state import TrainResearchState
from app.services.providers import (
    ProviderCategory,
    ProviderError,
    ProviderRegistry,
    get_provider_registry,
)
from app.services.trains import get_train_adapter
from app.services.trains.base import BaseTrainAdapter
from app.services.trains.models import (
    StationInfoQuery,
    StationInfoRecord,
    TrainAvailabilityQuery,
    TrainAvailabilityRecord,
    TrainCapability,
    TrainFareQuery,
    TrainFareRecord,
    TrainLiveStatusQuery,
    TrainLiveStatusRecord,
    TrainRouteQuery,
    TrainScheduleQuery,
    TrainScheduleRecord,
)

_PAREN_CODE_RE = re.compile(r"\(([A-Za-z0-9]{2,5})\)")
_SECRET_QUERY_RE = re.compile(r"(api_key|apiKey|access_key|token)=([^&\s]+)", re.IGNORECASE)

_VALID_CLASSES = {"1A", "2A", "3A", "3E", "CC", "EC", "SL", "2S", "FC"}
_VALID_QUOTAS = {"GN", "TQ", "PT", "LD", "SS", "HP"}

_AIRPORT_ONLY_CODES = {"DEL", "BOM", "GOI", "BLR", "MAA", "CCU", "HYD", "COK", "AMD", "ATQ"}

_CITY_TO_RAIL_STATION: Dict[str, str] = {
    "delhi": "NDLS",
    "new delhi": "NDLS",
    "mumbai": "MMCT",
    "bombay": "MMCT",
    "goa": "MAO",
    "madgaon": "MAO",
    "bengaluru": "SBC",
    "bangalore": "SBC",
    "chennai": "MAS",
    "kolkata": "HWH",
    "hyderabad": "SC",
    "jaipur": "JP",
    "kochi": "ERS",
    "cochin": "ERS",
    "pune": "PUNE",
    "ahmedabad": "ADI",
    "varanasi": "BSB",
    "udaipur": "UDZ",
    "amritsar": "ASR",
    "lucknow": "LKO",
    "bhopal": "BPL",
    "agra": "AGC",
    "kota": "KOTA",
}


def resolve_station_code(raw_location: str) -> str:
    """Resolve an Indian Railways station code from user location text."""
    cleaned = " ".join(str(raw_location).strip().split())
    if not cleaned:
        raise ValueError("Station location cannot be empty.")

    city_key = cleaned.lower()
    if city_key in _CITY_TO_RAIL_STATION:
        return _CITY_TO_RAIL_STATION[city_key]

    paren_match = _PAREN_CODE_RE.search(cleaned)
    if paren_match:
        code = paren_match.group(1).upper()
        if code in _AIRPORT_ONLY_CODES:
            prefix = cleaned[: paren_match.start()].strip().lower()
            if prefix in _CITY_TO_RAIL_STATION:
                return _CITY_TO_RAIL_STATION[prefix]
        return code

    if 2 <= len(cleaned) <= 5 and cleaned.isalnum() and cleaned.upper() not in _AIRPORT_ONLY_CODES:
        return cleaned.upper()

    raise ValueError(
        f"Could not resolve a railway station code from '{cleaned}'. "
        "Provide a station code such as 'New Delhi (NDLS)'."
    )


def _sanitize_message(message: str) -> str:
    return _SECRET_QUERY_RE.sub(r"\1=[REDACTED]", message)


class TrainResearchAgent(BaseAgent):
    """Operational Train Research Agent integrating RailCore and RailRadar adapters."""

    agent_id = "train_research_agent"
    display_name = "Train Research Agent"
    description = (
        "Researches trains between stations, schedules, seat availability (RAC/WL), "
        "fare breakdowns, live running status, and station boards."
    )
    implemented = True
    required_state_fields = ("source", "destination", "departure_date", "travelers")
    output_state_fields = ("train_research",)
    provider_categories = (ProviderCategory.TRAINS,)

    def __init__(
        self,
        provider_registry: Optional[ProviderRegistry] = None,
        adapter_factory: Optional[Callable[..., BaseTrainAdapter]] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        max_trains_to_enrich: int = 2,
    ) -> None:
        self._provider_registry = provider_registry
        self._adapter_factory = adapter_factory or get_train_adapter
        self._transport = transport
        self._max_trains_to_enrich = max(1, max_trains_to_enrich)

    def should_skip(self, state: Mapping[str, Any]) -> Optional[str]:
        pref = str(state.get("transport_preference", "any")).lower()
        if pref not in ("any", "train"):
            return f"Skipped because transport_preference is '{pref}'."
        return None

    def _ordered_for_capability(
        self,
        adapters: List[BaseTrainAdapter],
        capability: TrainCapability,
        preferred_provider_id: Optional[str],
    ) -> List[BaseTrainAdapter]:
        capable = [a for a in adapters if a.supports(capability)]
        if preferred_provider_id:
            capable.sort(
                key=lambda a: (0 if a.provider.provider_id == preferred_provider_id else 1)
            )
        return capable

    def _record_provider_error(
        self,
        provider_errors: List[Dict[str, Any]],
        warnings: List[str],
        provider_id: str,
        capability: TrainCapability,
        exc: ProviderError,
    ) -> None:
        provider_errors.append(
            {
                "provider_id": provider_id,
                "capability": capability.value,
                "category": exc.category.value,
                "retryable": exc.retryable,
                "message": _sanitize_message(str(exc)),
            }
        )
        warnings.append(
            f"Train provider '{provider_id}' failed during {capability.value} ({exc.category.value})."
        )

    async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
        origin_station = resolve_station_code(str(state["source"]))
        destination_station = resolve_station_code(str(state["destination"]))
        if origin_station == destination_station:
            raise ValueError("Origin and destination railway station codes must differ.")

        journey_date = date.fromisoformat(str(state["departure_date"]))
        travelers = int(state["travelers"])
        if travelers < 1:
            raise ValueError("Traveler count must be at least 1.")

        travel_class = str(state.get("train_class") or "3A").strip().upper()
        if travel_class not in _VALID_CLASSES:
            raise ValueError(
                f"Unsupported rail travel class '{travel_class}'. Choose from: {', '.join(sorted(_VALID_CLASSES))}."
            )

        quota = str(state.get("train_quota") or "GN").strip().upper()
        if quota not in _VALID_QUOTAS:
            raise ValueError(
                f"Unsupported rail quota '{quota}'. Choose from: {', '.join(sorted(_VALID_QUOTAS))}."
            )

        searched_at = datetime.now(timezone.utc)
        registry = self._provider_registry or get_provider_registry()
        candidates = registry.get_fallback_candidates(ProviderCategory.TRAINS)

        adapters: List[BaseTrainAdapter] = []
        for provider in candidates:
            try:
                adapters.append(
                    self._adapter_factory(
                        provider.provider_id,
                        registry=registry,
                        transport=self._transport,
                    )
                )
            except ProviderError:
                continue

        providers_queried: List[str] = []
        provider_errors: List[Dict[str, Any]] = []
        warnings: List[str] = []

        def mark_queried(pid: str) -> None:
            if pid not in providers_queried:
                providers_queried.append(pid)

        search_adapters = self._ordered_for_capability(adapters, TrainCapability.TRAIN_SEARCH, None)
        if not search_adapters:
            failed_state = TrainResearchState(
                search_status="failed",
                origin_station=origin_station,
                destination_station=destination_station,
                journey_date=journey_date.isoformat(),
                travel_class=travel_class,
                quota=quota,
                searched_at=searched_at,
                warnings=["No eligible train providers are configured in ProviderRegistry."],
                provider_errors=[
                    {
                        "provider_id": "train_registry",
                        "category": "configuration",
                        "message": "No configured train providers available.",
                    }
                ],
            )
            raise AgentExecutionError(
                "No eligible train providers available in ProviderRegistry.",
                state_updates={"train_research": failed_state.model_dump(mode="json")},
            )

        # 1. Search trains between stations (with controlled fallback)
        schedules: List[TrainScheduleRecord] = []
        primary_provider: Optional[str] = None
        route_query = TrainRouteQuery(
            origin_station=origin_station,
            destination_station=destination_station,
            journey_date=journey_date,
            quota=quota,
        )

        for adapter in search_adapters:
            pid = adapter.provider.provider_id
            mark_queried(pid)
            try:
                found = await adapter.search_trains_between_stations(route_query)
            except ProviderError as exc:
                self._record_provider_error(
                    provider_errors, warnings, pid, TrainCapability.TRAIN_SEARCH, exc
                )
                continue

            if found:
                schedules = found
                primary_provider = pid
                break
            warnings.append(f"Train provider '{pid}' returned 0 trains for {origin_station}->{destination_station}.")

        if not schedules and provider_errors:
            failed_state = TrainResearchState(
                search_status="failed",
                origin_station=origin_station,
                destination_station=destination_station,
                journey_date=journey_date.isoformat(),
                travel_class=travel_class,
                quota=quota,
                searched_at=searched_at,
                providers_queried=providers_queried,
                warnings=warnings,
                provider_errors=provider_errors,
            )
            raise AgentExecutionError(
                "All attempted train search providers failed.",
                state_updates={"train_research": failed_state.model_dump(mode="json")},
            )

        availability_records: List[TrainAvailabilityRecord] = []
        fare_records: List[TrainFareRecord] = []
        live_status_records: List[TrainLiveStatusRecord] = []
        station_records: List[StationInfoRecord] = []

        # 2. Enrich top matching trains without duplicate calls
        top_trains = schedules[: self._max_trains_to_enrich]
        include_live = bool(state.get("include_live_train_status")) or journey_date == date.today()

        for idx, train in enumerate(top_trains):
            tnum = train.train_number
            if not tnum:
                continue

            # 2a. Detailed stops/schedule if not already included
            if not train.stops:
                for adapter in self._ordered_for_capability(
                    adapters, TrainCapability.TRAIN_SCHEDULES, primary_provider
                ):
                    pid = adapter.provider.provider_id
                    mark_queried(pid)
                    try:
                        detailed = await adapter.get_train_schedule(
                            TrainScheduleQuery(train_number=tnum, journey_date=journey_date)
                        )
                        if detailed.stops:
                            schedules[idx] = train.model_copy(update={"stops": detailed.stops})
                        break
                    except ProviderError as exc:
                        self._record_provider_error(
                            provider_errors, warnings, pid, TrainCapability.TRAIN_SCHEDULES, exc
                        )

            # 2b. Seat availability (RAC / WL / Available)
            for adapter in self._ordered_for_capability(
                adapters, TrainCapability.SEAT_AVAILABILITY, primary_provider
            ):
                pid = adapter.provider.provider_id
                mark_queried(pid)
                try:
                    avail = await adapter.check_seat_availability(
                        TrainAvailabilityQuery(
                            train_number=tnum,
                            origin_station=origin_station,
                            destination_station=destination_station,
                            journey_date=journey_date,
                            travel_class=travel_class,
                            quota=quota,
                        )
                    )
                    if avail:
                        availability_records.extend(avail)
                        break
                except ProviderError as exc:
                    self._record_provider_error(
                        provider_errors, warnings, pid, TrainCapability.SEAT_AVAILABILITY, exc
                    )

            # 2c. Fare estimates
            for adapter in self._ordered_for_capability(
                adapters, TrainCapability.FARES, primary_provider
            ):
                pid = adapter.provider.provider_id
                mark_queried(pid)
                try:
                    fares = await adapter.get_fare_estimate(
                        TrainFareQuery(
                            train_number=tnum,
                            origin_station=origin_station,
                            destination_station=destination_station,
                            travel_class=travel_class,
                            quota=quota,
                        )
                    )
                    if fares:
                        fare_records.extend(fares)
                        break
                except ProviderError as exc:
                    self._record_provider_error(
                        provider_errors, warnings, pid, TrainCapability.FARES, exc
                    )

            # 2d. Live train status (for today's departures or when explicitly requested)
            if include_live:
                for adapter in self._ordered_for_capability(
                    adapters, TrainCapability.LIVE_STATUS, primary_provider
                ):
                    pid = adapter.provider.provider_id
                    mark_queried(pid)
                    try:
                        live = await adapter.get_live_status(
                            TrainLiveStatusQuery(train_number=tnum, journey_date=journey_date)
                        )
                        live_status_records.append(live)
                        break
                    except ProviderError as exc:
                        self._record_provider_error(
                            provider_errors, warnings, pid, TrainCapability.LIVE_STATUS, exc
                        )

        # 3. Station info strictly via STATION_INFO-capable providers (e.g., RailRadar)
        station_adapters = self._ordered_for_capability(
            adapters, TrainCapability.STATION_INFO, None
        )
        if station_adapters:
            for adapter in station_adapters:
                pid = adapter.provider.provider_id
                mark_queried(pid)
                try:
                    st_info = await adapter.get_station_info(
                        StationInfoQuery(station_code=origin_station)
                    )
                    station_records.extend(st_info)
                    break
                except ProviderError as exc:
                    self._record_provider_error(
                        provider_errors, warnings, pid, TrainCapability.STATION_INFO, exc
                    )
        else:
            warnings.append("No STATION_INFO-capable train provider available; skipped station board.")

        if not schedules:
            search_status = "no_results"
        elif provider_errors:
            search_status = "partial_failure"
        else:
            search_status = "completed"

        research_state = TrainResearchState(
            search_status=search_status,
            origin_station=origin_station,
            destination_station=destination_station,
            journey_date=journey_date.isoformat(),
            travel_class=travel_class,
            quota=quota,
            searched_at=searched_at,
            primary_provider=primary_provider,
            schedules=schedules,
            availability=availability_records,
            fares=fare_records,
            live_statuses=live_status_records,
            stations=station_records,
            providers_queried=providers_queried,
            warnings=warnings,
            provider_errors=provider_errors,
        )
        return {"train_research": research_state.model_dump(mode="json")}

