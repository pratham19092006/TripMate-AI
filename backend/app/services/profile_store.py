from abc import ABC, abstractmethod
from datetime import datetime, timezone
from functools import lru_cache
from typing import Callable, Dict, Optional
from uuid import uuid4

from app.schemas.profile import (
    TravelProfileCreateRequest,
    TravelProfileUpdateRequest,
    UserTravelProfile,
    apply_profile_update,
    validate_profile_id,
)
from app.services.db import SQLiteDatabase, get_database


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ProfileNotFoundError(Exception):
    """Raised when a requested user travel profile does not exist."""


class ProfileAlreadyExistsError(Exception):
    """Raised when attempting to create a profile with an existing profile_id."""


class BaseTravelProfileStore(ABC):
    """Repository interface for persistent user travel profiles.

    Designed so in-memory and SQLite storage remain interchangeable
    without changing the API contract.
    """

    @abstractmethod
    def create(self, payload: TravelProfileCreateRequest) -> UserTravelProfile:
        """Create and persist a new travel profile, raising ProfileAlreadyExistsError on collision."""

    @abstractmethod
    def get(self, profile_id: str) -> Optional[UserTravelProfile]:
        """Retrieve a stored travel profile by profile_id, or None if missing."""

    @abstractmethod
    def update(self, profile_id: str, patch: TravelProfileUpdateRequest) -> UserTravelProfile:
        """Apply validated partial updates preserving untouched fields."""

    @abstractmethod
    def save(self, profile: UserTravelProfile) -> UserTravelProfile:
        """Persist or overwrite a validated UserTravelProfile record directly."""

    @abstractmethod
    def delete(self, profile_id: str) -> bool:
        """Remove a travel profile by profile_id, returning True if it existed."""

    @abstractmethod
    def clear(self) -> None:
        """Clear all stored profiles (primarily for isolated tests)."""


class InMemoryTravelProfileStore(BaseTravelProfileStore):
    """Process-local in-memory implementation of BaseTravelProfileStore."""

    def __init__(self, *, now_fn: Optional[Callable[[], datetime]] = None) -> None:
        self._now_fn = now_fn or _utc_now
        self._profiles: Dict[str, UserTravelProfile] = {}

    def create(self, payload: TravelProfileCreateRequest) -> UserTravelProfile:
        profile_id = payload.profile_id or f"prof_{uuid4().hex[:12]}"
        validated_id = validate_profile_id(profile_id)
        if validated_id in self._profiles:
            raise ProfileAlreadyExistsError(
                f"Travel profile '{validated_id}' already exists."
            )

        now = self._now_fn()
        profile = UserTravelProfile(
            profile_id=validated_id,
            display_name=payload.display_name,
            preferred_travel_types=list(payload.preferred_travel_types),
            preferred_destinations=list(payload.preferred_destinations),
            budget_range=payload.budget_range.model_copy(deep=True)
            if payload.budget_range is not None
            else None,
            preferred_currency=payload.preferred_currency,
            preferred_transport_modes=list(payload.preferred_transport_modes),
            accommodation_preferences=payload.accommodation_preferences.model_copy(deep=True),
            interests_and_activities=list(payload.interests_and_activities),
            dietary_preferences=list(payload.dietary_preferences),
            accessibility_preferences=list(payload.accessibility_preferences),
            preferred_trip_pace=payload.preferred_trip_pace,
            travel_style=payload.travel_style,
            created_at=now,
            updated_at=now,
            version=1,
        )
        self._profiles[validated_id] = profile.model_copy(deep=True)
        return profile.model_copy(deep=True)

    def get(self, profile_id: str) -> Optional[UserTravelProfile]:
        validated_id = validate_profile_id(profile_id)
        stored = self._profiles.get(validated_id)
        return stored.model_copy(deep=True) if stored is not None else None

    def update(self, profile_id: str, patch: TravelProfileUpdateRequest) -> UserTravelProfile:
        validated_id = validate_profile_id(profile_id)
        existing = self._profiles.get(validated_id)
        if existing is None:
            raise ProfileNotFoundError(f"Travel profile '{validated_id}' was not found.")

        updated = apply_profile_update(existing, patch, now=self._now_fn())
        self._profiles[validated_id] = updated.model_copy(deep=True)
        return updated.model_copy(deep=True)

    def save(self, profile: UserTravelProfile) -> UserTravelProfile:
        validated_id = validate_profile_id(profile.profile_id)
        stored = profile.model_copy(deep=True)
        self._profiles[validated_id] = stored
        return stored.model_copy(deep=True)

    def delete(self, profile_id: str) -> bool:
        validated_id = validate_profile_id(profile_id)
        return self._profiles.pop(validated_id, None) is not None

    def clear(self) -> None:
        self._profiles.clear()


class SQLiteTravelProfileStore(BaseTravelProfileStore):
    """SQLite-backed persistent implementation of BaseTravelProfileStore."""

    def __init__(
        self,
        database: Optional[SQLiteDatabase] = None,
        *,
        now_fn: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self._db = database or get_database()
        self._now_fn = now_fn or _utc_now

    def create(self, payload: TravelProfileCreateRequest) -> UserTravelProfile:
        profile_id = payload.profile_id or f"prof_{uuid4().hex[:12]}"
        validated_id = validate_profile_id(profile_id)
        now = self._now_fn()

        profile = UserTravelProfile(
            profile_id=validated_id,
            display_name=payload.display_name,
            preferred_travel_types=list(payload.preferred_travel_types),
            preferred_destinations=list(payload.preferred_destinations),
            budget_range=payload.budget_range.model_copy(deep=True)
            if payload.budget_range is not None
            else None,
            preferred_currency=payload.preferred_currency,
            preferred_transport_modes=list(payload.preferred_transport_modes),
            accommodation_preferences=payload.accommodation_preferences.model_copy(deep=True),
            interests_and_activities=list(payload.interests_and_activities),
            dietary_preferences=list(payload.dietary_preferences),
            accessibility_preferences=list(payload.accessibility_preferences),
            preferred_trip_pace=payload.preferred_trip_pace,
            travel_style=payload.travel_style,
            created_at=now,
            updated_at=now,
            version=1,
        )

        with self._db.transaction() as conn:
            existing = conn.execute(
                "SELECT 1 FROM travel_profiles WHERE profile_id = ?;",
                (validated_id,),
            ).fetchone()
            if existing is not None:
                raise ProfileAlreadyExistsError(
                    f"Travel profile '{validated_id}' already exists."
                )

            conn.execute(
                """
                INSERT INTO travel_profiles (
                    profile_id, display_name, preferred_currency,
                    preferred_trip_pace, travel_style, profile_json,
                    created_at, updated_at, version
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    profile.profile_id,
                    profile.display_name,
                    profile.preferred_currency.value if profile.preferred_currency else None,
                    profile.preferred_trip_pace.value if profile.preferred_trip_pace else None,
                    profile.travel_style.value if profile.travel_style else None,
                    profile.model_dump_json(),
                    profile.created_at.isoformat(),
                    profile.updated_at.isoformat(),
                    profile.version,
                ),
            )
        return profile.model_copy(deep=True)

    def get(self, profile_id: str) -> Optional[UserTravelProfile]:
        validated_id = validate_profile_id(profile_id)
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT profile_json FROM travel_profiles WHERE profile_id = ?;",
                (validated_id,),
            ).fetchone()
            if row is None:
                return None
            return UserTravelProfile.model_validate_json(row["profile_json"])

    def update(self, profile_id: str, patch: TravelProfileUpdateRequest) -> UserTravelProfile:
        validated_id = validate_profile_id(profile_id)
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT profile_json FROM travel_profiles WHERE profile_id = ?;",
                (validated_id,),
            ).fetchone()
            if row is None:
                raise ProfileNotFoundError(f"Travel profile '{validated_id}' was not found.")
            existing = UserTravelProfile.model_validate_json(row["profile_json"])
            updated = apply_profile_update(existing, patch, now=self._now_fn())
            conn.execute(
                """
                UPDATE travel_profiles
                SET display_name = ?,
                    preferred_currency = ?,
                    preferred_trip_pace = ?,
                    travel_style = ?,
                    profile_json = ?,
                    updated_at = ?,
                    version = ?
                WHERE profile_id = ?;
                """,
                (
                    updated.display_name,
                    updated.preferred_currency.value if updated.preferred_currency else None,
                    updated.preferred_trip_pace.value if updated.preferred_trip_pace else None,
                    updated.travel_style.value if updated.travel_style else None,
                    updated.model_dump_json(),
                    updated.updated_at.isoformat(),
                    updated.version,
                    validated_id,
                ),
            )
            return updated.model_copy(deep=True)

    def save(self, profile: UserTravelProfile) -> UserTravelProfile:
        validated_id = validate_profile_id(profile.profile_id)
        stored = profile.model_copy(deep=True)
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO travel_profiles (
                    profile_id, display_name, preferred_currency,
                    preferred_trip_pace, travel_style, profile_json,
                    created_at, updated_at, version
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(profile_id) DO UPDATE SET
                    display_name = excluded.display_name,
                    preferred_currency = excluded.preferred_currency,
                    preferred_trip_pace = excluded.preferred_trip_pace,
                    travel_style = excluded.travel_style,
                    profile_json = excluded.profile_json,
                    updated_at = excluded.updated_at,
                    version = excluded.version;
                """,
                (
                    validated_id,
                    stored.display_name,
                    stored.preferred_currency.value if stored.preferred_currency else None,
                    stored.preferred_trip_pace.value if stored.preferred_trip_pace else None,
                    stored.travel_style.value if stored.travel_style else None,
                    stored.model_dump_json(),
                    stored.created_at.isoformat(),
                    stored.updated_at.isoformat(),
                    stored.version,
                ),
            )
        return stored.model_copy(deep=True)

    def delete(self, profile_id: str) -> bool:
        validated_id = validate_profile_id(profile_id)
        with self._db.transaction() as conn:
            # Detach profile_id ownership on trips/sessions so a future profile reusing the same ID
            # never inherits a previously deleted user's history.
            conn.execute(
                "UPDATE trip_records SET profile_id = NULL WHERE profile_id = ?;",
                (validated_id,),
            )
            conn.execute(
                "UPDATE clarification_sessions SET profile_id = NULL WHERE profile_id = ?;",
                (validated_id,),
            )
            cur = conn.execute(
                "DELETE FROM travel_profiles WHERE profile_id = ?;",
                (validated_id,),
            )
            return cur.rowcount > 0

    def clear(self) -> None:
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM travel_profiles;")


@lru_cache
def get_travel_profile_store() -> BaseTravelProfileStore:
    """Return singleton SQLite-backed travel profile repository instance."""
    return SQLiteTravelProfileStore(get_database())
