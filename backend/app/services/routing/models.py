from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from app.services.providers.health import ProviderStatus


class RoutingCapability(str, Enum):
    """Supported capabilities for maps & routing adapters."""

    DIRECTIONS = "directions"
    DISTANCE_MATRIX = "distance_matrix"
    ISOCHRONES = "isochrones"
    GEOCODING = "geocoding"


class TravelProfile(str, Enum):
    """Official OpenRouteService v2 routing profiles."""

    DRIVING_CAR = "driving-car"
    DRIVING_HGV = "driving-hgv"
    FOOT_WALKING = "foot-walking"
    FOOT_HIKING = "foot-hiking"
    CYCLING_REGULAR = "cycling-regular"
    CYCLING_ROAD = "cycling-road"
    CYCLING_MOUNTAIN = "cycling-mountain"
    CYCLING_ELECTRIC = "cycling-electric"
    WHEELCHAIR = "wheelchair"


class GeoCoordinate(BaseModel):
    """WGS-84 geographic coordinate."""

    latitude: float = Field(..., ge=-90.0, le=90.0)
    longitude: float = Field(..., ge=-180.0, le=180.0)


class DirectionsQuery(BaseModel):
    """Route calculation query across two or more waypoints."""

    waypoints: List[GeoCoordinate] = Field(..., min_length=2)
    profile: TravelProfile = TravelProfile.DRIVING_CAR
    preference: Optional[str] = Field(default=None, pattern="^(recommended|shortest|fastest)$")


class MatrixQuery(BaseModel):
    """Travel distance & duration matrix query."""

    locations: List[GeoCoordinate] = Field(..., min_length=2)
    profile: TravelProfile = TravelProfile.DRIVING_CAR
    sources: Optional[List[int]] = None
    destinations: Optional[List[int]] = None
    metrics: List[str] = Field(default_factory=lambda: ["distance", "duration"])


class GeocodeQuery(BaseModel):
    """Forward geocoding query."""

    text: str = Field(..., min_length=2, max_length=200)
    limit: int = Field(default=5, ge=1, le=20)


class RouteStep(BaseModel):
    """Turn-by-turn segment returned by directions API."""

    instruction: str
    distance_meters: float
    duration_seconds: float
    name: Optional[str] = None


class RouteResult(BaseModel):
    """Normalized routing geometry, distance, and duration."""

    provider_id: str
    profile: TravelProfile
    distance_meters: float
    duration_seconds: float
    geometry_coordinates: List[GeoCoordinate] = Field(default_factory=list)
    bbox: Optional[List[float]] = None
    steps: List[RouteStep] = Field(default_factory=list)


class DistanceMatrixResult(BaseModel):
    """Normalized duration and distance matrices."""

    provider_id: str
    profile: TravelProfile
    durations_seconds: List[List[Optional[float]]] = Field(default_factory=list)
    distances_meters: List[List[Optional[float]]] = Field(default_factory=list)


class GeocodeResult(BaseModel):
    """Normalized geocoding match."""

    provider_id: str
    label: str
    name: Optional[str] = None
    country: Optional[str] = None
    coordinates: GeoCoordinate


class RoutingConnectivityResult(BaseModel):
    """Result of an explicit routing provider connectivity check."""

    provider_id: str
    verified_live: bool
    status: ProviderStatus
    endpoint_checked: str
    latency_ms: Optional[float] = None
    message: str
    rate_limit_info: Dict[str, Any] = Field(default_factory=dict)
    checked_at: datetime

