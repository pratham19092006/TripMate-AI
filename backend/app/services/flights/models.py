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
    departure_timezone: Optional[str] = None
    arrival_timezone: Optional[str] = None
    duration_minutes: Optional[int] = None
    aircraft: Optional[str] = None


class FlightOfferAvailability(BaseModel):
    """Live offer refresh/verification result from a commercial flight provider (e.g. Duffel)."""

    provider_id: str = "duffel"
    offer_id: Optional[str] = None
    availability_status: str = "UNKNOWN"
    is_bookable: Optional[bool] = None
    available_seats: Optional[int] = None
    total_seats: Optional[int] = None
    total_price: Optional[float] = None
    currency: Optional[str] = None
    expires_at: Optional[str] = None
    is_live_mode: Optional[bool] = None
    checked_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class FlightOffer(BaseModel):
    """Normalized commercial flight offer with price and itinerary legs."""

    provider_id: str
    capability: FlightCapability = FlightCapability.COMMERCIAL_OFFERS
    offer_id: Optional[str] = None
    total_price: float
    currency: str
    cabin_class: Optional[str] = None
    total_duration_minutes: Optional[int] = None
    stops: int = 0
    is_live_mode: Optional[bool] = None
    expires_at: Optional[str] = None
    availability_status: str = "UNKNOWN"
    availability_provider: Optional[str] = None
    available_seats: Optional[int] = None
    total_seats: Optional[int] = None
    availability_checked_at: Optional[datetime] = None
    segments: List[FlightSegment] = Field(default_factory=list)
    retrieved_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


_IATA_TIMEZONES: Dict[str, str] = {
    # Indian domestic & international hubs
    "DEL": "Asia/Kolkata", "BOM": "Asia/Kolkata", "BLR": "Asia/Kolkata",
    "MAA": "Asia/Kolkata", "CCU": "Asia/Kolkata", "HYD": "Asia/Kolkata",
    "GOI": "Asia/Kolkata", "GOX": "Asia/Kolkata", "AMD": "Asia/Kolkata",
    "PNQ": "Asia/Kolkata", "COK": "Asia/Kolkata", "JAI": "Asia/Kolkata",
    "LKO": "Asia/Kolkata", "PAT": "Asia/Kolkata", "IXC": "Asia/Kolkata",
    "ATQ": "Asia/Kolkata", "VNS": "Asia/Kolkata", "SXR": "Asia/Kolkata",
    "GAU": "Asia/Kolkata", "BBI": "Asia/Kolkata", "TRV": "Asia/Kolkata",
    "CCJ": "Asia/Kolkata", "IDR": "Asia/Kolkata", "NAG": "Asia/Kolkata",
    "VTZ": "Asia/Kolkata", "IXB": "Asia/Kolkata", "RPR": "Asia/Kolkata",
    "UDR": "Asia/Kolkata", "JDH": "Asia/Kolkata", "IXE": "Asia/Kolkata",
    "STV": "Asia/Kolkata", "BDQ": "Asia/Kolkata", "DED": "Asia/Kolkata",
    # Major international hubs
    "DXB": "Asia/Dubai", "AUH": "Asia/Dubai", "SHJ": "Asia/Dubai",
    "DOH": "Asia/Qatar", "SIN": "Asia/Singapore", "BKK": "Asia/Bangkok",
    "KUL": "Asia/Kuala_Lumpur", "HKG": "Asia/Hong_Kong", "NRT": "Asia/Tokyo",
    "HND": "Asia/Tokyo", "ICN": "Asia/Seoul", "DPS": "Asia/Makassar",
    "CMB": "Asia/Colombo", "KTM": "Asia/Kathmandu", "DAC": "Asia/Dhaka",
    "LHR": "Europe/London", "LGW": "Europe/London", "CDG": "Europe/Paris",
    "FRA": "Europe/Berlin", "AMS": "Europe/Amsterdam", "ZRH": "Europe/Zurich",
    "JFK": "America/New_York", "EWR": "America/New_York", "SFO": "America/Los_Angeles",
    "LAX": "America/Los_Angeles", "ORD": "America/Chicago", "YYZ": "America/Toronto",
    "SYD": "Australia/Sydney", "MEL": "Australia/Melbourne",
}


def resolve_airport_timezone(iata_code: Optional[str]) -> Optional[str]:
    """Return IANA timezone for known airport IATA codes without fabricating unknown zones."""
    if not iata_code or not isinstance(iata_code, str):
        return None
    return _IATA_TIMEZONES.get(iata_code.strip().upper())


class FlightScheduleRecord(BaseModel):
    """Normalized airline schedule or operational flight-status record (non-priced)."""

    provider_id: str
    capability: FlightCapability
    schedule_key: Optional[str] = None
    availability_status: str = "UNKNOWN"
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

