from datetime import date, datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator

from app.services.providers.health import ProviderStatus


class TrainCapability(str, Enum):
    """Explicit separation of rail-data capabilities across train providers."""

    TRAIN_SEARCH = "train_search"
    TRAIN_SCHEDULES = "train_schedules"
    SEAT_AVAILABILITY = "seat_availability"
    FARES = "fares"
    LIVE_STATUS = "live_status"
    STATION_INFO = "station_info"


class TrainRouteQuery(BaseModel):
    """Query for trains running between two station codes."""

    origin_station: str = Field(..., min_length=2, max_length=10)
    destination_station: str = Field(..., min_length=2, max_length=10)
    journey_date: Optional[date] = None
    quota: str = Field(default="GN", min_length=2, max_length=4)
    limit: int = Field(default=20, ge=1, le=100)

    @field_validator("origin_station", "destination_station", "quota", mode="before")
    @classmethod
    def uppercase_station(cls, value: str) -> str:
        return value.strip().upper()


class TrainScheduleQuery(BaseModel):
    """Query for a specific train's schedule and intermediate stops."""

    train_number: str = Field(..., min_length=4, max_length=6)
    journey_date: Optional[date] = None

    @field_validator("train_number", mode="before")
    @classmethod
    def strip_train_number(cls, value: str) -> str:
        return value.strip()


class TrainAvailabilityQuery(BaseModel):
    """Query for class-wise seat availability on a train segment."""

    train_number: str = Field(..., min_length=4, max_length=6)
    origin_station: str = Field(..., min_length=2, max_length=10)
    destination_station: str = Field(..., min_length=2, max_length=10)
    journey_date: date
    travel_class: str = Field(default="3A", min_length=1, max_length=4)
    quota: str = Field(default="GN", min_length=2, max_length=4)

    @field_validator("origin_station", "destination_station", "travel_class", "quota", mode="before")
    @classmethod
    def uppercase_fields(cls, value: str) -> str:
        return value.strip().upper()


class TrainFareQuery(BaseModel):
    """Query for class-wise rail fare breakdown on a segment."""

    train_number: str = Field(..., min_length=4, max_length=6)
    origin_station: str = Field(..., min_length=2, max_length=10)
    destination_station: str = Field(..., min_length=2, max_length=10)
    travel_class: Optional[str] = Field(default=None, min_length=1, max_length=4)
    quota: str = Field(default="GN", min_length=2, max_length=4)

    @field_validator("origin_station", "destination_station", "quota", mode="before")
    @classmethod
    def uppercase_required(cls, value: str) -> str:
        return value.strip().upper()

    @field_validator("travel_class", mode="before")
    @classmethod
    def uppercase_optional(cls, value: Optional[str]) -> Optional[str]:
        return value.strip().upper() if isinstance(value, str) else value


class TrainLiveStatusQuery(BaseModel):
    """Query for real-time running status of a train."""

    train_number: str = Field(..., min_length=4, max_length=6)
    journey_date: Optional[date] = None

    @field_validator("train_number", mode="before")
    @classmethod
    def strip_train_number(cls, value: str) -> str:
        return value.strip()


class StationInfoQuery(BaseModel):
    """Query for station metadata or live station arrival/departure board."""

    station_code: Optional[str] = Field(default=None, min_length=2, max_length=10)
    search_query: Optional[str] = Field(default=None, min_length=2, max_length=60)

    @field_validator("station_code", mode="before")
    @classmethod
    def uppercase_station_code(cls, value: Optional[str]) -> Optional[str]:
        return value.strip().upper() if isinstance(value, str) else value


class TrainStop(BaseModel):
    """Single station halt within a train schedule or live timeline."""

    station_code: str
    station_name: Optional[str] = None
    scheduled_arrival: Optional[str] = None
    scheduled_departure: Optional[str] = None
    actual_arrival: Optional[str] = None
    actual_departure: Optional[str] = None
    platform: Optional[str] = None


class TrainScheduleRecord(BaseModel):
    """Normalized train timetable / route record (distinct from fares & availability)."""

    provider_id: str
    train_number: str
    train_name: Optional[str] = None
    train_type: Optional[str] = None
    origin_station: Optional[str] = None
    destination_station: Optional[str] = None
    departure_time: Optional[str] = None
    arrival_time: Optional[str] = None
    duration: Optional[str] = None
    running_days: List[str] = Field(default_factory=list)
    available_classes: List[str] = Field(default_factory=list)
    stops: List[TrainStop] = Field(default_factory=list)
    retrieved_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class TrainAvailabilityRecord(BaseModel):
    """Normalized seat availability record (distinct from fares & schedules)."""

    provider_id: str
    train_number: str
    origin_station: Optional[str] = None
    destination_station: Optional[str] = None
    journey_date: Optional[str] = None
    travel_class: Optional[str] = None
    quota: Optional[str] = None
    status: str
    availability_text: Optional[str] = None
    available_count: Optional[int] = None
    waitlist_count: Optional[int] = None
    rac_count: Optional[int] = None
    confirmation_probability_percent: Optional[float] = None
    confirmation_probability_label: Optional[str] = None
    last_updated_at: Optional[str] = None
    retrieved_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class TrainFareRecord(BaseModel):
    """Normalized rail fare breakdown record (distinct from availability & schedules)."""

    provider_id: str
    train_number: str
    origin_station: Optional[str] = None
    destination_station: Optional[str] = None
    travel_class: Optional[str] = None
    class_name: Optional[str] = None
    quota: Optional[str] = None
    currency: str = "INR"
    base_fare: Optional[float] = None
    reservation_charge: Optional[float] = None
    superfast_charge: Optional[float] = None
    gst: Optional[float] = None
    catering_charge: Optional[float] = None
    total_fare: float
    retrieved_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class TrainLiveStatusRecord(BaseModel):
    """Normalized live train running status and stop timeline."""

    provider_id: str
    train_number: str
    train_name: Optional[str] = None
    journey_date: Optional[str] = None
    current_station_code: Optional[str] = None
    status_note: Optional[str] = None
    delay_minutes: Optional[int] = None
    progress_percent: Optional[float] = None
    last_updated_at: Optional[str] = None
    timeline: List[TrainStop] = Field(default_factory=list)
    retrieved_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class StationBoardTrain(BaseModel):
    """Scheduled or live train entry on a station board."""

    train_number: str
    train_name: Optional[str] = None
    scheduled_time: Optional[str] = None
    expected_time: Optional[str] = None
    platform: Optional[str] = None
    delay_minutes: Optional[int] = None


class StationInfoRecord(BaseModel):
    """Normalized railway station information and optional live board."""

    provider_id: str
    station_code: str
    station_name: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    upcoming_trains: List[StationBoardTrain] = Field(default_factory=list)
    retrieved_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class TrainConnectivityResult(BaseModel):
    """Result of an explicit train provider API configuration & connectivity probe."""

    provider_id: str
    verified_live: bool
    status: ProviderStatus
    endpoint_checked: str
    latency_ms: Optional[float] = None
    message: str
    rate_limit_info: Dict[str, Any] = Field(default_factory=dict)
    checked_at: datetime

