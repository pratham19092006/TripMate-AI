from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.graph.state import ProviderSourceMeta
from app.schemas.profile import (
    _clean_unique_text_list,
    _normalize_optional_enum_str,
    _normalize_optional_text,
    _normalize_travel_preferences_list,
    TravelStyle,
    TripPace,
    validate_profile_id,
)
from app.schemas.trip import CurrencyCode, TransportPreference, TravelPreference


class RecommendationRequest(BaseModel):
    """Input request for personalized recommendations; explicit values override profile defaults."""

    model_config = ConfigDict(extra="forbid")

    profile_id: Optional[str] = Field(
        default=None,
        description="Optional saved Travel Profile ID used as personalization context.",
    )
    request_id: Optional[str] = Field(
        default=None,
        description="Optional saved trip request_id whose explicit parameters act as current context.",
    )
    destination: Optional[str] = Field(
        default=None,
        max_length=120,
        description="Optional destination override for attractions and accommodations discovery.",
    )
    travel_preferences: Optional[List[TravelPreference]] = Field(
        default=None,
        description="Explicit travel preferences overriding profile preferred_travel_types.",
    )
    interests: Optional[List[str]] = Field(
        default=None,
        description="Explicit interests/activity keywords supplementing or overriding profile interests.",
    )
    budget_amount: Optional[float] = Field(
        default=None,
        ge=0,
        le=100_000_000,
        description="Explicit trip budget amount overriding profile budget_range.",
    )
    currency: Optional[CurrencyCode] = Field(
        default=None,
        description="Explicit currency code overriding profile preferred_currency.",
    )
    transport_preference: Optional[TransportPreference] = Field(
        default=None,
        description="Explicit transport mode overriding profile preferred_transport_modes.",
    )
    travel_style: Optional[TravelStyle] = Field(
        default=None,
        description="Explicit travel style overriding profile travel_style.",
    )
    preferred_trip_pace: Optional[TripPace] = Field(
        default=None,
        description="Explicit trip pace overriding profile preferred_trip_pace.",
    )
    accommodation_types: Optional[List[str]] = Field(
        default=None,
        description="Explicit accommodation types overriding profile accommodation preferences.",
    )
    accessibility_requirements: Optional[List[str]] = Field(
        default=None,
        description="Optional accessibility needs for current trip request.",
    )
    include_accommodations: bool = Field(
        default=True,
        description="Whether to run real-world accommodation discovery.",
    )
    include_activities: bool = Field(
        default=True,
        description="Whether to run real-world destination attractions/activities discovery.",
    )
    max_results_per_category: int = Field(default=6, ge=1, le=20)

    @field_validator("profile_id", mode="before")
    @classmethod
    def check_profile_id(cls, value: object) -> Optional[str]:
        if value is None:
            return None
        if isinstance(value, str) and not value.strip():
            return None
        if not isinstance(value, str):
            raise ValueError("Profile ID must be a string.")
        return validate_profile_id(value)

    @field_validator("request_id", "destination", mode="before")
    @classmethod
    def clean_optional_strings(cls, value: object) -> object:
        return _normalize_optional_text(value)

    @field_validator("travel_preferences", mode="before")
    @classmethod
    def normalize_prefs(cls, value: object) -> object:
        if value is None:
            return None
        return _normalize_travel_preferences_list(value)

    @field_validator("interests", "accommodation_types", "accessibility_requirements", mode="before")
    @classmethod
    def clean_text_lists(cls, value: object) -> Optional[List[str]]:
        if value is None:
            return None
        return _clean_unique_text_list(value, field_label="recommendation list field")

    @field_validator("currency", mode="before")
    @classmethod
    def norm_currency(cls, value: object) -> object:
        return _normalize_optional_enum_str(value, uppercase=True)

    @field_validator("transport_preference", "travel_style", "preferred_trip_pace", mode="before")
    @classmethod
    def norm_enums(cls, value: object) -> object:
        return _normalize_optional_enum_str(value, uppercase=False)


class ScoreFactor(BaseModel):
    """Transparent deterministic breakdown entry explaining part of a recommendation score."""

    factor: str
    points: int
    reason: str


class RecommendationSufficiency(BaseModel):
    """Describes whether enough profile or request context exists for personalization."""

    has_profile: bool = False
    has_trip_history: bool = False
    has_request_preferences: bool = False
    sufficient_for_personalization: bool = False
    missing_signals: List[str] = Field(default_factory=list)


class EffectiveRecommendationContext(BaseModel):
    """Resolved recommendation context after merging current request priority over saved profile."""

    profile_id: Optional[str] = None
    active_destination: Optional[str] = None
    travel_preferences: List[str] = Field(default_factory=list)
    interests: List[str] = Field(default_factory=list)
    budget_amount: Optional[float] = None
    budget_range_min: Optional[float] = None
    budget_range_max: Optional[float] = None
    currency: Optional[str] = None
    transport_modes: List[str] = Field(default_factory=list)
    travel_style: Optional[str] = None
    preferred_trip_pace: Optional[str] = None
    accommodation_types: List[str] = Field(default_factory=list)
    dietary_preferences: List[str] = Field(default_factory=list)
    accessibility_preferences: List[str] = Field(default_factory=list)
    visited_destinations: List[str] = Field(default_factory=list)
    applied_overrides: List[str] = Field(default_factory=list)


class DestinationRecommendation(BaseModel):
    """Deterministically scored destination recommendation without fabricated pricing."""

    destination: str
    country_or_region: str
    match_score: int = Field(..., ge=0, le=100)
    score_breakdown: List[ScoreFactor] = Field(default_factory=list)
    matched_preferences: List[str] = Field(default_factory=list)
    previously_visited: bool = False
    explanation: str
    suitability_tags: List[str] = Field(default_factory=list)
    source_attribution: str


class ActivityRecommendation(BaseModel):
    """Real-world attraction or activity recommendation sourced from Geoapify Places."""

    name: str
    place_id: str
    category: Optional[str] = None
    address: Optional[str] = None
    opening_hours: Optional[str] = None
    website: Optional[str] = None
    distance_meters: Optional[float] = None
    match_score: int = Field(..., ge=0, le=100)
    score_breakdown: List[ScoreFactor] = Field(default_factory=list)
    matched_preferences: List[str] = Field(default_factory=list)
    explanation: str
    provider_id: str
    data_kind: Literal["static_reference", "live_provider"] = "static_reference"
    retrieved_at: Optional[datetime] = None


class AccommodationRecommendation(BaseModel):
    """Real-world accommodation place recommendation without fabricated rates or availability."""

    name: str
    place_id: str
    category: Optional[str] = None
    address: Optional[str] = None
    website: Optional[str] = None
    distance_meters: Optional[float] = None
    match_score: int = Field(..., ge=0, le=100)
    score_breakdown: List[ScoreFactor] = Field(default_factory=list)
    matched_preferences: List[str] = Field(default_factory=list)
    explanation: str
    provider_id: str
    data_kind: Literal["static_reference", "live_provider"] = "static_reference"
    is_bookable: bool = False
    price_available: bool = False
    supports_live_pricing: bool = False
    retrieved_at: Optional[datetime] = None


class StyleBudgetSuitability(BaseModel):
    """Deterministic compatibility evaluation for budget, style, pace, and transport."""

    status: Literal["aligned", "caution", "insufficient_data"]
    compatibility_score: Optional[int] = Field(default=None, ge=0, le=100)
    budget_suitability: str
    travel_style_summary: str
    pace_summary: str
    transport_summary: str
    dietary_and_accessibility_notes: List[str] = Field(default_factory=list)
    recommendations: List[str] = Field(default_factory=list)


class RecommendationResponse(BaseModel):
    """Structured personalized recommendations response with explanations and source metadata."""

    recommendation_id: str
    status: Literal["completed", "partial", "insufficient_data", "failed"]
    generated_at: datetime
    profile_id: Optional[str] = None
    active_destination: Optional[str] = None
    sufficiency: RecommendationSufficiency
    effective_context: EffectiveRecommendationContext
    destinations: List[DestinationRecommendation] = Field(default_factory=list)
    activities: List[ActivityRecommendation] = Field(default_factory=list)
    accommodations: List[AccommodationRecommendation] = Field(default_factory=list)
    suitability_assessment: StyleBudgetSuitability
    provider_sources: List[ProviderSourceMeta] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    insufficient_data_reasons: List[str] = Field(default_factory=list)

