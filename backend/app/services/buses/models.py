from datetime import date, datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from app.services.providers.health import ProviderStatus


class BusCapability(str, Enum):
    """Distinct capabilities across intercity bus, actor, and GTFS transit providers."""

    INTERCITY_BUS_SEARCH = "intercity_bus_search"
    ROUTES_AND_SCHEDULES = "routes_and_schedules"
    SEAT_AVAILABILITY = "seat_availability"
    FARES_AND_PRICING = "fares_and_pricing"
    BUS_OPERATORS = "bus_operators"
    PUBLIC_TRANSIT_GTFS = "public_transit_gtfs"


class IntercityBusSearchQuery(BaseModel):
    """Query for commercial intercity bus services between two cities."""

    origin: str = Field(..., min_length=2, max_length=120)
    destination: str = Field(..., min_length=2, max_length=120)
    travel_date: date
    market: str = Field(default="in", min_length=2, max_length=5)
    max_items: int = Field(default=30, ge=1, le=200)
    actor_id: Optional[str] = None


class PublicTransitQuery(BaseModel):
    """Query for GTFS/GTFS-RT public transit routes, stops, departures, or feeds."""

    latitude: Optional[float] = Field(default=None, ge=-90.0, le=90.0)
    longitude: Optional[float] = Field(default=None, ge=-180.0, le=180.0)
    radius_meters: int = Field(default=2000, ge=100, le=10000)
    route_type: Optional[int] = Field(default=3)  # GTFS 3 = Bus
    agency_name: Optional[str] = None
    stop_key: Optional[str] = None
    next_seconds: int = Field(default=3600, ge=60, le=86400)
    limit: int = Field(default=20, ge=1, le=100)


class BusOperatorInfo(BaseModel):
    """Normalized bus or transit operator metadata."""

    provider_id: str
    operator_id: Optional[str] = None
    operator_name: str
    rating: Optional[float] = None
    review_count: Optional[int] = None


class BoardingPoint(BaseModel):
    """Boarding or dropping point timing."""

    location: str
    time: Optional[str] = None


class BusScheduleRecord(BaseModel):
    """Normalized bus route and schedule details (distinct from fares & seats)."""

    provider_id: str
    trip_id: Optional[str] = None
    bus_type: Optional[str] = None
    origin: str
    destination: str
    departure_time: Optional[str] = None
    arrival_time: Optional[str] = None
    duration: Optional[str] = None
    boarding_points: List[BoardingPoint] = Field(default_factory=list)
    dropping_points: List[BoardingPoint] = Field(default_factory=list)
    amenities: List[str] = Field(default_factory=list)


class BusSeatAvailability(BaseModel):
    """Normalized bus seat availability (distinct from schedule & fare)."""

    provider_id: str
    trip_id: Optional[str] = None
    seats_available: Optional[int] = None
    availability_status: str = "UNKNOWN"
    is_live_confirmed: bool = False
    checked_at: Optional[datetime] = None


class BusFareRecord(BaseModel):
    """Normalized bus fare and pricing record (distinct from schedule & seats)."""

    provider_id: str
    trip_id: Optional[str] = None
    fare_amount: float
    currency: str = "INR"
    cancellation_policy: Optional[str] = None


class IntercityBusTrip(BaseModel):
    """Composite intercity bus search item keeping operator, schedule, seats, and fare separate."""

    provider_id: str
    operator: BusOperatorInfo
    schedule: BusScheduleRecord
    availability: Optional[BusSeatAvailability] = None
    fare: Optional[BusFareRecord] = None
    retrieved_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class PublicTransitRouteRecord(BaseModel):
    """Normalized GTFS public transit route."""

    provider_id: str
    onestop_id: str
    route_short_name: Optional[str] = None
    route_long_name: Optional[str] = None
    route_type: Optional[int] = None
    operator_onestop_id: Optional[str] = None
    operator_name: Optional[str] = None
    retrieved_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class PublicTransitStopRecord(BaseModel):
    """Normalized GTFS stop/station record."""

    provider_id: str
    onestop_id: str
    stop_name: str
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    serving_route_ids: List[str] = Field(default_factory=list)
    retrieved_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class PublicTransitDepartureRecord(BaseModel):
    """Normalized GTFS/GTFS-RT departure event at a transit stop."""

    provider_id: str
    stop_onestop_id: str
    route_onestop_id: Optional[str] = None
    route_short_name: Optional[str] = None
    agency_name: Optional[str] = None
    scheduled_departure: Optional[str] = None
    estimated_departure: Optional[str] = None
    delay_seconds: Optional[int] = None
    retrieved_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class GtfsRealtimeFeedRecord(BaseModel):
    """GTFS-Realtime feed metadata (e.g., vehicle positions & trip updates)."""

    provider_id: str
    onestop_id: str
    spec: str
    feed_url: Optional[str] = None
    authorization_type: Optional[str] = None


class BusConnectivityResult(BaseModel):
    """Result of an explicit bus/transit API connectivity check."""

    provider_id: str
    verified_live: bool
    status: ProviderStatus
    endpoint_checked: str
    latency_ms: Optional[float] = None
    message: str
    rate_limit_info: Dict[str, Any] = Field(default_factory=dict)
    checked_at: datetime

