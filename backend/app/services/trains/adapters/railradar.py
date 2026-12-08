from typing import Any, Dict, List

from app.services.providers.exceptions import (
    ProviderAuthenticationError,
    ProviderConfigurationError,
    ProviderError,
    ProviderErrorCategory,
    ProviderRateLimitError,
)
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


class RailRadarTrainAdapter(BaseTrainAdapter):
    """RailRadar Indian Railways API v1 adapter."""

    provider_id = "railradar"
    base_url = "https://api.railradar.in/v1"
    documentation_url = "https://railradar.in"
    supported_capabilities = (
        TrainCapability.TRAIN_SEARCH,
        TrainCapability.TRAIN_SCHEDULES,
        TrainCapability.SEAT_AVAILABILITY,
        TrainCapability.FARES,
        TrainCapability.LIVE_STATUS,
        TrainCapability.STATION_INFO,
    )

    def _build_headers(self) -> Dict[str, str]:
        api_key = self._get_required_secret("RAILRADAR_API_KEY")
        return {
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
        }

    def _unwrap_envelope(self, payload: Any) -> Any:
        if not isinstance(payload, dict):
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected RailRadar non-object response.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        if payload.get("success") is False or payload.get("error"):
            err_raw = payload.get("error")
            message = (
                err_raw.get("message")
                if isinstance(err_raw, dict)
                else str(err_raw or payload.get("message") or "RailRadar error.")
            )
            code = str(err_raw.get("code", "")).lower() if isinstance(err_raw, dict) else ""
            if any(tok in code for tok in ("auth", "key", "unauthorized")):
                err: ProviderError = ProviderAuthenticationError(self.provider.provider_id, message)
            elif any(tok in code for tok in ("rate", "limit", "quota")):
                err = ProviderRateLimitError(self.provider.provider_id)
            else:
                err = ProviderError(
                    provider_id=self.provider.provider_id,
                    message=message,
                    category=ProviderErrorCategory.INVALID_RESPONSE,
                )
            self.provider.record_failure(err)
            raise err

        if "data" not in payload:
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="RailRadar response missing 'data' envelope.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        return payload["data"]

    async def verify_connectivity(self) -> TrainConnectivityResult:
        """Verify RailRadar Bearer auth via minimal /v1/lookup/search/trains probe."""
        headers = self._build_headers()
        payload, resp_headers, latency_ms = await self._request_json(
            "GET",
            f"{self.base_url}/lookup/search/trains",
            params={"q": "12951"},
            headers=headers,
        )
        self._unwrap_envelope(payload)
        health = self.provider.record_verified_success()

        return TrainConnectivityResult(
            provider_id=self.provider.provider_id,
            verified_live=True,
            status=health.status,
            endpoint_checked="/v1/lookup/search/trains?q=12951",
            latency_ms=latency_ms,
            message="RailRadar API v1 connectivity verified.",
            rate_limit_info=self._extract_rate_limit_headers(resp_headers),
            checked_at=self._now_utc(),
        )

    async def search_trains_between_stations(
        self, query: TrainRouteQuery
    ) -> List[TrainScheduleRecord]:
        """Search direct trains via /v1/trains/between/{from}/{to}."""
        self._require_capability(TrainCapability.TRAIN_SEARCH)
        headers = self._build_headers()
        params: Dict[str, Any] = {}
        if query.journey_date:
            params["date"] = query.journey_date.isoformat()

        payload, _, _ = await self._request_json(
            "GET",
            f"{self.base_url}/trains/between/{query.origin_station}/{query.destination_station}",
            params=params or None,
            headers=headers,
        )
        data = self._unwrap_envelope(payload)
        self.provider.record_verified_success()

        trains = data.get("trains", []) if isinstance(data, dict) else []
        records: List[TrainScheduleRecord] = []
        for item in trains[: query.limit]:
            raw_days = item.get("runningDays")
            running_days = (
                list(raw_days)
                if isinstance(raw_days, list)
                else (
                    [day for day, active in raw_days.items() if active]
                    if isinstance(raw_days, dict)
                    else []
                )
            )
            records.append(
                TrainScheduleRecord(
                    provider_id=self.provider.provider_id,
                    train_number=str(item.get("number") or item.get("trainNumber") or ""),
                    train_name=item.get("name") or item.get("trainName"),
                    train_type=item.get("type") or item.get("category"),
                    origin_station=data.get("fromStation") or query.origin_station,
                    destination_station=data.get("toStation") or query.destination_station,
                    departure_time=item.get("departureTime"),
                    arrival_time=item.get("arrivalTime"),
                    duration=str(item["duration"]) if item.get("duration") is not None else None,
                    running_days=running_days,
                )
            )
        return records

    async def get_train_schedule(self, query: TrainScheduleQuery) -> TrainScheduleRecord:
        """Fetch train timetable via /v1/trains/{number}."""
        self._require_capability(TrainCapability.TRAIN_SCHEDULES)
        headers = self._build_headers()
        payload, _, _ = await self._request_json(
            "GET",
            f"{self.base_url}/trains/{query.train_number}",
            headers=headers,
        )
        data = self._unwrap_envelope(payload)
        self.provider.record_verified_success()

        data_dict = data if isinstance(data, dict) else {}
        raw_stops = data_dict.get("stops") or data_dict.get("route") or []
        stops = [
            TrainStop(
                station_code=str(s.get("stationCode") or s.get("code") or ""),
                station_name=s.get("stationName") or s.get("name"),
                scheduled_arrival=s.get("arrivalTime") or s.get("scheduledArrival"),
                scheduled_departure=s.get("departureTime") or s.get("scheduledDeparture"),
                platform=str(s["platform"]) if s.get("platform") is not None else None,
            )
            for s in raw_stops
        ]
        return TrainScheduleRecord(
            provider_id=self.provider.provider_id,
            train_number=str(data_dict.get("number") or data_dict.get("trainNumber") or query.train_number),
            train_name=data_dict.get("name") or data_dict.get("trainName"),
            origin_station=stops[0].station_code if stops else None,
            destination_station=stops[-1].station_code if stops else None,
            stops=stops,
        )

    async def check_seat_availability(
        self, query: TrainAvailabilityQuery
    ) -> List[TrainAvailabilityRecord]:
        """Fetch seat availability via /v1/trains/{number}/seats."""
        self._require_capability(TrainCapability.SEAT_AVAILABILITY)
        headers = self._build_headers()
        payload, _, _ = await self._request_json(
            "GET",
            f"{self.base_url}/trains/{query.train_number}/seats",
            params={
                "from": query.origin_station,
                "to": query.destination_station,
                "date": query.journey_date.isoformat(),
                "class": query.travel_class,
                "quota": query.quota,
            },
            headers=headers,
        )
        data = self._unwrap_envelope(payload)
        self.provider.record_verified_success()

        if not isinstance(data, dict):
            return []

        entries = data.get("availability") or []
        records: List[TrainAvailabilityRecord] = []
        for entry in entries:
            status_text = str(entry.get("currentStatus") or entry.get("status") or "UNKNOWN")
            prob = entry.get("probability")
            records.append(
                TrainAvailabilityRecord(
                    provider_id=self.provider.provider_id,
                    train_number=str(data.get("trainNumber") or query.train_number),
                    origin_station=query.origin_station,
                    destination_station=query.destination_station,
                    journey_date=entry.get("date") or query.journey_date.isoformat(),
                    travel_class=data.get("class") or query.travel_class,
                    quota=data.get("quota") or query.quota,
                    status=status_text,
                    availability_text=entry.get("status"),
                    confirmation_probability_percent=float(prob) if isinstance(prob, (int, float)) else None,
                )
            )
        return records

    async def get_fare_estimate(self, query: TrainFareQuery) -> List[TrainFareRecord]:
        """Fetch ticket fare breakdown via /v1/trains/{number}/fare."""
        self._require_capability(TrainCapability.FARES)
        headers = self._build_headers()
        params: Dict[str, Any] = {
            "from": query.origin_station,
            "to": query.destination_station,
            "quota": query.quota,
        }
        if query.travel_class:
            params["class"] = query.travel_class

        payload, _, _ = await self._request_json(
            "GET",
            f"{self.base_url}/trains/{query.train_number}/fare",
            params=params,
            headers=headers,
        )
        data = self._unwrap_envelope(payload)
        self.provider.record_verified_success()

        if not isinstance(data, dict):
            return []

        records: List[TrainFareRecord] = []
        for item in data.get("fares") or []:
            if item.get("totalFare") is None:
                continue
            breakdown = item.get("fareBreakdown") or {}
            records.append(
                TrainFareRecord(
                    provider_id=self.provider.provider_id,
                    train_number=str(data.get("trainNumber") or query.train_number),
                    origin_station=data.get("from") or query.origin_station,
                    destination_station=data.get("to") or query.destination_station,
                    travel_class=item.get("classCode"),
                    class_name=item.get("className"),
                    quota=query.quota,
                    base_fare=breakdown.get("baseFare"),
                    reservation_charge=breakdown.get("reservationCharge"),
                    superfast_charge=breakdown.get("superfastCharge"),
                    gst=breakdown.get("gst"),
                    total_fare=float(item["totalFare"]),
                )
            )
        return records

    async def get_live_status(self, query: TrainLiveStatusQuery) -> TrainLiveStatusRecord:
        """Fetch real-time train status via /v1/trains/{number}/live."""
        self._require_capability(TrainCapability.LIVE_STATUS)
        headers = self._build_headers()
        params: Dict[str, Any] = {}
        if query.journey_date:
            params["date"] = query.journey_date.isoformat()

        payload, _, _ = await self._request_json(
            "GET",
            f"{self.base_url}/trains/{query.train_number}/live",
            params=params or None,
            headers=headers,
        )
        data = self._unwrap_envelope(payload)
        self.provider.record_verified_success()

        data_dict = data if isinstance(data, dict) else {}
        raw_timeline = data_dict.get("timeline") or []
        timeline = [
            TrainStop(
                station_code=str(s.get("stationCode") or ""),
                station_name=s.get("stationName"),
                scheduled_arrival=s.get("scheduledArrival"),
                actual_arrival=s.get("actualArrival"),
                scheduled_departure=s.get("scheduledDeparture"),
                actual_departure=s.get("actualDeparture"),
                platform=str(s["platform"]) if s.get("platform") is not None else None,
            )
            for s in raw_timeline
        ]
        progress = data_dict.get("progress")
        return TrainLiveStatusRecord(
            provider_id=self.provider.provider_id,
            train_number=str(data_dict.get("trainNo") or query.train_number),
            train_name=data_dict.get("trainName"),
            journey_date=data_dict.get("date"),
            current_station_code=data_dict.get("currentStationCode"),
            status_note=data_dict.get("statusNote"),
            delay_minutes=data_dict.get("delayMinutes"),
            progress_percent=float(progress) if isinstance(progress, (int, float)) else None,
            last_updated_at=data_dict.get("lastUpdate"),
            timeline=timeline,
        )

    async def get_station_info(self, query: StationInfoQuery) -> List[StationInfoRecord]:
        """Lookup station metadata or live station board via RailRadar."""
        self._require_capability(TrainCapability.STATION_INFO)
        headers = self._build_headers()

        if query.station_code:
            payload, _, _ = await self._request_json(
                "GET",
                f"{self.base_url}/stations/{query.station_code}/live",
                headers=headers,
            )
            data = self._unwrap_envelope(payload)
            self.provider.record_verified_success()
            data_dict = data if isinstance(data, dict) else {}
            raw_trains = data_dict.get("trains") or data_dict.get("departures") or []
            board = [
                StationBoardTrain(
                    train_number=str(t.get("trainNumber") or t.get("number") or ""),
                    train_name=t.get("trainName") or t.get("name"),
                    scheduled_time=t.get("scheduledTime"),
                    expected_time=t.get("expectedTime"),
                    platform=str(t["platform"]) if t.get("platform") is not None else None,
                    delay_minutes=t.get("delayMinutes"),
                )
                for t in raw_trains
            ]
            return [
                StationInfoRecord(
                    provider_id=self.provider.provider_id,
                    station_code=str(data_dict.get("stationCode") or query.station_code),
                    station_name=data_dict.get("stationName"),
                    upcoming_trains=board,
                )
            ]

        if query.search_query:
            payload, _, _ = await self._request_json(
                "GET",
                f"{self.base_url}/lookup/search/stations",
                params={"q": query.search_query},
                headers=headers,
            )
            data = self._unwrap_envelope(payload)
            self.provider.record_verified_success()
            items = data if isinstance(data, list) else (data.get("stations", []) if isinstance(data, dict) else [])
            return [
                StationInfoRecord(
                    provider_id=self.provider.provider_id,
                    station_code=str(item.get("code") or item.get("stationCode") or ""),
                    station_name=item.get("name") or item.get("stationName"),
                    city=item.get("city"),
                    state=item.get("state"),
                )
                for item in items
            ]

        raise ProviderConfigurationError(
            self.provider.provider_id,
            "Provide either station_code or search_query for station lookup.",
        )

