import asyncio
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
from app.services.transport_ranking import classify_availability_status, normalize_positive_price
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
    "prayagraj": "PRYJ",
    "allahabad": "PRYJ",
    "kanpur": "CNB",
    "ayodhya": "AY",
    "gorakhpur": "GKP",
    "mathura": "MTJ",
    "jhansi": "VGLJ",
    "gwalior": "GWL",
    "udaipur": "UDZ",
    "amritsar": "ASR",
    "lucknow": "LKO",
    "bhopal": "BPL",
    "agra": "AGC",
    "kota": "KOTA",
    "rishikesh": "RKSH",
    "haridwar": "HW",
    "dehradun": "DDN",
    "shimla": "SML",
    "chandigarh": "CDG",
    "manali": "CDG",
    "jammu": "JAT",
    "katra": "SVDK",
    "patna": "PNBE",
    "indore": "INDB",
    "nagpur": "NGP",
    "surat": "ST",
    "vadodara": "BRC",
    "ranchi": "RNC",
    "raipur": "R",
    "vijayawada": "BZA",
    "nashik": "NK",
    "guwahati": "GHY",
    "bhubaneswar": "BBS",
    "puri": "PURI",
    "mysuru": "MYS",
    "mysore": "MYS",
    "coimbatore": "CBE",
    "madurai": "MDU",
    "jodhpur": "JU",
    "jaisalmer": "JSM",
    "bikaner": "BKN",
    "ajmer": "AII",
    "tirupati": "TPTY",
    "visakhapatnam": "VSKP",
    "vizag": "VSKP",
    "thiruvananthapuram": "TVC",
    "trivandrum": "TVC",
}


def resolve_station_code(raw_location: str) -> str:
    """Resolve an Indian Railways station code from user location text."""
    cleaned = " ".join(str(raw_location).strip().split())
    if not cleaned:
        raise ValueError("Station location cannot be empty.")

    city_key = cleaned.lower()
    if city_key in _CITY_TO_RAIL_STATION:
        return _CITY_TO_RAIL_STATION[city_key]

    for part in [p.strip().lower() for p in cleaned.split(",") if p.strip()]:
        if part in _CITY_TO_RAIL_STATION:
            return _CITY_TO_RAIL_STATION[part]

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


def _resolve_candidate_classes(
    available_classes: List[str],
    requested_class: str,
    explicit_class: bool,
) -> List[str]:
    """Order candidate classes from provider metadata without hardcoding specific trains."""
    cleaned: List[str] = []
    for raw in available_classes:
        tok = str(raw).strip().upper()
        if tok in _VALID_CLASSES and tok not in cleaned:
            cleaned.append(tok)

    if not cleaned:
        return [requested_class]
    if requested_class in cleaned:
        ordered = [requested_class]
        if not explicit_class:
            ordered.extend(c for c in cleaned if c != requested_class)
        return ordered
    # Requested class isn't carried by this train (e.g. Shatabdi/Vande Bharat CC/EC):
    # use the train's actual available classes rather than forcing an invalid lookup.
    return cleaned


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
        max_trains_to_enrich: int = 10,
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
        raw_return = state.get("return_date")
        return_journey_date = (
            date.fromisoformat(str(raw_return)) if raw_return else None
        )
        if return_journey_date is not None and return_journey_date < journey_date:
            return_journey_date = None
        travelers = int(state["travelers"])
        if travelers < 1:
            raise ValueError("Traveler count must be at least 1.")

        explicit_class = bool(state.get("train_class"))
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

        async def _enrich_leg_trains(
            leg_scheds: List[TrainScheduleRecord],
            leg_orig: str,
            leg_dest: str,
            leg_date: date,
            *,
            include_schedule_details: bool,
            include_live_status: bool,
        ) -> tuple[List[TrainAvailabilityRecord], List[TrainFareRecord]]:
            leg_avail: List[TrainAvailabilityRecord] = []
            leg_fares: List[TrainFareRecord] = []
            max_probe_trains = max(self._max_trains_to_enrich, 10)
            found_confirmed_priced = False

            for idx, train in enumerate(leg_scheds):
                if idx >= max_probe_trains:
                    break

                tnum = train.train_number
                if not tnum:
                    continue

                if include_schedule_details and not train.stops:
                    for adapter in self._ordered_for_capability(
                        adapters, TrainCapability.TRAIN_SCHEDULES, primary_provider
                    ):
                        pid = adapter.provider.provider_id
                        mark_queried(pid)
                        try:
                            detailed = await adapter.get_train_schedule(
                                TrainScheduleQuery(train_number=tnum, journey_date=leg_date)
                            )
                            if detailed.stops:
                                leg_scheds[idx] = train.model_copy(update={"stops": detailed.stops})
                            break
                        except ProviderError as exc:
                            self._record_provider_error(
                                provider_errors, warnings, pid, TrainCapability.TRAIN_SCHEDULES, exc
                            )

                candidate_classes = _resolve_candidate_classes(
                    train.available_classes, travel_class, explicit_class
                )
                train_avail_records: List[TrainAvailabilityRecord] = []
                checked_classes: set[str] = set()
                preferred_class: Optional[str] = None
                avail_adapters = self._ordered_for_capability(
                    adapters, TrainCapability.SEAT_AVAILABILITY, primary_provider
                )

                for cls_candidate in candidate_classes[:3]:
                    if cls_candidate in checked_classes:
                        continue
                    checked_classes.add(cls_candidate)
                    fetched_cls: List[TrainAvailabilityRecord] = []
                    for adapter in avail_adapters:
                        pid = adapter.provider.provider_id
                        mark_queried(pid)
                        try:
                            avail = await adapter.check_seat_availability(
                                TrainAvailabilityQuery(
                                    train_number=tnum,
                                    origin_station=leg_orig,
                                    destination_station=leg_dest,
                                    journey_date=leg_date,
                                    travel_class=cls_candidate,
                                    quota=quota,
                                )
                            )
                            if avail:
                                fetched_cls = avail
                                break
                        except ProviderError as exc:
                            self._record_provider_error(
                                provider_errors, warnings, pid, TrainCapability.SEAT_AVAILABILITY, exc
                            )
                    if fetched_cls:
                        for rec in fetched_cls:
                            train_avail_records.append(rec)
                            if rec.travel_class:
                                checked_classes.add(str(rec.travel_class).strip().upper())
                        best_in_train = next(
                            (
                                rec
                                for rec in train_avail_records
                                if classify_availability_status(rec.availability_text or rec.status)
                                in ("available", "rac")
                            ),
                            None,
                        )
                        if best_in_train is not None:
                            preferred_class = (
                                str(best_in_train.travel_class).strip().upper()
                                if best_in_train.travel_class
                                else cls_candidate
                            )
                            break

                leg_avail.extend(train_avail_records)
                if preferred_class is None:
                    preferred_class = candidate_classes[0]

                train_fare_records: List[TrainFareRecord] = []
                for adapter in self._ordered_for_capability(
                    adapters, TrainCapability.FARES, primary_provider
                ):
                    pid = adapter.provider.provider_id
                    mark_queried(pid)
                    try:
                        fares = await adapter.get_fare_estimate(
                            TrainFareQuery(
                                train_number=tnum,
                                origin_station=leg_orig,
                                destination_station=leg_dest,
                                travel_class=preferred_class,
                                quota=quota,
                            )
                        )
                        if fares:
                            train_fare_records.extend(fares)
                            break
                    except ProviderError as exc:
                        self._record_provider_error(
                            provider_errors, warnings, pid, TrainCapability.FARES, exc
                        )
                leg_fares.extend(train_fare_records)

                has_confirmed_seat = any(
                    classify_availability_status(r.availability_text or r.status) == "available"
                    for r in train_avail_records
                )
                has_valid_fare = any(
                    normalize_positive_price(f.total_fare) is not None for f in train_fare_records
                )
                if has_confirmed_seat and has_valid_fare:
                    found_confirmed_priced = True

                if include_live_status:
                    for adapter in self._ordered_for_capability(
                        adapters, TrainCapability.LIVE_STATUS, primary_provider
                    ):
                        pid = adapter.provider.provider_id
                        mark_queried(pid)
                        try:
                            live = await adapter.get_live_status(
                                TrainLiveStatusQuery(train_number=tnum, journey_date=leg_date)
                            )
                            live_status_records.append(live)
                            break
                        except ProviderError as exc:
                            self._record_provider_error(
                                provider_errors, warnings, pid, TrainCapability.LIVE_STATUS, exc
                            )

            return leg_avail, leg_fares

        # 2, 3, 3b. Run outbound enrichment, STATION_INFO, and return-leg search/enrichment in parallel
        include_live = bool(state.get("include_live_train_status")) or journey_date == date.today()
        station_adapters = self._ordered_for_capability(
            adapters, TrainCapability.STATION_INFO, None
        )

        async def _fetch_station_info() -> List[StationInfoRecord]:
            if not station_adapters:
                warnings.append("No STATION_INFO-capable train provider available; skipped station board.")
                return []
            for adapter in station_adapters:
                pid = adapter.provider.provider_id
                mark_queried(pid)
                try:
                    st_info = await adapter.get_station_info(
                        StationInfoQuery(station_code=origin_station)
                    )
                    return list(st_info)
                except ProviderError as exc:
                    self._record_provider_error(
                        provider_errors, warnings, pid, TrainCapability.STATION_INFO, exc
                    )
            return []

        async def _fetch_return_leg() -> tuple[List[TrainScheduleRecord], List[TrainAvailabilityRecord], List[TrainFareRecord]]:
            if return_journey_date is None:
                return [], [], []
            ret_route_query = TrainRouteQuery(
                origin_station=destination_station,
                destination_station=origin_station,
                journey_date=return_journey_date,
                quota=quota,
            )
            ret_scheds: List[TrainScheduleRecord] = []
            for adapter in self._ordered_for_capability(
                adapters, TrainCapability.TRAIN_SEARCH, primary_provider
            ):
                pid = adapter.provider.provider_id
                mark_queried(pid)
                try:
                    found_ret = await adapter.search_trains_between_stations(ret_route_query)
                    if found_ret:
                        ret_scheds = found_ret
                        break
                except ProviderError as exc:
                    self._record_provider_error(
                        provider_errors, warnings, pid, TrainCapability.TRAIN_SEARCH, exc
                    )
            if not ret_scheds:
                return [], [], []
            ret_avail, ret_fares = await _enrich_leg_trains(
                ret_scheds,
                destination_station,
                origin_station,
                return_journey_date,
                include_schedule_details=False,
                include_live_status=False,
            )
            return ret_scheds, ret_avail, ret_fares

        (availability_records, fare_records), station_records, (
            return_schedules,
            return_availability_records,
            return_fares,
        ) = await asyncio.gather(
            _enrich_leg_trains(
                schedules,
                origin_station,
                destination_station,
                journey_date,
                include_schedule_details=True,
                include_live_status=include_live,
            ),
            _fetch_station_info(),
            _fetch_return_leg(),
        )

        if not schedules and not return_schedules:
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
            return_journey_date=return_journey_date.isoformat() if return_journey_date else None,
            travel_class=travel_class,
            quota=quota,
            searched_at=searched_at,
            primary_provider=primary_provider,
            schedules=schedules,
            return_schedules=return_schedules,
            availability=availability_records,
            return_availability=return_availability_records,
            fares=fare_records,
            return_fares=return_fares,
            live_statuses=live_status_records,
            stations=station_records,
            providers_queried=providers_queried,
            warnings=warnings,
            provider_errors=provider_errors,
        )
        return {"train_research": research_state.model_dump(mode="json")}

