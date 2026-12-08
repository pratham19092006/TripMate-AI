from datetime import date, datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, Field

from app.schemas.clarification import ClarificationSessionStatus
from app.schemas.modification import TripModificationHistoryEntry
from app.schemas.trip import CurrencyCode, TravelPlanResponse


class SavedTripSummary(BaseModel):
    """Compact credential-free summary card for a saved trip or trip lineage."""

    request_id: str
    original_request_id: str
    parent_request_id: Optional[str] = None
    profile_id: Optional[str] = None
    version: int = 1
    latest_version: int = 1
    versions_count: int = 1
    status: Literal["initialized", "completed", "completed_with_warnings", "failed"]
    source: str
    destination: str
    departure_date: date
    return_date: date
    trip_duration_days: int
    travelers: int
    total_budget: Optional[float] = None
    currency: CurrencyCode
    summary_text: str
    created_at: datetime
    updated_at: datetime
    has_modifications: bool = False


class ProfileTripHistoryResponse(BaseModel):
    """Profile-scoped list of saved trips."""

    profile_id: str
    trips: List[SavedTripSummary] = Field(default_factory=list)
    total_count: int = 0


class TripLineageResponse(BaseModel):
    """Complete trip record along with all linked versions and modification history."""

    original_request_id: str
    active_request_id: str
    profile_id: Optional[str] = None
    versions: List[TravelPlanResponse] = Field(default_factory=list)
    modification_history: List[TripModificationHistoryEntry] = Field(default_factory=list)
    total_versions: int = 0


class TripDeleteResponse(BaseModel):
    """Structured response returned when safely deleting a saved trip or lineage."""

    deleted: bool
    request_id: str
    deleted_request_ids: List[str] = Field(default_factory=list)
    profile_id: Optional[str] = None
    message: str


class ClarificationSessionSummary(BaseModel):
    """Compact summary of a persisted clarification session for continuity."""

    session_id: str
    profile_id: Optional[str] = None
    original_query: str
    status: ClarificationSessionStatus
    ready: bool
    destination: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    expires_at: datetime


class ProfileClarificationListResponse(BaseModel):
    """Profile-scoped list of saved clarification sessions."""

    profile_id: str
    sessions: List[ClarificationSessionSummary] = Field(default_factory=list)
    total_count: int = 0

