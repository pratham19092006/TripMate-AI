import math
from datetime import date, datetime
from enum import Enum
from typing import Any, Dict, Generic, List, Optional, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.clarification import ClarificationQuestion
from app.schemas.intent import (
    _CURRENCY_SYMBOL_ALIASES,
    MAX_INTENT_QUERY_LENGTH,
    MIN_INTENT_QUERY_LENGTH,
    PreservedIntentContext,
)
from app.schemas.trip import (
    _PREFERENCE_LOOKUP,
    CurrencyCode,
    TransportPreference,
    TravelPlanRequest,
    TravelPlanResponse,
    TravelPreference,
)

T = TypeVar("T")


class TripModificationFieldStatus(str, Enum):
    """Per-field modification extraction status."""

    CHANGED = "changed"
    UNCHANGED = "unchanged"
    UNRESOLVED = "unresolved"
    CONFLICTING = "conflicting"


class TripModificationStatus(str, Enum):
    """Overall status for modification preview and execution responses."""

    READY = "ready"
    NEEDS_CLARIFICATION = "needs_clarification"
    CONFLICT = "conflict"
    COMPLETED = "completed"
    COMPLETED_WITH_WARNINGS = "completed_with_warnings"
    FAILED = "failed"


class TripModificationField(BaseModel, Generic[T]):
    """Typed wrapper distinguishing changed, unchanged, unresolved, and conflicting fields."""

    model_config = ConfigDict(extra="forbid")

    status: TripModificationFieldStatus = Field(
        default=TripModificationFieldStatus.UNCHANGED
    )
    value: Optional[T] = None
    raw_text: Optional[str] = Field(default=None, max_length=240)
    notes: Optional[str] = Field(default=None, max_length=320)

    @field_validator("raw_text", "notes", mode="before")
    @classmethod
    def clean_optional_text(cls, value: object) -> object:
        if isinstance(value, str):
            cleaned = " ".join(value.strip().split())
            return cleaned or None
        return value

    @model_validator(mode="after")
    def enforce_status_value_invariant(self) -> "TripModificationField[T]":
        if self.status == TripModificationFieldStatus.CHANGED:
            if self.value is None:
                raise ValueError("Changed modification field must include a non-null value.")
            if isinstance(self.value, str) and not self.value.strip():
                raise ValueError("Changed string field cannot be empty.")
            if isinstance(self.value, list) and len(self.value) == 0:
                raise ValueError("Changed list field cannot be empty.")
        elif self.value is not None:
            raise ValueError(
                f"Modification field with status '{self.status.value}' must have value=None."
            )
        return self


def _default_unchanged() -> TripModificationField[Any]:
    return TripModificationField(status=TripModificationFieldStatus.UNCHANGED)


def _clean_string_list_mod(
    field: TripModificationField[List[str]],
) -> TripModificationField[List[str]]:
    if field.status != TripModificationFieldStatus.CHANGED or field.value is None:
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
        raise ValueError("Changed list field cannot contain only blank items.")
    return field.model_copy(update={"value": deduped})


class TripModification(BaseModel):
    """Structured modification delta extracted from natural-language instructions."""

    model_config = ConfigDict(extra="forbid")

    source: TripModificationField[str] = Field(default_factory=_default_unchanged)
    destination: TripModificationField[str] = Field(default_factory=_default_unchanged)
    departure_date: TripModificationField[date] = Field(default_factory=_default_unchanged)
    return_date: TripModificationField[date] = Field(default_factory=_default_unchanged)
    trip_duration_days: TripModificationField[int] = Field(default_factory=_default_unchanged)
    duration_delta_days: TripModificationField[int] = Field(default_factory=_default_unchanged)
    travelers: TripModificationField[int] = Field(default_factory=_default_unchanged)
    total_budget: TripModificationField[float] = Field(default_factory=_default_unchanged)
    currency: TripModificationField[CurrencyCode] = Field(default_factory=_default_unchanged)
    transport_preference: TripModificationField[TransportPreference] = Field(
        default_factory=_default_unchanged
    )
    include_hotel_recommendations: TripModificationField[bool] = Field(
        default_factory=_default_unchanged
    )
    travel_preferences: TripModificationField[List[TravelPreference]] = Field(
        default_factory=_default_unchanged
    )
    interests_and_activities: TripModificationField[List[str]] = Field(
        default_factory=_default_unchanged
    )
    accommodation_preferences: TripModificationField[List[str]] = Field(
        default_factory=_default_unchanged
    )
    constraints: TripModificationField[List[str]] = Field(default_factory=_default_unchanged)
    budget_optimization_requested: bool = Field(
        default=False,
        description="True when user asks to make the trip cheaper without providing a specific budget.",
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
    def validate_bounds(self) -> "TripModification":
        if (
            self.source.status == TripModificationFieldStatus.CHANGED
            and self.source.value is not None
        ):
            cleaned_src = " ".join(self.source.value.strip().split())
            if len(cleaned_src) < 2 or len(cleaned_src) > 120:
                raise ValueError("Modified source must be between 2 and 120 characters.")
            self.source = self.source.model_copy(update={"value": cleaned_src})

        if (
            self.destination.status == TripModificationFieldStatus.CHANGED
            and self.destination.value is not None
        ):
            cleaned_dst = " ".join(self.destination.value.strip().split())
            if len(cleaned_dst) < 2 or len(cleaned_dst) > 120:
                raise ValueError("Modified destination must be between 2 and 120 characters.")
            self.destination = self.destination.model_copy(update={"value": cleaned_dst})

        if (
            self.trip_duration_days.status == TripModificationFieldStatus.CHANGED
            and self.trip_duration_days.value is not None
            and not (1 <= self.trip_duration_days.value <= 365)
        ):
            raise ValueError("Modified trip duration must be between 1 and 365 days.")

        if (
            self.duration_delta_days.status == TripModificationFieldStatus.CHANGED
            and self.duration_delta_days.value is not None
            and not (-364 <= self.duration_delta_days.value <= 364)
        ):
            raise ValueError("Duration delta must be between -364 and 364 days.")

        if (
            self.travelers.status == TripModificationFieldStatus.CHANGED
            and self.travelers.value is not None
            and not (1 <= self.travelers.value <= 20)
        ):
            raise ValueError("Modified traveler count must be between 1 and 20.")

        if (
            self.total_budget.status == TripModificationFieldStatus.CHANGED
            and self.total_budget.value is not None
        ):
            val = float(self.total_budget.value)
            if not math.isfinite(val) or val < 0 or val > 100_000_000:
                raise ValueError(
                    "Modified total budget must be a finite number between 0 and 100,000,000."
                )
            self.total_budget = self.total_budget.model_copy(update={"value": round(val, 2)})

        self.interests_and_activities = _clean_string_list_mod(self.interests_and_activities)
        self.accommodation_preferences = _clean_string_list_mod(self.accommodation_preferences)
        self.constraints = _clean_string_list_mod(self.constraints)
        return self


class TripModificationRequest(BaseModel):
    """Natural-language request to preview modifications to an existing trip plan."""

    model_config = ConfigDict(extra="forbid")

    request_id: Optional[str] = Field(
        default=None,
        description="Optional trip request_id (validated against path parameter if provided).",
    )
    message: str = Field(
        ...,
        min_length=MIN_INTENT_QUERY_LENGTH,
        max_length=MAX_INTENT_QUERY_LENGTH,
        description="Natural-language modification instruction.",
    )
    session_id: Optional[str] = Field(
        default=None,
        description="Optional clarification/chat session identifier.",
    )
    reference_date: Optional[date] = Field(
        default=None,
        description="Optional explicit reference date for relative date calculation.",
    )

    @field_validator("message", mode="before")
    @classmethod
    def validate_message_text(cls, value: object) -> object:
        if not isinstance(value, str):
            raise ValueError("Modification message must be a string.")
        cleaned = " ".join(value.strip().split())
        if not cleaned:
            raise ValueError("Modification message cannot be empty.")
        if len(cleaned) < MIN_INTENT_QUERY_LENGTH:
            raise ValueError(
                f"Modification message must be at least {MIN_INTENT_QUERY_LENGTH} characters long."
            )
        if len(cleaned) > MAX_INTENT_QUERY_LENGTH:
            raise ValueError(
                f"Modification message must not exceed {MAX_INTENT_QUERY_LENGTH} characters."
            )
        return cleaned


class TripModificationExecuteRequest(BaseModel):
    """Confirmation or direct modification payload for POST /api/trips/{request_id}/modify."""

    model_config = ConfigDict(extra="forbid")

    confirmed: bool = Field(default=True)
    modified_request: Optional[TravelPlanRequest] = None
    message: Optional[str] = Field(
        default=None,
        min_length=MIN_INTENT_QUERY_LENGTH,
        max_length=MAX_INTENT_QUERY_LENGTH,
    )
    modification: Optional[TripModification] = None
    changed_fields: List[str] = Field(default_factory=list)
    session_id: Optional[str] = None
    reference_date: Optional[date] = None

    @field_validator("message", mode="before")
    @classmethod
    def clean_optional_message(cls, value: object) -> object:
        if isinstance(value, str):
            cleaned = " ".join(value.strip().split())
            if not cleaned:
                raise ValueError("Modification message cannot be empty.")
            return cleaned
        return value

    @model_validator(mode="after")
    def validate_payload_presence(self) -> "TripModificationExecuteRequest":
        if not self.confirmed:
            raise ValueError("Modification execution requires confirmed=true.")
        if (
            self.modified_request is None
            and self.message is None
            and self.modification is None
        ):
            raise ValueError(
                "Provide modified_request (validated preview), modification, or message to execute modification."
            )
        return self


class ModificationChangeEntry(BaseModel):
    """Audit record of a single modified field."""

    field: str
    previous_value: Any = None
    new_value: Any = None


class TripModificationHistoryEntry(BaseModel):
    """Timestamped history entry tracking original-to-modified trip lineage."""

    modification_id: str
    timestamp: datetime
    original_request_id: str
    parent_request_id: str
    resulting_request_id: Optional[str] = None
    version: int
    status: TripModificationStatus
    message: str
    changed_fields: List[str] = Field(default_factory=list)
    changes: List[ModificationChangeEntry] = Field(default_factory=list)
    summary: str = ""


class TripModificationResponse(BaseModel):
    """Structured response for trip modification preview and execution endpoints."""

    modification_id: str
    original_request_id: str
    parent_request_id: str
    resulting_request_id: Optional[str] = None
    version: int
    status: TripModificationStatus
    ready_to_execute: bool
    original_request: TravelPlanRequest
    modification: TripModification
    changed_fields: List[str] = Field(default_factory=list)
    changes: List[ModificationChangeEntry] = Field(default_factory=list)
    unchanged_fields: List[str] = Field(default_factory=list)
    unresolved_instructions: List[str] = Field(default_factory=list)
    conflicting_instructions: List[str] = Field(default_factory=list)
    clarification_question: Optional[ClarificationQuestion] = None
    clarification_requirements: List[str] = Field(default_factory=list)
    updated_request_preview: Optional[TravelPlanRequest] = None
    updated_plan: Optional[TravelPlanResponse] = None
    preserved_context: PreservedIntentContext = Field(default_factory=PreservedIntentContext)
    warnings: List[str] = Field(default_factory=list)
    validation_errors: Dict[str, str] = Field(default_factory=dict)
    modification_history: List[TripModificationHistoryEntry] = Field(default_factory=list)
    session_id: Optional[str] = None
    created_at: datetime

