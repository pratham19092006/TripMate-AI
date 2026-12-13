from typing import Any, Dict, List, Optional

from app.services.providers.exceptions import (
    ProviderAuthenticationError,
    ProviderError,
    ProviderErrorCategory,
    ProviderRateLimitError,
)
from app.services.trains.base import BaseTrainAdapter
from app.services.trains.models import (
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


def _normalize_railcore_status(raw_status: Optional[str], avail_text: Optional[str]) -> str:
    combined = f"{raw_status or ''} {avail_text or ''}".strip().upper()
    if not combined:
        return "UNKNOWN"
    if any(tok in combined for tok in ("NOT_AVAILABLE", "NOT AVAILABLE", "UNAVAILABLE", "REGRET", "SOLD_OUT", "CANCEL")):
        return "UNAVAILABLE"
    if "RAC" in combined:
        return "RAC"
    if any(tok in combined for tok in ("WAITLIST", "GNWL", "RLWL", "PQWL", "TQWL", "CKWL", "WL")):
        return "WAITLIST"
    if any(tok in combined for tok in ("AVAILABLE", "CURR_AVBL", "CNF", "AVL")):
        return "AVAILABLE"
    return "UNKNOWN"


class RailCoreTrainAdapter(BaseTrainAdapter):
    """RailCore Indian Railways API v1 adapter."""

    provider_id = "railcore"
    base_url = "https://ir.railcore.tech/v1"
    documentation_url = "https://railcore.tech"
    supported_capabilities = (
        TrainCapability.TRAIN_SEARCH,
        TrainCapability.TRAIN_SCHEDULES,
        TrainCapability.SEAT_AVAILABILITY,
        TrainCapability.FARES,
        TrainCapability.LIVE_STATUS,
    )

    def _build_headers(self) -> Dict[str, str]:
        # Send strictly one auth header; multiple auth headers trigger 401 AMBIGUOUS_API_KEY.
        api_key = self._get_required_secret("RAILCORE_API_KEY")
        return {
            "X-RailCore-Key": api_key,
            "Accept": "application/json",
        }

    def _unwrap_envelope(self, payload: Any) -> Any:
        if not isinstance(payload, dict):
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected RailCore non-object response.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        if payload.get("success") is False or payload.get("error"):
            err_obj = payload.get("error") if isinstance(payload.get("error"), dict) else {}
            code = str(err_obj.get("code", "")).upper()
            message = str(err_obj.get("message") or "RailCore API returned an error.")
            if any(tok in code for tok in ("AUTH", "KEY", "UNAUTHORIZED")):
                err: ProviderError = ProviderAuthenticationError(self.provider.provider_id, message)
            elif any(tok in code for tok in ("RATE", "QUOTA", "LIMIT")):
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
                message="RailCore response missing 'data' envelope.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        return payload["data"]

    async def verify_connectivity(self) -> TrainConnectivityResult:
        """Verify RailCore X-RailCore-Key auth via minimal /trains/search probe."""
        headers = self._build_headers()
        payload, resp_headers, latency_ms = await self._request_json(
            "GET",
            f"{self.base_url}/trains/search",
            params={"q": "12951", "limit": 1},
            headers=headers,
        )
        self._unwrap_envelope(payload)
        health = self.provider.record_verified_success()

        return TrainConnectivityResult(
            provider_id=self.provider.provider_id,
            verified_live=True,
            status=health.status,
            endpoint_checked="/v1/trains/search?q=12951&limit=1",
            latency_ms=latency_ms,
            message="RailCore API v1 connectivity verified.",
            rate_limit_info=self._extract_rate_limit_headers(resp_headers),
            checked_at=self._now_utc(),
        )

    async def search_trains_between_stations(
        self, query: TrainRouteQuery
    ) -> List[TrainScheduleRecord]:
        """Search trains running between two station codes via /v1/routes/trains."""
        self._require_capability(TrainCapability.TRAIN_SEARCH)
        headers = self._build_headers()
        params: Dict[str, Any] = {
            "from": query.origin_station,
            "to": query.destination_station,
            "quota": query.quota,
        }
        if query.journey_date:
            params["date"] = query.journey_date.isoformat()

        payload, _, _ = await self._request_json(
            "GET",
            f"{self.base_url}/routes/trains",
            params=params,
            headers=headers,
        )
        data = self._unwrap_envelope(payload)
        self.provider.record_verified_success()

        trains = data.get("trains", []) if isinstance(data, dict) else []
        records: List[TrainScheduleRecord] = []
        for item in trains[: query.limit]:
            records.append(
                TrainScheduleRecord(
                    provider_id=self.provider.provider_id,
                    train_number=str(item.get("train_number", "")),
                    train_name=item.get("train_name") or item.get("display_name"),
                    origin_station=data.get("from_station_code") or query.origin_station,
                    destination_station=data.get("to_station_code") or query.destination_station,
                    departure_time=item.get("departure_time"),
                    arrival_time=item.get("arrival_time"),
                    duration=str(item["duration"]) if item.get("duration") is not None else None,
                    running_days=list(item.get("running_days") or []),
                    available_classes=list(item.get("classes") or []),
                )
            )
        return records

    async def get_train_schedule(self, query: TrainScheduleQuery) -> TrainScheduleRecord:
        """Fetch full train timetable via /v1/trains/{train_number}/schedule."""
        self._require_capability(TrainCapability.TRAIN_SCHEDULES)
        headers = self._build_headers()
        payload, _, _ = await self._request_json(
            "GET",
            f"{self.base_url}/trains/{query.train_number}/schedule",
            headers=headers,
        )
        data = self._unwrap_envelope(payload)
        self.provider.record_verified_success()

        raw_stops = data.get("stops") or data.get("route") or [] if isinstance(data, dict) else []
        stops = [
            TrainStop(
                station_code=str(s.get("station_code") or s.get("code") or ""),
                station_name=s.get("station_name") or s.get("name"),
                scheduled_arrival=s.get("arrival_time") or s.get("scheduled_arrival"),
                scheduled_departure=s.get("departure_time") or s.get("scheduled_departure"),
                platform=str(s["platform"]) if s.get("platform") is not None else None,
            )
            for s in raw_stops
        ]
        return TrainScheduleRecord(
            provider_id=self.provider.provider_id,
            train_number=str(data.get("train_number") or query.train_number) if isinstance(data, dict) else query.train_number,
            train_name=data.get("train_name") if isinstance(data, dict) else None,
            origin_station=stops[0].station_code if stops else None,
            destination_station=stops[-1].station_code if stops else None,
            running_days=list(data.get("running_days") or []) if isinstance(data, dict) else [],
            available_classes=list(data.get("classes") or []) if isinstance(data, dict) else [],
            stops=stops,
        )

    async def check_seat_availability(
        self, query: TrainAvailabilityQuery
    ) -> List[TrainAvailabilityRecord]:
        """Check seat availability, RAC, and waitlist via /v1/availability/seats."""
        self._require_capability(TrainCapability.SEAT_AVAILABILITY)
        headers = self._build_headers()
        payload, _, _ = await self._request_json(
            "GET",
            f"{self.base_url}/availability/seats",
            params={
                "train_number": query.train_number,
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

        raw_entries = data.get("classes") or [data]
        records: List[TrainAvailabilityRecord] = []
        for entry in raw_entries:
            prob = entry.get("confirmation_probability") or {}
            records.append(
                TrainAvailabilityRecord(
                    provider_id=self.provider.provider_id,
                    train_number=str(data.get("train_number") or query.train_number),
                    origin_station=data.get("from_station_code") or data.get("from") or query.origin_station,
                    destination_station=data.get("to_station_code") or data.get("to") or query.destination_station,
                    journey_date=data.get("journey_date") or data.get("date") or query.journey_date.isoformat(),
                    travel_class=entry.get("class_code") or entry.get("class") or data.get("class_code") or data.get("class") or query.travel_class,
                    quota=data.get("quota") or query.quota,
                    status=_normalize_railcore_status(entry.get("status"), entry.get("availability_text")),
                    availability_text=entry.get("availability_text"),
                    available_count=entry.get("available_count"),
                    waitlist_count=entry.get("waitlist_count"),
                    rac_count=entry.get("rac_count"),
                    confirmation_probability_percent=prob.get("percentage"),
                    confirmation_probability_label=prob.get("label"),
                    last_updated_at=entry.get("last_updated_at"),
                )
            )
        return records

    async def get_fare_estimate(self, query: TrainFareQuery) -> List[TrainFareRecord]:
        """Fetch class-wise fare breakdown via /v1/fares/estimate."""
        self._require_capability(TrainCapability.FARES)
        headers = self._build_headers()
        params: Dict[str, Any] = {
            "train_number": query.train_number,
            "from": query.origin_station,
            "to": query.destination_station,
            "quota": query.quota,
        }
        if query.travel_class:
            params["class"] = query.travel_class

        payload, _, _ = await self._request_json(
            "GET",
            f"{self.base_url}/fares/estimate",
            params=params,
            headers=headers,
        )
        data = self._unwrap_envelope(payload)
        self.provider.record_verified_success()

        if not isinstance(data, dict):
            return []

        breakdown_raw = data.get("fares") if data.get("fares") is not None else data.get("fare_breakdown")
        items = (
            breakdown_raw
            if isinstance(breakdown_raw, list)
            else ([breakdown_raw] if isinstance(breakdown_raw, dict) else [])
        )
        records: List[TrainFareRecord] = []
        for item in items:
            raw_fare = item.get("total_fare") if item.get("total_fare") is not None else item.get("fare")
            if raw_fare is None:
                continue
            records.append(
                TrainFareRecord(
                    provider_id=self.provider.provider_id,
                    train_number=str(data.get("train_number") or query.train_number),
                    origin_station=data.get("from_station_code") or data.get("from") or query.origin_station,
                    destination_station=data.get("to_station_code") or data.get("to") or query.destination_station,
                    travel_class=item.get("class_code") or item.get("class") or query.travel_class,
                    quota=data.get("quota") or query.quota,
                    base_fare=item.get("base_fare"),
                    reservation_charge=item.get("reservation_charge"),
                    superfast_charge=item.get("superfast_charge"),
                    gst=item.get("gst"),
                    catering_charge=item.get("catering_charge"),
                    total_fare=float(raw_fare),
                )
            )
        return records

    async def get_live_status(self, query: TrainLiveStatusQuery) -> TrainLiveStatusRecord:
        """Fetch live running status via /v1/trains/{train_number}/live."""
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
        return TrainLiveStatusRecord(
            provider_id=self.provider.provider_id,
            train_number=str(data_dict.get("train_number") or query.train_number),
            train_name=data_dict.get("train_name"),
            journey_date=data_dict.get("date")
            or (query.journey_date.isoformat() if query.journey_date else None),
            current_station_code=data_dict.get("current_station_code"),
            status_note=data_dict.get("status_note") or data_dict.get("status"),
            delay_minutes=data_dict.get("delay_minutes"),
            last_updated_at=data_dict.get("last_updated_at"),
        )

