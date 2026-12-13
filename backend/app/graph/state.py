import math
from datetime import datetime
from typing import Annotated, Any, Dict, List, Literal, Mapping, Optional, TypedDict
from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator, model_validator

from app.services.buses.models import (
    BusOperatorInfo,
    IntercityBusTrip,
    PublicTransitDepartureRecord,
    PublicTransitRouteRecord,
    PublicTransitStopRecord,
)
from app.services.flights.models import (
    AircraftStateRecord,
    FlightOffer,
    FlightScheduleRecord,
)
from app.services.places.models import (
    AccommodationPlaceRecord,
    PlaceCoordinates,
    PlaceRecord,
)
from app.services.routing.models import DistanceMatrixResult, GeocodeResult, RouteResult
from app.services.trains.models import (
    StationInfoRecord,
    TrainAvailabilityRecord,
    TrainFareRecord,
    TrainLiveStatusRecord,
    TrainScheduleRecord,
)
from app.services.weather.models import WeatherForecastResult


class FlightResearchState(BaseModel):
    """Typed container for Flight Research Agent outputs."""

    search_status: str = "pending"
    trip_type: Optional[str] = None
    origin_iata: Optional[str] = None
    destination_iata: Optional[str] = None
    return_date: Optional[str] = None
    searched_at: Optional[datetime] = None
    primary_provider: Optional[str] = None
    offers: List[FlightOffer] = Field(default_factory=list)
    return_offers: List[FlightOffer] = Field(default_factory=list)
    schedules: List[FlightScheduleRecord] = Field(default_factory=list)
    return_schedules: List[FlightScheduleRecord] = Field(default_factory=list)
    statuses: List[FlightScheduleRecord] = Field(default_factory=list)
    aircraft_tracking: List[AircraftStateRecord] = Field(default_factory=list)
    providers_queried: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    provider_errors: List[Dict[str, Any]] = Field(default_factory=list)


class TrainResearchState(BaseModel):
    """Typed container for Train Research Agent outputs."""

    search_status: str = "pending"
    origin_station: Optional[str] = None
    destination_station: Optional[str] = None
    journey_date: Optional[str] = None
    return_journey_date: Optional[str] = None
    travel_class: str = "3A"
    quota: str = "GN"
    searched_at: Optional[datetime] = None
    primary_provider: Optional[str] = None
    schedules: List[TrainScheduleRecord] = Field(default_factory=list)
    return_schedules: List[TrainScheduleRecord] = Field(default_factory=list)
    availability: List[TrainAvailabilityRecord] = Field(default_factory=list)
    return_availability: List[TrainAvailabilityRecord] = Field(default_factory=list)
    fares: List[TrainFareRecord] = Field(default_factory=list)
    return_fares: List[TrainFareRecord] = Field(default_factory=list)
    live_statuses: List[TrainLiveStatusRecord] = Field(default_factory=list)
    stations: List[StationInfoRecord] = Field(default_factory=list)
    providers_queried: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    provider_errors: List[Dict[str, Any]] = Field(default_factory=list)


class BusResearchState(BaseModel):
    """Typed container for Bus & Public Transit Research Agent outputs."""

    search_status: str = "pending"
    origin: Optional[str] = None
    destination: Optional[str] = None
    travel_date: Optional[str] = None
    return_travel_date: Optional[str] = None
    searched_at: Optional[datetime] = None
    primary_provider: Optional[str] = None
    intercity_trips: List[IntercityBusTrip] = Field(default_factory=list)
    return_intercity_trips: List[IntercityBusTrip] = Field(default_factory=list)
    transit_operators: List[BusOperatorInfo] = Field(default_factory=list)
    transit_routes: List[PublicTransitRouteRecord] = Field(default_factory=list)
    transit_stops: List[PublicTransitStopRecord] = Field(default_factory=list)
    transit_departures: List[PublicTransitDepartureRecord] = Field(default_factory=list)
    providers_queried: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    provider_errors: List[Dict[str, Any]] = Field(default_factory=list)


class HotelResearchState(BaseModel):
    """Typed container for Hotel Research Agent discovery outputs."""

    search_status: str = "pending"
    destination: Optional[str] = None
    search_location: Optional[PlaceCoordinates] = None
    searched_at: Optional[datetime] = None
    primary_provider: Optional[str] = None
    attribution: Optional[str] = None
    supports_live_pricing: bool = False
    supports_live_availability: bool = False
    accommodations: List[AccommodationPlaceRecord] = Field(default_factory=list)
    providers_queried: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    provider_errors: List[Dict[str, Any]] = Field(default_factory=list)


class DestinationResearchState(BaseModel):
    """Typed container for Destination & Activities Agent outputs."""

    search_status: str = "pending"
    destination: Optional[str] = None
    search_location: Optional[PlaceCoordinates] = None
    searched_at: Optional[datetime] = None
    primary_provider: Optional[str] = None
    attribution: Optional[str] = None
    categories_queried: List[str] = Field(default_factory=list)
    attractions: List[PlaceRecord] = Field(default_factory=list)
    providers_queried: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    provider_errors: List[Dict[str, Any]] = Field(default_factory=list)


class RoutingState(BaseModel):
    """Typed container for route geometry, distances, durations, and geocoding."""

    routes: List[RouteResult] = Field(default_factory=list)
    distance_matrix: Optional[DistanceMatrixResult] = None
    geocoded_waypoints: List[GeocodeResult] = Field(default_factory=list)
    providers_queried: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


class ItineraryActivityItem(BaseModel):
    """Single scheduled activity, meal break, or free-time slot within a day."""

    title: str
    category: Literal["attraction", "meal", "free_time", "transit", "accommodation"]
    description: str
    start_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    end_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    duration_minutes: int = Field(..., ge=1)
    location_name: Optional[str] = None
    address: Optional[str] = None
    coordinates: Optional[PlaceCoordinates] = None
    travel_distance_meters: Optional[float] = None
    travel_duration_seconds: Optional[float] = None
    source_place_id: Optional[str] = None
    source_provider: Optional[str] = None
    is_confirmed: bool = False
    data_source_note: Optional[str] = None


class ItineraryDayItem(BaseModel):
    """Single day entry in a synthesized itinerary."""

    day_number: int = Field(..., ge=1)
    date: Optional[str] = None
    title: str
    weather_summary: Optional[str] = None
    accommodation_base: Optional[str] = None
    activities: List[str] = Field(default_factory=list)
    items: List[ItineraryActivityItem] = Field(default_factory=list)
    notes: Optional[str] = None


class ItineraryPlanState(BaseModel):
    """Typed container for Itinerary Agent output."""

    generation_status: str = "pending"
    destination: Optional[str] = None
    departure_date: Optional[str] = None
    return_date: Optional[str] = None
    trip_duration_days: int = 0
    travelers: Optional[int] = None
    generated_at: Optional[datetime] = None
    data_sources: List[str] = Field(default_factory=list)
    days: List[ItineraryDayItem] = Field(default_factory=list)
    highlights: List[str] = Field(default_factory=list)
    notes: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    provider_errors: List[Dict[str, Any]] = Field(default_factory=list)


class BudgetCategoryItem(BaseModel):
    """Single category allocation or estimate in trip budget."""

    category: str
    estimated_amount: float = Field(default=0.0, ge=0)
    currency: str = "INR"
    status: Literal["quoted", "estimated", "unknown", "partially_quoted"] = "unknown"
    percentage: Optional[float] = Field(default=None, ge=0, le=100)
    source_provider: Optional[str] = None
    notes: Optional[str] = None


class CurrencyConversionDetail(BaseModel):
    """Recorded exchange-rate conversion applied during budget aggregation."""

    from_currency: str
    to_currency: str
    rate: float = Field(..., gt=0)
    source: str


class OptimizationRecommendation(BaseModel):
    """Verifiable cost or itinerary optimization suggestion."""

    category: Literal["transport", "accommodation", "itinerary", "budget"]
    title: str
    description: str
    potential_savings: Optional[float] = Field(default=None, ge=0)
    currency: Optional[str] = None


class BudgetEstimateState(BaseModel):
    """Typed container for Budget & Optimization Agent output."""

    calculation_status: str = "completed"
    user_budget: Optional[float] = Field(default=None, ge=0)
    total_estimated: Optional[float] = Field(default=None, ge=0)
    quoted_total: float = Field(default=0.0, ge=0)
    estimated_guidance_total: float = Field(default=0.0, ge=0)
    currency: str = "INR"
    unconverted_totals: Dict[str, float] = Field(default_factory=dict)
    conversions_applied: List[CurrencyConversionDetail] = Field(default_factory=list)
    per_person_estimated: Optional[float] = Field(default=None, ge=0)
    daily_estimated: Optional[float] = Field(default=None, ge=0)
    within_budget: Optional[bool] = None
    budget_delta: Optional[float] = None
    budget_fit_status: Literal[
        "within_budget", "over_budget", "incomplete_pricing", "no_budget_set"
    ] = "incomplete_pricing"
    categories: List[BudgetCategoryItem] = Field(default_factory=list)
    missing_cost_categories: List[str] = Field(default_factory=list)
    recommendations: List[OptimizationRecommendation] = Field(default_factory=list)
    llm_guidance: Optional[str] = None
    source_references: List[str] = Field(default_factory=list)
    calculated_at: Optional[datetime] = None
    notes: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


ValidationSeverity = Literal["critical", "error", "warning", "info"]


class ValidationFinding(BaseModel):
    """Structured consistency finding across research, itinerary, or budget data."""

    check_id: str
    domain: str
    severity: ValidationSeverity
    message: str
    affected_agent: Optional[str] = None
    affected_fields: List[str] = Field(default_factory=list)


class ValidationCheckResult(BaseModel):
    """Outcome summary for an individual consistency check."""

    check_id: str
    domain: str
    passed: bool
    severity: Optional[ValidationSeverity] = None
    summary: str


class ProviderSourceMeta(BaseModel):
    """Source attribution and retrieval freshness entry for final user responses."""

    domain: str
    provider_id: Optional[str] = None
    data_kind: Literal["live_provider", "estimate", "static_reference", "unavailable"]
    retrieved_at: Optional[datetime] = None
    attribution: Optional[str] = None
    status: str


def _check_safe_http_url(url: Optional[str]) -> Optional[str]:
    if url is None:
        return None
    cleaned = url.strip()
    if not cleaned:
        return None
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError("External URL must use http or https with a valid host.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("External URL must not contain embedded credentials.")
    return cleaned


class ExternalLinkRecord(BaseModel):
    """Provider-supplied external booking or informational link (never pre-booked)."""

    label: str
    url: str
    category: Literal["flight", "train", "bus", "hotel", "activity", "provider"]
    provider_id: Optional[str] = None
    is_booking_completed: bool = False

    @field_validator("url")
    @classmethod
    def validate_url_safe(cls, value: str) -> str:
        safe = _check_safe_http_url(value)
        if safe is None:
            raise ValueError("External link URL must be a valid http/https URL.")
        return safe

    @field_validator("is_booking_completed")
    @classmethod
    def validate_not_booked(cls, value: bool) -> bool:
        if value is True:
            raise ValueError("External links must not claim completed bookings.")
        return False


class TripOverviewSummary(BaseModel):
    """Canonical trip overview extracted from TripState and highlights."""

    request_id: str
    source: str
    destination: str
    departure_date: str
    return_date: str
    trip_duration_days: int
    travelers: int
    total_budget: Optional[float] = None
    currency: str
    travel_preferences: List[str] = Field(default_factory=list)
    transport_preference: str
    include_hotel_recommendations: bool
    must_visit_places: List[str] = Field(default_factory=list)
    highlights: List[str] = Field(default_factory=list)


class TransportOptionSummary(BaseModel):
    """Normalized summary of a researched flight, train, bus, or transit option."""

    mode: Literal["flight", "train", "bus", "public_transit"]
    direction: Literal["outbound", "return"] = "outbound"
    journey_date: Optional[str] = None
    title: str
    provider_id: str
    data_kind: Literal["live_provider", "estimate", "static_reference"]
    carrier_or_operator: Optional[str] = None
    service_number: Optional[str] = None
    route: Optional[str] = None
    origin_name: Optional[str] = None
    destination_name: Optional[str] = None
    departure_time: Optional[str] = None
    arrival_time: Optional[str] = None
    departure_timezone: Optional[str] = None
    arrival_timezone: Optional[str] = None
    duration_minutes: Optional[int] = Field(default=None, ge=0)
    stops: Optional[int] = Field(default=None, ge=0)
    travel_class: Optional[str] = None
    price: Optional[float] = Field(default=None, ge=0)
    fare_basis: Literal["total", "per_person"] = "total"
    currency: Optional[str] = None
    offer_id: Optional[str] = None
    availability_status: Optional[str] = None
    availability_provider: Optional[str] = None
    available_seats: Optional[int] = Field(default=None, ge=0)
    total_seats: Optional[int] = Field(default=None, ge=0)
    availability_detail: Optional[str] = None
    availability_checked_at: Optional[datetime] = None
    external_url: Optional[str] = None

    @field_validator("price")
    @classmethod
    def validate_finite_price(cls, value: Optional[float]) -> Optional[float]:
        if value is not None and not math.isfinite(value):
            raise ValueError("Transport price must be finite.")
        return value

    @field_validator("currency")
    @classmethod
    def validate_currency_iso(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip().upper()
        if len(cleaned) != 3 or not cleaned.isalpha():
            raise ValueError("Transport currency must be a 3-letter code.")
        return cleaned

    @field_validator("external_url")
    @classmethod
    def validate_external_url(cls, value: Optional[str]) -> Optional[str]:
        return _check_safe_http_url(value)


class TransportSectionSummary(BaseModel):
    """Aggregated transport findings across flights, trains, buses, and public transit."""

    status: Literal["available", "partial", "skipped", "failed", "unavailable"]
    flights_status: str
    trains_status: str
    buses_status: str
    options: List[TransportOptionSummary] = Field(default_factory=list)
    alternatives_count: int = 0
    notes: List[str] = Field(default_factory=list)


class AccommodationOptionSummary(BaseModel):
    """Normalized summary of a discovered stay property (truthful booking boundaries)."""

    name: str
    category: Optional[str] = None
    address: Optional[str] = None
    coordinates: Optional[PlaceCoordinates] = None
    distance_meters: Optional[float] = None
    amenities: List[str] = Field(default_factory=list)
    stars: Optional[int] = Field(default=None, ge=1, le=5)
    rating: Optional[float] = None
    reviews: Optional[int] = None
    price_per_night: Optional[float] = None
    total_price: Optional[float] = None
    currency: Optional[str] = None
    phone: Optional[str] = None
    website: Optional[str] = None
    image_url: Optional[str] = None
    provider_id: str
    data_kind: Literal["static_reference", "live_provider"] = "static_reference"
    is_bookable: bool = False
    price_available: bool = False

    @field_validator("website", "image_url")
    @classmethod
    def validate_website(cls, value: Optional[str]) -> Optional[str]:
        return _check_safe_http_url(value)


class HotelSectionSummary(BaseModel):
    """Aggregated accommodation discovery findings."""

    status: Literal["available", "skipped", "failed", "unavailable"]
    supports_live_pricing: bool = False
    supports_live_availability: bool = False
    accommodations: List[AccommodationOptionSummary] = Field(default_factory=list)
    total_found: int = 0
    attribution: Optional[str] = None
    notes: List[str] = Field(default_factory=list)


class ActivityOptionSummary(BaseModel):
    """Normalized summary of a discovered tourist attraction or activity."""

    name: str
    category: Optional[str] = None
    address: Optional[str] = None
    coordinates: Optional[PlaceCoordinates] = None
    distance_meters: Optional[float] = None
    opening_hours: Optional[str] = None
    website: Optional[str] = None
    image_url: Optional[str] = None
    provider_id: str
    data_kind: Literal["static_reference", "live_provider"] = "static_reference"

    @field_validator("website", "image_url")
    @classmethod
    def validate_website(cls, value: Optional[str]) -> Optional[str]:
        return _check_safe_http_url(value)


class DestinationActivitiesSummary(BaseModel):
    """Aggregated destination attractions and activities findings."""

    status: Literal["available", "skipped", "failed", "unavailable"]
    destination: Optional[str] = None
    activities: List[ActivityOptionSummary] = Field(default_factory=list)
    total_found: int = 0
    attribution: Optional[str] = None
    notes: List[str] = Field(default_factory=list)


class ItinerarySectionSummary(BaseModel):
    """Structured day-wise itinerary summary or honest unavailable notice."""

    status: Literal["available", "partial", "unavailable", "failed"]
    trip_duration_days: int = 0
    days: List[ItineraryDayItem] = Field(default_factory=list)
    notes: List[str] = Field(default_factory=list)


class BudgetSectionSummary(BaseModel):
    """Structured budget breakdown preserving currencies and missing-cost categories."""

    status: Literal["available", "incomplete_pricing", "unavailable", "failed"]
    currency: str
    user_budget: Optional[float] = None
    total_estimated: Optional[float] = None
    quoted_total: float = 0.0
    estimated_guidance_total: float = 0.0
    per_person_estimated: Optional[float] = None
    budget_delta: Optional[float] = None
    within_budget: Optional[bool] = None
    budget_fit_status: Optional[str] = None
    llm_guidance: Optional[str] = None
    unconverted_totals: Dict[str, float] = Field(default_factory=dict)
    categories: List[BudgetCategoryItem] = Field(default_factory=list)
    missing_cost_categories: List[str] = Field(default_factory=list)
    recommendations: List[OptimizationRecommendation] = Field(default_factory=list)
    notes: List[str] = Field(default_factory=list)


class UnavailableSectionInfo(BaseModel):
    """Structured record of any skipped, failed, incomplete, or unavailable section."""

    section: str
    status: Literal["skipped", "failed", "unavailable", "incomplete"]
    reason: str


class FinalTripResponse(BaseModel):
    """Typed final response contract assembled from validated TripState."""

    request_id: str
    generated_at: datetime
    workflow_status: Literal["completed", "completed_with_warnings", "failed", "initialized"]
    validation_status: Optional[Literal["valid", "valid_with_warnings", "invalid"]] = None
    is_consistent: Optional[bool] = None
    booking_completed: bool = False
    summary_text: str
    trip_summary: TripOverviewSummary
    transport: TransportSectionSummary
    hotels: HotelSectionSummary
    destination_activities: DestinationActivitiesSummary
    itinerary: ItinerarySectionSummary
    budget: BudgetSectionSummary
    warnings: List[str] = Field(default_factory=list)
    unavailable_sections: List[UnavailableSectionInfo] = Field(default_factory=list)
    provider_sources: List[ProviderSourceMeta] = Field(default_factory=list)
    external_links: List[ExternalLinkRecord] = Field(default_factory=list)

    @model_validator(mode="after")
    def enforce_response_invariants(self) -> "FinalTripResponse":
        if self.booking_completed is True:
            raise ValueError("FinalTripResponse must never set booking_completed=True.")
        if self.trip_summary.trip_duration_days < 1 or self.trip_summary.travelers < 1:
            raise ValueError("Trip summary duration and travelers must be positive.")
        if self.budget.total_estimated is not None and self.budget.total_estimated < 0:
            raise ValueError("Budget total_estimated must not be negative.")
        return self


class ConsistencyValidationState(BaseModel):
    """Typed container for Validation & Consistency Agent output."""

    overall_status: Literal["valid", "valid_with_warnings", "invalid"] = "valid"
    is_consistent: bool
    ready_for_final_response: bool = False
    validated_at: Optional[datetime] = None
    checks_passed: List[str] = Field(default_factory=list)
    issues: List[str] = Field(default_factory=list)
    checks: List[ValidationCheckResult] = Field(default_factory=list)
    findings: List[ValidationFinding] = Field(default_factory=list)
    errors: List[ValidationFinding] = Field(default_factory=list)
    warnings: List[ValidationFinding] = Field(default_factory=list)
    info: List[ValidationFinding] = Field(default_factory=list)
    affected_agents: List[str] = Field(default_factory=list)


_AGENT_STATUS_PRECEDENCE: Dict[str, int] = {
    "pending": 0,
    "running": 1,
    "skipped": 2,
    "completed": 3,
    "failed": 3,
}


def _take_latest_str(existing: Optional[str], incoming: Optional[str]) -> str:
    if isinstance(incoming, str) and incoming.strip():
        return incoming
    return existing or ""


def _merge_agent_statuses(
    existing: Optional[Dict[str, Dict[str, Any]]],
    incoming: Optional[Dict[str, Dict[str, Any]]],
) -> Dict[str, Dict[str, Any]]:
    """Merge per-agent AgentExecutionRecord dicts without losing concurrent updates."""
    merged: Dict[str, Dict[str, Any]] = {
        k: dict(v) for k, v in (existing or {}).items() if isinstance(v, Mapping)
    }
    for agent_id, rec in (incoming or {}).items():
        if not isinstance(rec, Mapping):
            continue
        prev = merged.get(agent_id)
        if prev is not None:
            prev_rank = _AGENT_STATUS_PRECEDENCE.get(str(prev.get("status") or ""), 0)
            new_rank = _AGENT_STATUS_PRECEDENCE.get(str(rec.get("status") or ""), 0)
            if new_rank < prev_rank:
                continue
        merged[agent_id] = dict(rec)
    return merged


def _merge_error_records(
    existing: Optional[List[Dict[str, Any]]],
    incoming: Optional[List[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """Append unique structured AgentErrorRecord dicts across concurrent branches."""
    merged: List[Dict[str, Any]] = [
        dict(item) for item in (existing or []) if isinstance(item, Mapping)
    ]
    seen = {
        (
            str(item.get("agent_id") or ""),
            str(item.get("error_type") or ""),
            str(item.get("message") or ""),
            str(item.get("timestamp") or ""),
        )
        for item in merged
    }
    for item in incoming or []:
        if not isinstance(item, Mapping):
            continue
        sig = (
            str(item.get("agent_id") or ""),
            str(item.get("error_type") or ""),
            str(item.get("message") or ""),
            str(item.get("timestamp") or ""),
        )
        if sig not in seen:
            seen.add(sig)
            merged.append(dict(item))
    return merged


def _merge_unique_strings(
    existing: Optional[List[str]],
    incoming: Optional[List[str]],
) -> List[str]:
    """Append unique strings in order across concurrent branches."""
    merged = list(existing or [])
    seen = set(merged)
    for item in incoming or []:
        if isinstance(item, str) and item not in seen:
            seen.add(item)
            merged.append(item)
    return merged


def _merge_pending_steps(
    existing: Optional[List[str]],
    incoming: Optional[List[str]],
) -> List[str]:
    """Safely intersect remaining pending_steps when parallel branches clear different items."""
    if existing is None or len(existing) == 0:
        return list(incoming or [])
    if incoming is None:
        return list(existing)
    incoming_set = set(incoming)
    return [step for step in existing if step in incoming_set]


def apply_trip_state_delta(
    base_state: Mapping[str, Any],
    delta: Mapping[str, Any],
) -> "TripState":
    """Merge a partial LangGraph node update into a TripState copy using field reducers."""
    merged: Dict[str, Any] = dict(base_state)
    for key, val in delta.items():
        if key == "current_node":
            merged[key] = _take_latest_str(merged.get(key), val)
        elif key == "agent_statuses":
            merged[key] = _merge_agent_statuses(merged.get(key), val)
        elif key == "errors":
            merged[key] = _merge_error_records(merged.get(key), val)
        elif key in ("warnings", "completed_steps"):
            merged[key] = _merge_unique_strings(merged.get(key), val)
        elif key == "pending_steps":
            merged[key] = _merge_pending_steps(merged.get(key), val)
        else:
            merged[key] = val
    return merged  # type: ignore[return-value]


class TripState(TypedDict, total=False):
    """Centralized shared LangGraph workflow state across all TripMate AI phases."""

    # Request identity & lifecycle
    request_id: str
    created_at: str
    status: str
    current_node: Annotated[str, _take_latest_str]
    next_route: str

    # Canonical trip request parameters (single source of truth)
    source: str
    destination: str
    departure_date: str
    return_date: str
    trip_duration_days: int
    travelers: int
    total_budget: Optional[float]
    currency: str
    travel_preferences: List[str]
    transport_preference: str
    include_hotel_recommendations: bool
    must_visit_places: List[str]

    # Execution & agent tracking (with concurrency-safe reducers)
    completed_steps: Annotated[List[str], _merge_unique_strings]
    pending_steps: Annotated[List[str], _merge_pending_steps]
    agent_statuses: Annotated[Dict[str, Dict[str, Any]], _merge_agent_statuses]
    errors: Annotated[List[Dict[str, Any]], _merge_error_records]
    warnings: Annotated[List[str], _merge_unique_strings]

    # Nullable domain research & synthesis results
    flight_research: Optional[Dict[str, Any]]
    train_research: Optional[Dict[str, Any]]
    bus_research: Optional[Dict[str, Any]]
    hotel_research: Optional[Dict[str, Any]]
    destination_research: Optional[Dict[str, Any]]
    routing_info: Optional[Dict[str, Any]]
    weather_info: Optional[Dict[str, Any]]
    itinerary_plan: Optional[Dict[str, Any]]
    budget_estimate: Optional[Dict[str, Any]]
    validation_report: Optional[Dict[str, Any]]
    final_response: Optional[Dict[str, Any]]


from app.agents.models import AgentErrorRecord, AgentExecutionRecord


class TripStateSnapshot(BaseModel):
    """Pydantic validation mirror for inspecting or validating a complete TripState."""

    request_id: str
    created_at: str
    status: str
    current_node: str
    next_route: str

    source: str
    destination: str
    departure_date: str
    return_date: str
    trip_duration_days: int = Field(..., ge=1)
    travelers: int = Field(..., ge=1, le=20)
    total_budget: Optional[float] = Field(default=None, ge=0)
    currency: str
    travel_preferences: List[str] = Field(default_factory=list)
    transport_preference: str
    include_hotel_recommendations: bool
    must_visit_places: List[str] = Field(default_factory=list)

    completed_steps: List[str] = Field(default_factory=list)
    pending_steps: List[str] = Field(default_factory=list)
    agent_statuses: Dict[str, AgentExecutionRecord] = Field(default_factory=dict)
    errors: List[AgentErrorRecord] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)

    flight_research: Optional[FlightResearchState] = None
    train_research: Optional[TrainResearchState] = None
    bus_research: Optional[BusResearchState] = None
    hotel_research: Optional[HotelResearchState] = None
    destination_research: Optional[DestinationResearchState] = None
    routing_info: Optional[RoutingState] = None
    weather_info: Optional[WeatherForecastResult] = None
    itinerary_plan: Optional[ItineraryPlanState] = None
    budget_estimate: Optional[BudgetEstimateState] = None
    validation_report: Optional[ConsistencyValidationState] = None
    final_response: Optional[FinalTripResponse] = None
