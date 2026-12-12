from datetime import date, datetime
from enum import Enum
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from app.agents.models import AgentErrorRecord, AgentExecutionRecord
from app.graph.state import FinalTripResponse


class CurrencyCode(str, Enum):
    """Supported budget currencies."""

    INR = "INR"
    USD = "USD"
    EUR = "EUR"
    GBP = "GBP"
    AED = "AED"


class TransportPreference(str, Enum):
    """Supported transport preference choices."""

    ANY = "any"
    FLIGHT = "flight"
    TRAIN = "train"
    BUS = "bus"


class TravelPreference(str, Enum):
    """Supported travel preference categories."""

    ADVENTURE = "Adventure"
    RELAXATION = "Relaxation"
    SIGHTSEEING = "Sightseeing"
    BEACHES = "Beaches"
    HERITAGE = "Heritage & Culture"
    LOCAL_FOOD = "Local Food"
    NATURE = "Nature & Wildlife"
    NIGHTLIFE = "Nightlife"
    SHOPPING = "Shopping"
    FAMILY = "Family Friendly"


_PREFERENCE_LOOKUP = {pref.value.lower(): pref for pref in TravelPreference}
_PREFERENCE_LOOKUP.update({pref.name.lower(): pref for pref in TravelPreference})


class TravelPlanRequest(BaseModel):
    """Validated Phase 1 travel planning request payload."""

    source: str = Field(
        ...,
        min_length=2,
        max_length=120,
        description="Origin city or airport name/code.",
    )
    destination: str = Field(
        ...,
        min_length=2,
        max_length=120,
        description="Destination city or airport name/code.",
    )
    departure_date: date = Field(..., description="Trip departure date (YYYY-MM-DD).")
    return_date: date = Field(..., description="Trip return date (YYYY-MM-DD).")
    travelers: int = Field(..., ge=1, le=20, description="Number of travelers (1-20).")
    total_budget: Optional[float] = Field(
        default=None,
        ge=0,
        le=100_000_000,
        description="Optional non-negative total trip budget.",
    )
    currency: CurrencyCode = Field(
        default=CurrencyCode.INR,
        description="Three-letter budget currency code.",
    )
    travel_preferences: List[TravelPreference] = Field(
        default_factory=list,
        description="Optional travel preferences; defaults to destination-based highlights when empty.",
    )
    transport_preference: TransportPreference = Field(
        default=TransportPreference.ANY,
        description="Preferred primary mode of travel.",
    )
    include_hotel_recommendations: bool = Field(
        default=True,
        description="Whether to include hotel recommendations in the plan.",
    )
    must_visit_places: List[str] = Field(
        default_factory=list,
        max_length=20,
        description="Optional list of user-requested famous or must-visit places to include in the itinerary.",
    )

    @field_validator("must_visit_places", mode="before")
    @classmethod
    def _clean_must_visit_places(cls, value: object) -> List[str]:
        if value is None:
            return []
        if isinstance(value, str):
            raw_items = [part.strip() for part in value.split(",")]
        elif isinstance(value, (list, tuple, set)):
            raw_items = [str(item).strip() for item in value if item is not None]
        else:
            return []
        seen: set[str] = set()
        cleaned: List[str] = []
        for item in raw_items:
            if not item:
                continue
            key = item.lower()
            if key in seen:
                continue
            seen.add(key)
            cleaned.append(item[:120])
            if len(cleaned) >= 20:
                break
        return cleaned

    @field_validator("source", "destination", mode="before")
    @classmethod
    def strip_location_text(cls, value: object) -> object:
        if isinstance(value, str):
            cleaned = " ".join(value.strip().split())
            if len(cleaned) < 2:
                raise ValueError("Location must contain at least 2 non-space characters.")
            return cleaned
        return value

    @field_validator("currency", mode="before")
    @classmethod
    def normalize_currency(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @field_validator("transport_preference", mode="before")
    @classmethod
    def normalize_transport(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("travel_preferences", mode="before")
    @classmethod
    def normalize_preferences(cls, value: object) -> object:
        if value is None:
            return []
        if not isinstance(value, list):
            return value
        normalized: List[TravelPreference] = []
        seen = set()
        for item in value:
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
        return normalized

    @field_validator("departure_date")
    @classmethod
    def validate_departure_not_past(cls, value: date) -> date:
        if value < date.today():
            raise ValueError("Departure date cannot be in the past.")
        return value

    @field_validator("total_budget")
    @classmethod
    def round_budget(cls, value: Optional[float]) -> Optional[float]:
        if value is None:
            return None
        return round(float(value), 2)

    @model_validator(mode="after")
    def validate_cross_field_rules(self) -> "TravelPlanRequest":
        if self.return_date < self.departure_date:
            raise ValueError("Return date must not precede departure date.")
        if self.source.lower() == self.destination.lower():
            raise ValueError("Destination must be different from the source city or airport.")
        return self


class WorkflowStepStatus(BaseModel):
    """Status item representing an agent/pipeline stage."""

    id: str
    label: str
    status: Literal["completed", "pending", "skipped", "failed"]


class TravelPlanResponse(BaseModel):
    """Structured response returned after LangGraph trip-planning execution."""

    request_id: str
    profile_id: Optional[str] = None
    status: Literal["initialized", "completed", "completed_with_warnings", "failed"]
    phase: str
    message: str
    created_at: datetime
    trip_duration_days: int
    normalized_request: TravelPlanRequest
    next_route: str
    workflow_steps: List[WorkflowStepStatus]
    final_response: Optional[FinalTripResponse] = None
    warnings: List[str] = Field(default_factory=list)
    workflow_errors: List[AgentErrorRecord] = Field(default_factory=list)
    agent_statuses: Dict[str, AgentExecutionRecord] = Field(default_factory=dict)


class TravelFormOptionsResponse(BaseModel):
    """Metadata options used to populate form controls."""

    currencies: List[str]
    travel_preferences: List[str]
    transport_preferences: List[dict[str, str]]

