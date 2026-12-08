import math
import re
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.trip import (
    _PREFERENCE_LOOKUP,
    CurrencyCode,
    TransportPreference,
    TravelPreference,
)

_PROFILE_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{1,63}$")

MAX_PROFILE_LIST_ITEMS = 25
MAX_PROFILE_ITEM_LENGTH = 100
MAX_ACCOMMODATION_NOTES_LENGTH = 300
MAX_PROFILE_BUDGET = 100_000_000.0


class TripPace(str, Enum):
    """Preferred daily trip pacing."""

    RELAXED = "relaxed"
    BALANCED = "balanced"
    PACKED = "packed"


class TravelStyle(str, Enum):
    """High-level user travel style."""

    BUDGET = "budget"
    MID_RANGE = "mid_range"
    LUXURY = "luxury"
    BACKPACKING = "backpacking"
    FAMILY = "family"
    SOLO = "solo"


def validate_profile_id(value: str) -> str:
    """Validate and normalize a travel profile identifier."""
    if not isinstance(value, str):
        raise ValueError("Profile ID must be a string.")
    cleaned = value.strip()
    if not _PROFILE_ID_RE.match(cleaned):
        raise ValueError(
            "Profile ID must be 2-64 characters starting with a letter or digit "
            "(letters, digits, '-' and '_' allowed)."
        )
    return cleaned


def _clean_unique_text_list(
    value: object,
    *,
    field_label: str,
    min_item_length: int = 2,
    max_item_length: int = MAX_PROFILE_ITEM_LENGTH,
    max_items: int = MAX_PROFILE_LIST_ITEMS,
) -> List[str]:
    if not isinstance(value, list):
        raise ValueError(f"{field_label} must be a list of strings.")
    if len(value) > max_items:
        raise ValueError(f"{field_label} cannot contain more than {max_items} items.")

    cleaned_items: List[str] = []
    seen = set()
    for raw in value:
        if not isinstance(raw, str):
            raise ValueError(f"Each item in {field_label} must be a string.")
        cleaned = " ".join(raw.strip().split())
        if len(cleaned) < min_item_length:
            raise ValueError(
                f"Each entry in {field_label} must contain at least {min_item_length} characters."
            )
        if len(cleaned) > max_item_length:
            raise ValueError(
                f"Each entry in {field_label} must not exceed {max_item_length} characters."
            )
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            cleaned_items.append(cleaned)
    return cleaned_items


def _normalize_travel_preferences_list(value: object) -> object:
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
            raise ValueError("Each travel type must be a valid preference string.")
        if pref not in seen:
            seen.add(pref)
            normalized.append(pref)
    return normalized


def _normalize_transport_modes_list(value: object) -> object:
    if not isinstance(value, list):
        return value
    normalized: List[TransportPreference] = []
    seen = set()
    for item in value:
        if isinstance(item, TransportPreference):
            mode = item
        elif isinstance(item, str):
            mode = TransportPreference(item.strip().lower())
        else:
            raise ValueError("Each transport mode must be a valid transport string.")
        if mode not in seen:
            seen.add(mode)
            normalized.append(mode)
    return normalized


def _normalize_optional_enum_str(value: object, *, uppercase: bool = False) -> object:
    if isinstance(value, str):
        cleaned = " ".join(value.strip().split())
        if not cleaned:
            return None
        if uppercase:
            return cleaned.upper()
        return cleaned.lower().replace("-", "_").replace(" ", "_")
    return value


def _normalize_optional_text(value: object) -> object:
    if isinstance(value, str):
        cleaned = " ".join(value.strip().split())
        return cleaned or None
    return value


class BudgetRange(BaseModel):
    """Preferred budget bounds for travel planning without replacing per-trip budgets."""

    model_config = ConfigDict(extra="forbid")

    min_amount: Optional[float] = Field(
        default=None,
        ge=0,
        le=MAX_PROFILE_BUDGET,
        description="Optional minimum preferred trip budget.",
    )
    max_amount: Optional[float] = Field(
        default=None,
        ge=0,
        le=MAX_PROFILE_BUDGET,
        description="Optional maximum preferred trip budget.",
    )

    @field_validator("min_amount", "max_amount")
    @classmethod
    def validate_finite_rounded(cls, value: Optional[float]) -> Optional[float]:
        if value is None:
            return None
        numeric = float(value)
        if not math.isfinite(numeric):
            raise ValueError("Budget range values must be finite numbers.")
        return round(numeric, 2)

    @model_validator(mode="after")
    def validate_bounds(self) -> "BudgetRange":
        if (
            self.min_amount is not None
            and self.max_amount is not None
            and self.max_amount < self.min_amount
        ):
            raise ValueError(
                "Maximum budget must be greater than or equal to minimum budget."
            )
        return self


class AccommodationPreferences(BaseModel):
    """Saved accommodation style and optional hotel-inclusion default."""

    model_config = ConfigDict(extra="forbid")

    preferred_types: List[str] = Field(default_factory=list)
    preferred_amenities: List[str] = Field(default_factory=list)
    include_hotel_recommendations: Optional[bool] = Field(
        default=None,
        description="Optional explicit preference for including hotel recommendations.",
    )
    notes: Optional[str] = Field(default=None, max_length=MAX_ACCOMMODATION_NOTES_LENGTH)

    @field_validator("preferred_types", mode="before")
    @classmethod
    def clean_types(cls, value: object) -> List[str]:
        if value is None:
            return []
        return _clean_unique_text_list(value, field_label="preferred_types")

    @field_validator("preferred_amenities", mode="before")
    @classmethod
    def clean_amenities(cls, value: object) -> List[str]:
        if value is None:
            return []
        return _clean_unique_text_list(value, field_label="preferred_amenities")

    @field_validator("notes", mode="before")
    @classmethod
    def clean_notes(cls, value: object) -> object:
        return _normalize_optional_text(value)


class AccommodationPreferencesPatch(BaseModel):
    """Partial update schema preserving untouched accommodation subfields."""

    model_config = ConfigDict(extra="forbid")

    preferred_types: Optional[List[str]] = None
    preferred_amenities: Optional[List[str]] = None
    include_hotel_recommendations: Optional[bool] = None
    notes: Optional[str] = Field(default=None, max_length=MAX_ACCOMMODATION_NOTES_LENGTH)

    @field_validator("preferred_types", mode="before")
    @classmethod
    def clean_types(cls, value: object) -> Optional[List[str]]:
        if value is None:
            return None
        return _clean_unique_text_list(value, field_label="preferred_types")

    @field_validator("preferred_amenities", mode="before")
    @classmethod
    def clean_amenities(cls, value: object) -> Optional[List[str]]:
        if value is None:
            return None
        return _clean_unique_text_list(value, field_label="preferred_amenities")

    @field_validator("notes", mode="before")
    @classmethod
    def clean_notes(cls, value: object) -> object:
        return _normalize_optional_text(value)


class UserTravelProfile(BaseModel):
    """Persistent structured user travel preferences complementary to TravelPlanRequest."""

    model_config = ConfigDict(extra="forbid")

    profile_id: str
    display_name: Optional[str] = Field(default=None, max_length=80)
    preferred_travel_types: List[TravelPreference] = Field(default_factory=list)
    preferred_destinations: List[str] = Field(default_factory=list)
    budget_range: Optional[BudgetRange] = None
    preferred_currency: Optional[CurrencyCode] = None
    preferred_transport_modes: List[TransportPreference] = Field(default_factory=list)
    accommodation_preferences: AccommodationPreferences = Field(
        default_factory=AccommodationPreferences
    )
    interests_and_activities: List[str] = Field(default_factory=list)
    dietary_preferences: List[str] = Field(default_factory=list)
    accessibility_preferences: List[str] = Field(default_factory=list)
    preferred_trip_pace: Optional[TripPace] = None
    travel_style: Optional[TravelStyle] = None
    created_at: datetime
    updated_at: datetime
    version: int = Field(default=1, ge=1)

    @field_validator("profile_id", mode="before")
    @classmethod
    def check_profile_id(cls, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("Profile ID must be a string.")
        return validate_profile_id(value)

    @field_validator("display_name", mode="before")
    @classmethod
    def clean_display_name(cls, value: object) -> object:
        cleaned = _normalize_optional_text(value)
        if isinstance(cleaned, str) and len(cleaned) < 2:
            raise ValueError("Display name must contain at least 2 characters.")
        return cleaned

    @field_validator("preferred_travel_types", mode="before")
    @classmethod
    def normalize_travel_types(cls, value: object) -> object:
        if value is None:
            return []
        return _normalize_travel_preferences_list(value)

    @field_validator("preferred_destinations", mode="before")
    @classmethod
    def clean_destinations(cls, value: object) -> List[str]:
        if value is None:
            return []
        return _clean_unique_text_list(value, field_label="preferred_destinations", max_item_length=120)

    @field_validator("preferred_currency", mode="before")
    @classmethod
    def normalize_currency(cls, value: object) -> object:
        return _normalize_optional_enum_str(value, uppercase=True)

    @field_validator("preferred_transport_modes", mode="before")
    @classmethod
    def normalize_transport_modes(cls, value: object) -> object:
        if value is None:
            return []
        return _normalize_transport_modes_list(value)

    @field_validator("interests_and_activities", mode="before")
    @classmethod
    def clean_interests(cls, value: object) -> List[str]:
        if value is None:
            return []
        return _clean_unique_text_list(value, field_label="interests_and_activities")

    @field_validator("dietary_preferences", mode="before")
    @classmethod
    def clean_dietary(cls, value: object) -> List[str]:
        if value is None:
            return []
        return _clean_unique_text_list(value, field_label="dietary_preferences")

    @field_validator("accessibility_preferences", mode="before")
    @classmethod
    def clean_accessibility(cls, value: object) -> List[str]:
        if value is None:
            return []
        return _clean_unique_text_list(value, field_label="accessibility_preferences")

    @field_validator("preferred_trip_pace", "travel_style", mode="before")
    @classmethod
    def normalize_pace_and_style(cls, value: object) -> object:
        return _normalize_optional_enum_str(value, uppercase=False)

    @model_validator(mode="after")
    def normalize_empty_budget_range(self) -> "UserTravelProfile":
        if (
            self.budget_range is not None
            and self.budget_range.min_amount is None
            and self.budget_range.max_amount is None
        ):
            self.budget_range = None
        return self


class TravelProfileCreateRequest(BaseModel):
    """Payload for POST /api/profiles to create or initialize a user travel profile."""

    model_config = ConfigDict(extra="forbid")

    profile_id: Optional[str] = None
    display_name: Optional[str] = Field(default=None, max_length=80)
    preferred_travel_types: List[TravelPreference] = Field(default_factory=list)
    preferred_destinations: List[str] = Field(default_factory=list)
    budget_range: Optional[BudgetRange] = None
    preferred_currency: Optional[CurrencyCode] = None
    preferred_transport_modes: List[TransportPreference] = Field(default_factory=list)
    accommodation_preferences: AccommodationPreferences = Field(
        default_factory=AccommodationPreferences
    )
    interests_and_activities: List[str] = Field(default_factory=list)
    dietary_preferences: List[str] = Field(default_factory=list)
    accessibility_preferences: List[str] = Field(default_factory=list)
    preferred_trip_pace: Optional[TripPace] = None
    travel_style: Optional[TravelStyle] = None

    @field_validator("profile_id", mode="before")
    @classmethod
    def validate_optional_profile_id(cls, value: object) -> Optional[str]:
        if value is None:
            return None
        if isinstance(value, str) and not value.strip():
            return None
        if not isinstance(value, str):
            raise ValueError("Profile ID must be a string.")
        return validate_profile_id(value)

    @field_validator("display_name", mode="before")
    @classmethod
    def clean_display_name(cls, value: object) -> object:
        cleaned = _normalize_optional_text(value)
        if isinstance(cleaned, str) and len(cleaned) < 2:
            raise ValueError("Display name must contain at least 2 characters.")
        return cleaned

    @field_validator("preferred_travel_types", mode="before")
    @classmethod
    def normalize_travel_types(cls, value: object) -> object:
        if value is None:
            return []
        return _normalize_travel_preferences_list(value)

    @field_validator("preferred_destinations", mode="before")
    @classmethod
    def clean_destinations(cls, value: object) -> List[str]:
        if value is None:
            return []
        return _clean_unique_text_list(value, field_label="preferred_destinations", max_item_length=120)

    @field_validator("preferred_currency", mode="before")
    @classmethod
    def normalize_currency(cls, value: object) -> object:
        return _normalize_optional_enum_str(value, uppercase=True)

    @field_validator("preferred_transport_modes", mode="before")
    @classmethod
    def normalize_transport_modes(cls, value: object) -> object:
        if value is None:
            return []
        return _normalize_transport_modes_list(value)

    @field_validator("interests_and_activities", mode="before")
    @classmethod
    def clean_interests(cls, value: object) -> List[str]:
        if value is None:
            return []
        return _clean_unique_text_list(value, field_label="interests_and_activities")

    @field_validator("dietary_preferences", mode="before")
    @classmethod
    def clean_dietary(cls, value: object) -> List[str]:
        if value is None:
            return []
        return _clean_unique_text_list(value, field_label="dietary_preferences")

    @field_validator("accessibility_preferences", mode="before")
    @classmethod
    def clean_accessibility(cls, value: object) -> List[str]:
        if value is None:
            return []
        return _clean_unique_text_list(value, field_label="accessibility_preferences")

    @field_validator("preferred_trip_pace", "travel_style", mode="before")
    @classmethod
    def normalize_pace_and_style(cls, value: object) -> object:
        return _normalize_optional_enum_str(value, uppercase=False)


class TravelProfileUpdateRequest(BaseModel):
    """Partial update payload for PATCH /api/profiles/{profile_id}."""

    model_config = ConfigDict(extra="forbid")

    display_name: Optional[str] = Field(default=None, max_length=80)
    preferred_travel_types: Optional[List[TravelPreference]] = None
    preferred_destinations: Optional[List[str]] = None
    budget_range: Optional[BudgetRange] = None
    preferred_currency: Optional[CurrencyCode] = None
    preferred_transport_modes: Optional[List[TransportPreference]] = None
    accommodation_preferences: Optional[AccommodationPreferencesPatch] = None
    interests_and_activities: Optional[List[str]] = None
    dietary_preferences: Optional[List[str]] = None
    accessibility_preferences: Optional[List[str]] = None
    preferred_trip_pace: Optional[TripPace] = None
    travel_style: Optional[TravelStyle] = None

    @field_validator("display_name", mode="before")
    @classmethod
    def clean_display_name(cls, value: object) -> object:
        cleaned = _normalize_optional_text(value)
        if isinstance(cleaned, str) and len(cleaned) < 2:
            raise ValueError("Display name must contain at least 2 characters.")
        return cleaned

    @field_validator("preferred_travel_types", mode="before")
    @classmethod
    def normalize_travel_types(cls, value: object) -> object:
        if value is None:
            return None
        return _normalize_travel_preferences_list(value)

    @field_validator("preferred_destinations", mode="before")
    @classmethod
    def clean_destinations(cls, value: object) -> Optional[List[str]]:
        if value is None:
            return None
        return _clean_unique_text_list(value, field_label="preferred_destinations", max_item_length=120)

    @field_validator("preferred_currency", mode="before")
    @classmethod
    def normalize_currency(cls, value: object) -> object:
        return _normalize_optional_enum_str(value, uppercase=True)

    @field_validator("preferred_transport_modes", mode="before")
    @classmethod
    def normalize_transport_modes(cls, value: object) -> object:
        if value is None:
            return None
        return _normalize_transport_modes_list(value)

    @field_validator("interests_and_activities", mode="before")
    @classmethod
    def clean_interests(cls, value: object) -> Optional[List[str]]:
        if value is None:
            return None
        return _clean_unique_text_list(value, field_label="interests_and_activities")

    @field_validator("dietary_preferences", mode="before")
    @classmethod
    def clean_dietary(cls, value: object) -> Optional[List[str]]:
        if value is None:
            return None
        return _clean_unique_text_list(value, field_label="dietary_preferences")

    @field_validator("accessibility_preferences", mode="before")
    @classmethod
    def clean_accessibility(cls, value: object) -> Optional[List[str]]:
        if value is None:
            return None
        return _clean_unique_text_list(value, field_label="accessibility_preferences")

    @field_validator("preferred_trip_pace", "travel_style", mode="before")
    @classmethod
    def normalize_pace_and_style(cls, value: object) -> object:
        return _normalize_optional_enum_str(value, uppercase=False)

    @model_validator(mode="after")
    def require_at_least_one_field(self) -> "TravelProfileUpdateRequest":
        if not self.model_fields_set:
            raise ValueError("At least one profile field must be provided for update.")
        return self


def has_saved_profile_preferences(profile: UserTravelProfile) -> bool:
    """Return True when the profile stores at least one non-empty user preference."""
    acc = profile.accommodation_preferences
    has_acc = bool(
        acc.preferred_types
        or acc.preferred_amenities
        or acc.include_hotel_recommendations is not None
        or acc.notes
    )
    has_budget = (
        profile.budget_range is not None
        and (
            profile.budget_range.min_amount is not None
            or profile.budget_range.max_amount is not None
        )
    )
    return bool(
        profile.display_name
        or profile.preferred_travel_types
        or profile.preferred_destinations
        or has_budget
        or profile.preferred_currency is not None
        or profile.preferred_transport_modes
        or has_acc
        or profile.interests_and_activities
        or profile.dietary_preferences
        or profile.accessibility_preferences
        or profile.preferred_trip_pace is not None
        or profile.travel_style is not None
    )


def apply_profile_update(
    existing: UserTravelProfile,
    patch: TravelProfileUpdateRequest,
    *,
    now: datetime,
) -> UserTravelProfile:
    """Apply validated partial updates to an existing UserTravelProfile without losing untouched fields."""
    updates: Dict[str, Any] = {}
    fields_set = patch.model_fields_set

    scalar_or_list_fields = (
        "display_name",
        "preferred_travel_types",
        "preferred_destinations",
        "preferred_currency",
        "preferred_transport_modes",
        "interests_and_activities",
        "dietary_preferences",
        "accessibility_preferences",
        "preferred_trip_pace",
        "travel_style",
    )
    for field_name in scalar_or_list_fields:
        if field_name in fields_set:
            value = getattr(patch, field_name)
            if field_name in (
                "preferred_travel_types",
                "preferred_destinations",
                "preferred_transport_modes",
                "interests_and_activities",
                "dietary_preferences",
                "accessibility_preferences",
            ) and value is None:
                updates[field_name] = []
            else:
                updates[field_name] = value

    if "budget_range" in fields_set:
        if patch.budget_range is None:
            updates["budget_range"] = None
        else:
            base_budget = (
                existing.budget_range.model_dump(mode="python")
                if existing.budget_range is not None
                else {}
            )
            for key in patch.budget_range.model_fields_set:
                base_budget[key] = getattr(patch.budget_range, key)
            merged_budget = BudgetRange.model_validate(base_budget)
            if merged_budget.min_amount is None and merged_budget.max_amount is None:
                updates["budget_range"] = None
            else:
                updates["budget_range"] = merged_budget

    if "accommodation_preferences" in fields_set:
        if patch.accommodation_preferences is None:
            updates["accommodation_preferences"] = AccommodationPreferences()
        else:
            base_acc = existing.accommodation_preferences.model_dump(mode="python")
            for key in patch.accommodation_preferences.model_fields_set:
                val = getattr(patch.accommodation_preferences, key)
                if key in ("preferred_types", "preferred_amenities") and val is None:
                    base_acc[key] = []
                else:
                    base_acc[key] = val
            updates["accommodation_preferences"] = AccommodationPreferences.model_validate(base_acc)

    merged_dict = existing.model_dump(mode="python")
    merged_dict.update(updates)
    merged_dict["updated_at"] = now
    merged_dict["version"] = existing.version + 1
    return UserTravelProfile.model_validate(merged_dict)


class TravelProfileResponse(BaseModel):
    """Structured API response for profile creation, retrieval, and updates."""

    profile: UserTravelProfile
    has_saved_preferences: bool
    message: str


class TravelProfileDeleteResponse(BaseModel):
    """Structured API response when deleting a profile."""

    deleted: bool
    profile_id: str
    message: str


class TravelProfileOptionsResponse(BaseModel):
    """Canonical preference options for editing travel profiles."""

    currencies: List[str]
    travel_preferences: List[str]
    transport_preferences: List[dict[str, str]]
    trip_paces: List[dict[str, str]]
    travel_styles: List[dict[str, str]]

