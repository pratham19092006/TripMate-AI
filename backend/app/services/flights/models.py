from datetime import date, datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator

from app.services.providers.health import ProviderStatus


class FlightCapability(str, Enum):
    """Explicit separation of flight-data domains across providers."""

    COMMERCIAL_OFFERS = "commercial_offers"
    FLIGHT_SCHEDULES = "flight_schedules"
    FLIGHT_STATUS = "flight_status"
    AIRCRAFT_TRACKING = "aircraft_tracking"


class FlightOfferQuery(BaseModel):
    """Query for commercial flight offers and ticket prices."""

    origin_iata: str = Field(..., min_length=3, max_length=3)
    destination_iata: str = Field(..., min_length=3, max_length=3)
    departure_date: date
    return_date: Optional[date] = None
    adults: int = Field(default=1, ge=1, le=9)
    currency: str = Field(default="INR", min_length=3, max_length=3)
    cabin_class: str = Field(default="economy")
    max_stops: Optional[int] = Field(default=None, ge=0, le=3)

    @field_validator("origin_iata", "destination_iata", "currency", mode="before")
    @classmethod
    def uppercase_code(cls, value: str) -> str:
        return value.strip().upper()


class FlightScheduleQuery(BaseModel):
    """Query for published airline schedules or connections (no pricing)."""

    origin_iata: Optional[str] = Field(default=None, min_length=3, max_length=3)
    destination_iata: Optional[str] = Field(default=None, min_length=3, max_length=3)
    departure_date: Optional[date] = None
    carrier_code: Optional[str] = Field(default=None, min_length=2, max_length=3)
    flight_number: Optional[str] = None
    limit: int = Field(default=20, ge=1, le=100)

    @field_validator("origin_iata", "destination_iata", "carrier_code", mode="before")
    @classmethod
    def normalize_optional_code(cls, value: Optional[str]) -> Optional[str]:
        return value.strip().upper() if isinstance(value, str) else value


class FlightStatusQuery(BaseModel):
    """Query for operational flight status, gates, and delays (no pricing)."""

    origin_iata: Optional[str] = Field(default=None, min_length=3, max_length=3)
    destination_iata: Optional[str] = Field(default=None, min_length=3, max_length=3)
    carrier_iata: Optional[str] = Field(default=None, min_length=2, max_length=3)
    flight_number: Optional[str] = None
    flight_date: Optional[date] = None
    limit: int = Field(default=20, ge=1, le=100)

    @field_validator("origin_iata", "destination_iata", "carrier_iata", mode="before")
    @classmethod
    def normalize_optional_code(cls, value: Optional[str]) -> Optional[str]:
        return value.strip().upper() if isinstance(value, str) else value


class AircraftTrackingQuery(BaseModel):
    """Query for ADS-B aircraft state vectors or historical ICAO airport movements."""

    airport_icao: Optional[str] = Field(default=None, min_length=4, max_length=4)
    direction: str = Field(default="departure", pattern="^(departure|arrival)$")
    begin_epoch: Optional[int] = None
    end_epoch: Optional[int] = None
    icao24: Optional[str] = None
    bbox: Optional[tuple[float, float, float, float]] = None

    @field_validator("airport_icao", mode="before")
    @classmethod
    def uppercase_icao(cls, value: Optional[str]) -> Optional[str]:
        return value.strip().upper() if isinstance(value, str) else value


class FlightSegment(BaseModel):
    """Single flight leg within an itinerary offer."""

    carrier_code: Optional[str] = None
    carrier_name: Optional[str] = None
    flight_number: Optional[str] = None
    origin_iata: str
    origin_name: Optional[str] = None
    destination_iata: str
    destination_name: Optional[str] = None
    departure_time: Optional[str] = None
    arrival_time: Optional[str] = None
    duration_minutes: Optional[int] = None
    aircraft: Optional[str] = None


class FlightOffer(BaseModel):
    """Normalized commercial flight offer with price and itinerary legs."""

    provider_id: str
    capability: FlightCapability = FlightCapability.COMMERCIAL_OFFERS
    offer_id: Optional[str] = None
    total_price: float
    currency: str
    total_duration_minutes: Optional[int] = None
    stops: int = 0
    is_live_mode: Optional[bool] = None
    expires_at: Optional[str] = None
    segments: List[FlightSegment] = Field(default_factory=list)
    retrieved_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class FlightScheduleRecord(BaseModel):
    """Normalized airline schedule or operational flight-status record (non-priced)."""

    provider_id: str
    capability: FlightCapability
    schedule_key: Optional[str] = None
    carrier_code: Optional[str] = None
    carrier_name: Optional[str] = None
    flight_number: Optional[str] = None
    origin_iata: Optional[str] = None
    destination_iata: Optional[str] = None
    scheduled_departure: Optional[str] = None
    scheduled_arrival: Optional[str] = None
    estimated_departure: Optional[str] = None
    estimated_arrival: Optional[str] = None
    departure_terminal: Optional[str] = None
    departure_gate: Optional[str] = None
    arrival_terminal: Optional[str] = None
    arrival_gate: Optional[str] = None
    delay_minutes: Optional[int] = None
    flight_status: Optional[str] = None
    aircraft_code: Optional[str] = None
    retrieved_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class AircraftStateRecord(BaseModel):
    """Normalized ADS-B aircraft tracking or historical movement record."""

    provider_id: str
    capability: FlightCapability = FlightCapability.AIRCRAFT_TRACKING
    icao24: str
    callsign: Optional[str] = None
    origin_country: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    baro_altitude_m: Optional[float] = None
    velocity_mps: Optional[float] = None
    on_ground: Optional[bool] = None
    last_contact_epoch: Optional[int] = None
    est_departure_airport_icao: Optional[str] = None
    est_arrival_airport_icao: Optional[str] = None
    retrieved_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ProviderConnectivityResult(BaseModel):
    """Result of an explicit live API configuration and connectivity check."""

    provider_id: str
    verified_live: bool
    status: ProviderStatus
    endpoint_checked: str
    latency_ms: Optional[float] = None
    message: str
    rate_limit_info: Dict[str, Any] = Field(default_factory=dict)
    checked_at: datetime

