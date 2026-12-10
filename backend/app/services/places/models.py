from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, model_validator

from app.services.providers.health import ProviderStatus


class PlacesCapability(str, Enum):
    """Explicit capability boundaries separating place discovery from booking inventory."""

    ACCOMMODATION_DISCOVERY = "accommodation_discovery"
    ATTRACTION_DISCOVERY = "attraction_discovery"
    PLACE_DETAILS = "place_details"
    LIVE_ROOM_AVAILABILITY = "live_room_availability"
    LIVE_HOTEL_PRICING = "live_hotel_pricing"


class PlaceSearchQuery(BaseModel):
    """Generic Geoapify-compatible POI search query."""

    categories: List[str] = Field(..., min_length=1)
    latitude: Optional[float] = Field(default=None, ge=-90.0, le=90.0)
    longitude: Optional[float] = Field(default=None, ge=-180.0, le=180.0)
    radius_meters: int = Field(default=5000, ge=100, le=50000)
    place_id_filter: Optional[str] = None
    name_filter: Optional[str] = None
    conditions: List[str] = Field(default_factory=list)
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def validate_spatial_or_name_filter(self) -> "PlaceSearchQuery":
        has_coords = self.latitude is not None and self.longitude is not None
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("Both latitude and longitude must be provided together.")
        if not has_coords and not self.place_id_filter and not self.name_filter:
            raise ValueError(
                "Provide coordinates (latitude and longitude), place_id_filter, or name_filter."
            )
        return self


class AccommodationSearchQuery(BaseModel):
    """Query for discovering hotels and lodging properties (with optional live check-in/out)."""

    city: Optional[str] = None
    check_in_date: Optional[str] = None
    check_out_date: Optional[str] = None
    adults: int = Field(default=2, ge=1, le=20)
    currency: str = Field(default="INR", min_length=3, max_length=3)
    latitude: Optional[float] = Field(default=None, ge=-90.0, le=90.0)
    longitude: Optional[float] = Field(default=None, ge=-180.0, le=180.0)
    radius_meters: int = Field(default=8000, ge=100, le=50000)
    place_id_filter: Optional[str] = None
    categories: List[str] = Field(
        default_factory=lambda: [
            "accommodation.hotel",
            "accommodation.guest_house",
            "accommodation.hostel",
            "accommodation.apartment",
        ]
    )
    name_filter: Optional[str] = None
    conditions: List[str] = Field(default_factory=lambda: ["named"])
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)


class AttractionSearchQuery(BaseModel):
    """Query for discovering tourist attractions and points of interest."""

    latitude: Optional[float] = Field(default=None, ge=-90.0, le=90.0)
    longitude: Optional[float] = Field(default=None, ge=-180.0, le=180.0)
    radius_meters: int = Field(default=8000, ge=100, le=50000)
    place_id_filter: Optional[str] = None
    categories: List[str] = Field(
        default_factory=lambda: [
            "tourism.attraction",
            "tourism.sights",
            "entertainment.museum",
            "leisure.park",
        ]
    )
    name_filter: Optional[str] = None
    conditions: List[str] = Field(default_factory=lambda: ["named"])
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)


class PlaceDetailsQuery(BaseModel):
    """Query for enriched details of a specific place ID."""

    place_id: str = Field(..., min_length=4)


class PlaceCoordinates(BaseModel):
    """WGS-84 coordinates."""

    latitude: float
    longitude: float


class PlaceAddress(BaseModel):
    """Structured address fields returned by the places provider."""

    formatted: Optional[str] = None
    address_line1: Optional[str] = None
    address_line2: Optional[str] = None
    street: Optional[str] = None
    housenumber: Optional[str] = None
    suburb: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    postcode: Optional[str] = None
    country: Optional[str] = None
    country_code: Optional[str] = None


class PlaceContact(BaseModel):
    """Optional contact fields returned by Place Details."""

    phone: Optional[str] = None
    email: Optional[str] = None
    fax: Optional[str] = None
    website: Optional[str] = None


class PlaceFacilities(BaseModel):
    """Optional facility/accessibility attributes returned by Place Details."""

    internet_access: Optional[bool] = None
    wheelchair: Optional[bool | str] = None


class PlaceRecord(BaseModel):
    """Normalized point-of-interest record without fabricated fields."""

    provider_id: str
    place_id: str
    name: Optional[str] = None
    categories: List[str] = Field(default_factory=list)
    coordinates: Optional[PlaceCoordinates] = None
    address: Optional[PlaceAddress] = None
    distance_meters: Optional[float] = None
    opening_hours: Optional[str] = None
    contact: Optional[PlaceContact] = None
    facilities: Optional[PlaceFacilities] = None
    stars: Optional[int] = None
    image_url: Optional[str] = None
    datasource_name: Optional[str] = None
    attribution: Optional[str] = None
    retrieved_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class AccommodationPlaceRecord(PlaceRecord):
    """Accommodation property record supporting both live pricing and discovery-only sources."""

    price_per_night: Optional[float] = None
    total_price: Optional[float] = None
    currency: Optional[str] = None
    rating: Optional[float] = None
    reviews: Optional[int] = None
    amenities: List[str] = Field(default_factory=list)
    link: Optional[str] = None
    supports_live_pricing: bool = False
    supports_live_availability: bool = False
    is_bookable: bool = False


class PlaceGeocodeResult(BaseModel):
    """Resolved location coordinates and place identifier from geocoding."""

    provider_id: str
    place_id: Optional[str] = None
    formatted: Optional[str] = None
    coordinates: PlaceCoordinates
    attribution: Optional[str] = None


class PlacesConnectivityResult(BaseModel):
    """Result of an explicit places-provider API connectivity probe."""

    provider_id: str
    verified_live: bool
    status: ProviderStatus
    endpoint_checked: str
    latency_ms: Optional[float] = None
    message: str
    rate_limit_info: Dict[str, Any] = Field(default_factory=dict)
    checked_at: datetime

