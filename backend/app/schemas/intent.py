import math
from datetime import date, datetime
from enum import Enum
from typing import Any, Dict, Generic, List, Literal, Optional, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.profile import validate_profile_id
from app.schemas.trip import (
    _PREFERENCE_LOOKUP,
    CurrencyCode,
    TransportPreference,
    TravelPlanRequest,
    TravelPreference,
)

T = TypeVar("T")

MIN_INTENT_QUERY_LENGTH = 3
MAX_INTENT_QUERY_LENGTH = 2000

_CURRENCY_SYMBOL_ALIASES: Dict[str, str] = {
    "₹": "INR",
    "rs": "INR",
    "rs.": "INR",
    "inr": "INR",
    "€": "EUR",
    "eur": "EUR",
    "£": "GBP",
    "gbp": "GBP",
    "usd": "USD",
    "aed": "AED",
}


class FieldExtractionStatus(str, Enum):
    """Extraction resolution state for an individual travel intent field."""

    EXTRACTED = "extracted"
    MISSING = "missing"
    UNSPECIFIED = "unspecified"
    UNRESOLVED = "unresolved"


class ExtractedField(BaseModel, Generic[T]):
    """Typed wrapper preserving value, resolution status, raw text, and confidence."""

    model_config = ConfigDict(extra="forbid")

    status: FieldExtractionStatus = Field(default=FieldExtractionStatus.MISSING)
    value: Optional[T] = None
    raw_text: Optional[str] = Field(default=None, max_length=240)
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    notes: Optional[str] = Field(default=None, max_length=320)

    @field_validator("raw_text", "notes", mode="before")
    @classmethod
    def clean_optional_text(cls, value: object) -> object:
        if isinstance(value, str):
            cleaned = " ".join(value.strip().split())
            return cleaned or None
        return value

    @model_validator(mode="after")
    def enforce_status_value_invariant(self) -> "ExtractedField[T]":
        if self.status == FieldExtractionStatus.EXTRACTED:
            if self.value is None:
                raise ValueError("Extracted field must include a non-null value.")
            if isinstance(self.value, str) and not self.value.strip():
                raise ValueError("Extracted string field cannot be empty.")
            if isinstance(self.value, list) and len(self.value) == 0:
                raise ValueError("Extracted list field cannot be empty.")
        elif self.value is not None:
            raise ValueError(
                f"Field with status '{self.status.value}' must have value=None."
            )
        return self


def _default_missing_field() -> ExtractedField[Any]:
    return ExtractedField(status=FieldExtractionStatus.MISSING)


def _default_unspecified_field() -> ExtractedField[Any]:
    return ExtractedField(status=FieldExtractionStatus.UNSPECIFIED)


def _clean_string_list_field(field: ExtractedField[List[str]]) -> ExtractedField[List[str]]:
    if field.status != FieldExtractionStatus.EXTRACTED or field.value is None:
        return field
    deduped: List[str] = []
    seen = set()
    for item in field.value:
        cleaned = " ".join(str(item).strip().split())
        if not cleaned:
            continue
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            deduped.append(cleaned)
    if not deduped:
        raise ValueError("Extracted string list field cannot contain only blank items.")
    return field.model_copy(update={"value": deduped})


class TravelIntent(BaseModel):
    """Structured travel intent aligned with TravelPlanRequest terminology."""

    model_config = ConfigDict(extra="forbid")

    source: ExtractedField[str] = Field(
        default_factory=_default_missing_field,
        description="Origin city or airport name/code.",
    )
    destination: ExtractedField[str] = Field(
        default_factory=_default_missing_field,
        description="Destination city or airport name/code.",
    )
    departure_date: ExtractedField[date] = Field(
        default_factory=_default_missing_field,
        description="Exact trip departure date (YYYY-MM-DD); unresolved for relative phrases.",
    )
    return_date: ExtractedField[date] = Field(
        default_factory=_default_missing_field,
        description="Exact trip return date (YYYY-MM-DD), if specified.",
    )
    trip_duration_days: ExtractedField[int] = Field(
        default_factory=_default_missing_field,
        description="Requested trip duration in days.",
    )
    travelers: ExtractedField[int] = Field(
        default_factory=_default_missing_field,
        description="Exact number of travelers (1-20); unresolved for vague group nouns.",
    )
    total_budget: ExtractedField[float] = Field(
        default_factory=_default_unspecified_field,
        description="Non-negative total trip budget.",
    )
    currency: ExtractedField[CurrencyCode] = Field(
        default_factory=_default_unspecified_field,
        description="Three-letter budget currency code matching CurrencyCode.",
    )
    transport_preference: ExtractedField[TransportPreference] = Field(
        default_factory=_default_unspecified_field,
        description="Preferred primary mode of travel (any, flight, train, bus).",
    )
    include_hotel_recommendations: ExtractedField[bool] = Field(
        default_factory=_default_unspecified_field,
        description="Whether hotel recommendations were explicitly requested or declined.",
    )
    travel_preferences: ExtractedField[List[TravelPreference]] = Field(
        default_factory=_default_unspecified_field,
        description="Canonical TravelPreference tags mapped from user interests.",
    )
    interests_and_activities: ExtractedField[List[str]] = Field(
        default_factory=_default_unspecified_field,
        description="Specific user-stated interests, sights, or activities.",
    )
    accommodation_preferences: ExtractedField[List[str]] = Field(
        default_factory=_default_unspecified_field,
        description="User-stated hotel/stay preferences (tier, style, area, amenities).",
    )
    constraints: ExtractedField[List[str]] = Field(
        default_factory=_default_unspecified_field,
        description="Additional constraints (e.g., direct flights only, accessibility, diet).",
    )

    @field_validator("currency", mode="before")
    @classmethod
    def normalize_currency_field(cls, raw: object) -> object:
        if isinstance(raw, dict) and isinstance(raw.get("value"), str):
            cleaned = raw["value"].strip().lower()
            mapped = _CURRENCY_SYMBOL_ALIASES.get(cleaned, raw["value"].strip().upper())
            return {**raw, "value": mapped}
        return raw

    @field_validator("transport_preference", mode="before")
    @classmethod
    def normalize_transport_field(cls, raw: object) -> object:
        if isinstance(raw, dict) and isinstance(raw.get("value"), str):
            return {**raw, "value": raw["value"].strip().lower()}
        return raw

    @field_validator("travel_preferences", mode="before")
    @classmethod
    def normalize_travel_preferences_field(cls, raw: object) -> object:
        if not isinstance(raw, dict) or not isinstance(raw.get("value"), list):
            return raw
        normalized: List[TravelPreference] = []
        seen = set()
        for item in raw["value"]:
            if isinstance(item, TravelPreference):
                pref = item
            elif isinstance(item, str):
                key = item.strip().lower()
                if key not in _PREFERENCE_LOOKUP:
                    allowed = ", ".join(p.value for p in TravelPreference)
                    raise ValueError(
                        f"Unsupported travel preference '{item}'. Choose from: {allowed}."
                    )
                pref = _PREFERENCE_LOOKUP[key]
            else:
                raise ValueError("Each travel preference must be a valid preference string.")
            if pref not in seen:
                seen.add(pref)
                normalized.append(pref)
        return {**raw, "value": normalized}

    @model_validator(mode="after")
    def validate_domain_bounds(self) -> "TravelIntent":
        if self.source.status == FieldExtractionStatus.EXTRACTED and self.source.value is not None:
            cleaned_src = " ".join(self.source.value.strip().split())
            if len(cleaned_src) < 2 or len(cleaned_src) > 120:
                raise ValueError("Extracted source must be between 2 and 120 characters.")
            self.source = self.source.model_copy(update={"value": cleaned_src})

        if (
            self.destination.status == FieldExtractionStatus.EXTRACTED
            and self.destination.value is not None
        ):
            cleaned_dst = " ".join(self.destination.value.strip().split())
            if len(cleaned_dst) < 2 or len(cleaned_dst) > 120:
                raise ValueError("Extracted destination must be between 2 and 120 characters.")
            self.destination = self.destination.model_copy(update={"value": cleaned_dst})

        if (
            self.source.status == FieldExtractionStatus.EXTRACTED
            and self.destination.status == FieldExtractionStatus.EXTRACTED
            and self.source.value is not None
            and self.destination.value is not None
            and self.source.value.lower() == self.destination.value.lower()
        ):
            raise ValueError("Destination must differ from source.")

        if (
            self.departure_date.status == FieldExtractionStatus.EXTRACTED
            and self.return_date.status == FieldExtractionStatus.EXTRACTED
            and self.departure_date.value is not None
            and self.return_date.value is not None
            and self.return_date.value < self.departure_date.value
        ):
            raise ValueError("Return date must not precede departure date.")

        if (
            self.trip_duration_days.status == FieldExtractionStatus.EXTRACTED
            and self.trip_duration_days.value is not None
        ):
            if not (1 <= self.trip_duration_days.value <= 365):
                raise ValueError("Trip duration must be between 1 and 365 days.")

        if self.travelers.status == FieldExtractionStatus.EXTRACTED and self.travelers.value is not None:
            if not (1 <= self.travelers.value <= 20):
                raise ValueError("Traveler count must be between 1 and 20.")

        if (
            self.total_budget.status == FieldExtractionStatus.EXTRACTED
            and self.total_budget.value is not None
        ):
            val = float(self.total_budget.value)
            if not math.isfinite(val) or val < 0 or val > 100_000_000:
                raise ValueError("Total budget must be a finite number between 0 and 100,000,000.")
            self.total_budget = self.total_budget.model_copy(update={"value": round(val, 2)})

        self.interests_and_activities = _clean_string_list_field(self.interests_and_activities)
        self.accommodation_preferences = _clean_string_list_field(self.accommodation_preferences)
        self.constraints = _clean_string_list_field(self.constraints)
        return self


class TravelIntentRequest(BaseModel):
    """Natural-language travel intent extraction request."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(
        ...,
        min_length=MIN_INTENT_QUERY_LENGTH,
        max_length=MAX_INTENT_QUERY_LENGTH,
        description="Free-text natural-language travel request.",
    )
    reference_date: Optional[date] = Field(
        default=None,
        description="Optional explicit reference date; relative dates without exact resolution remain unresolved.",
    )

    @field_validator("query", mode="before")
    @classmethod
    def validate_query_text(cls, value: object) -> object:
        if not isinstance(value, str):
            raise ValueError("Travel request text must be a string.")
        cleaned = " ".join(value.strip().split())
        if not cleaned:
            raise ValueError("Travel request text cannot be empty.")
        if len(cleaned) < MIN_INTENT_QUERY_LENGTH:
            raise ValueError(
                f"Travel request text must be at least {MIN_INTENT_QUERY_LENGTH} characters long."
            )
        if len(cleaned) > MAX_INTENT_QUERY_LENGTH:
            raise ValueError(
                f"Travel request text must not exceed {MAX_INTENT_QUERY_LENGTH} characters."
            )
        return cleaned


class IntentExtractionErrorDetail(BaseModel):
    """Secret-free structured error detail for intent extraction failures."""

    error_type: str
    category: Literal[
        "configuration",
        "unavailable",
        "timeout",
        "rate_limit",
        "invalid_json",
        "validation_error",
        "upstream_error",
        "internal_error",
    ]
    message: str
    retryable: bool = False


class TravelIntentResponse(BaseModel):
    """Structured API response from POST /api/trips/intent."""

    request_id: str
    status: Literal["extracted", "incomplete", "failed"]
    provider: str = "gemini"
    model_id: str
    fallback_used: bool = False
    created_at: datetime
    extracted_intent: Optional[TravelIntent] = None
    missing_required_fields: List[str] = Field(default_factory=list)
    unresolved_fields: List[str] = Field(default_factory=list)
    unspecified_fields: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    error: Optional[IntentExtractionErrorDetail] = None


DateResolutionStatus = Literal[
    "explicit",
    "resolved_from_reference",
    "derived_from_duration",
    "missing",
    "unresolved",
    "conflict",
]


class DateResolutionSummary(BaseModel):
    """Deterministic date-resolution outcome without LLM arithmetic."""

    reference_date: Optional[date] = None
    departure_date: Optional[date] = None
    departure_status: DateResolutionStatus = "missing"
    return_date: Optional[date] = None
    return_status: DateResolutionStatus = "missing"
    trip_duration_days: Optional[int] = None
    clarification_required: bool = False
    clarification_reason: Optional[str] = None


class PreservedIntentContext(BaseModel):
    """Extracted preferences and constraints preserved alongside TravelPlanRequest."""

    trip_duration_days: Optional[int] = None
    interests_and_activities: List[str] = Field(default_factory=list)
    accommodation_preferences: List[str] = Field(default_factory=list)
    constraints: List[str] = Field(default_factory=list)
    profile_id: Optional[str] = None
    profile_applied_fields: List[str] = Field(default_factory=list)
    dietary_preferences: List[str] = Field(default_factory=list)
    accessibility_preferences: List[str] = Field(default_factory=list)
    preferred_trip_pace: Optional[str] = None
    travel_style: Optional[str] = None


class TravelIntentPreviewRequest(BaseModel):
    """Input payload for POST /api/trips/intent/preview."""

    model_config = ConfigDict(extra="forbid")

    intent: TravelIntent
    reference_date: Optional[date] = Field(
        default=None,
        description="Optional explicit reference date for deterministic date resolution.",
    )
    profile_id: Optional[str] = Field(
        default=None,
        description="Optional saved travel profile ID used strictly as non-overriding context.",
    )

    @field_validator("profile_id", mode="before")
    @classmethod
    def check_optional_profile_id(cls, value: object) -> Optional[str]:
        if value is None:
            return None
        if isinstance(value, str) and not value.strip():
            return None
        if not isinstance(value, str):
            raise ValueError("Profile ID must be a string.")
        return validate_profile_id(value)

    @model_validator(mode="before")
    @classmethod
    def normalize_preview_input(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value

        if "intent" in value:
            return value

        if "extracted_intent" in value:
            extracted = value.get("extracted_intent")
            if extracted is None:
                raise ValueError(
                    "Cannot preview travel request from a failed or empty extraction (extracted_intent is null)."
                )
            return {
                "intent": extracted,
                "reference_date": value.get("reference_date"),
                "profile_id": value.get("profile_id"),
            }

        intent_keys = set(TravelIntent.model_fields.keys())
        provided_intent_keys = [k for k in value.keys() if k in intent_keys]
        unknown_keys = [
            k
            for k in value.keys()
            if k not in intent_keys and k not in ("reference_date", "profile_id")
        ]
        if provided_intent_keys and not unknown_keys:
            return {
                "intent": {k: value[k] for k in provided_intent_keys},
                "reference_date": value.get("reference_date"),
                "profile_id": value.get("profile_id"),
            }

        return value


class TravelIntentPreviewResponse(BaseModel):
    """Structured TravelPlanRequest preview and readiness response."""

    request_id: str
    status: Literal["ready", "incomplete", "validation_error"]
    ready: bool
    created_at: datetime
    travel_request: Optional[TravelPlanRequest] = None
    mapped_fields: Dict[str, Any] = Field(default_factory=dict)
    preserved_context: PreservedIntentContext = Field(default_factory=PreservedIntentContext)
    date_resolution: DateResolutionSummary = Field(default_factory=DateResolutionSummary)
    missing_required_fields: List[str] = Field(default_factory=list)
    unresolved_fields: List[str] = Field(default_factory=list)
    unspecified_fields: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    clarification_requirements: List[str] = Field(default_factory=list)
    validation_errors: Dict[str, str] = Field(default_factory=dict)

