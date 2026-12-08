from datetime import date, datetime
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.intent import (
    MAX_INTENT_QUERY_LENGTH,
    MIN_INTENT_QUERY_LENGTH,
    DateResolutionSummary,
    PreservedIntentContext,
    TravelIntent,
)
from app.schemas.profile import validate_profile_id
from app.schemas.trip import TravelPlanRequest

ClarificationSessionStatus = Literal["collecting", "ready", "expired"]


class ClarificationTurn(BaseModel):
    """Typed conversation turn inside a multi-turn clarification session."""

    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str
    target_field: Optional[str] = None
    timestamp: datetime


class ClarificationQuestion(BaseModel):
    """Focused single-field clarification prompt."""

    model_config = ConfigDict(extra="forbid")

    target_field: str
    question: str
    reason: Literal["missing", "unresolved", "conflict"]


class ClarificationStartRequest(BaseModel):
    """Request payload for POST /api/trips/clarification."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(
        ...,
        min_length=MIN_INTENT_QUERY_LENGTH,
        max_length=MAX_INTENT_QUERY_LENGTH,
        description="Initial natural-language travel request.",
    )
    reference_date: Optional[date] = Field(
        default=None,
        description="Optional explicit reference date for unambiguous relative date calculation.",
    )
    profile_id: Optional[str] = Field(
        default=None,
        description="Optional saved user travel profile ID for non-overriding preference context.",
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

    @field_validator("query", mode="before")
    @classmethod
    def validate_initial_query(cls, value: object) -> object:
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


class ClarificationReplyRequest(BaseModel):
    """Request payload for POST /api/trips/clarification/{session_id}/reply."""

    model_config = ConfigDict(extra="forbid")

    answer: str = Field(
        ...,
        min_length=1,
        max_length=MAX_INTENT_QUERY_LENGTH,
        description="User's follow-up clarification answer or modification.",
    )
    reference_date: Optional[date] = Field(
        default=None,
        description="Optional explicit reference date override for temporal resolution.",
    )

    @field_validator("answer", mode="before")
    @classmethod
    def validate_reply_answer(cls, value: object) -> object:
        if not isinstance(value, str):
            raise ValueError("Clarification answer must be a string.")
        cleaned = " ".join(value.strip().split())
        if not cleaned:
            raise ValueError("Clarification answer cannot be empty.")
        if len(cleaned) > MAX_INTENT_QUERY_LENGTH:
            raise ValueError(
                f"Clarification answer must not exceed {MAX_INTENT_QUERY_LENGTH} characters."
            )
        return cleaned


class ClarificationSession(BaseModel):
    """Credential-free persisted state for multi-turn clarification."""

    model_config = ConfigDict(extra="forbid")

    session_id: str
    original_query: str
    accumulated_intent: TravelIntent
    conversation_history: List[ClarificationTurn] = Field(default_factory=list)
    current_question: Optional[ClarificationQuestion] = None
    missing_required_fields: List[str] = Field(default_factory=list)
    unresolved_fields: List[str] = Field(default_factory=list)
    unspecified_fields: List[str] = Field(default_factory=list)
    status: ClarificationSessionStatus = "collecting"
    ready: bool = False
    created_at: datetime
    updated_at: datetime
    expires_at: datetime
    reference_date: Optional[date] = None
    profile_id: Optional[str] = None
    provider: str = "gemini"
    model_id: str
    fallback_used: bool = False
    travel_request: Optional[TravelPlanRequest] = None
    preserved_context: PreservedIntentContext = Field(default_factory=PreservedIntentContext)
    date_resolution: DateResolutionSummary = Field(default_factory=DateResolutionSummary)
    warnings: List[str] = Field(default_factory=list)
    validation_errors: Dict[str, str] = Field(default_factory=dict)


class ClarificationSessionResponse(BaseModel):
    """API response returned across clarification create, reply, and retrieve routes."""

    session_id: str
    status: ClarificationSessionStatus
    provider: str = "gemini"
    model_id: str
    fallback_used: bool = False
    original_query: str
    accumulated_intent: TravelIntent
    conversation_history: List[ClarificationTurn] = Field(default_factory=list)
    current_question: Optional[ClarificationQuestion] = None
    missing_required_fields: List[str] = Field(default_factory=list)
    unresolved_fields: List[str] = Field(default_factory=list)
    unspecified_fields: List[str] = Field(default_factory=list)
    ready: bool
    travel_request: Optional[TravelPlanRequest] = None
    preserved_context: PreservedIntentContext = Field(default_factory=PreservedIntentContext)
    date_resolution: DateResolutionSummary = Field(default_factory=DateResolutionSummary)
    warnings: List[str] = Field(default_factory=list)
    validation_errors: Dict[str, str] = Field(default_factory=dict)
    reference_date: Optional[date] = None
    profile_id: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    expires_at: datetime

