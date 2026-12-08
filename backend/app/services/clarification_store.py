from abc import ABC, abstractmethod
from datetime import datetime, timezone
from functools import lru_cache
from typing import Callable, Dict, List, Optional

from app.core.config import Settings
from app.schemas.clarification import ClarificationSession
from app.services.db import SQLiteDatabase, get_database


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _expire_if_needed(
    session: ClarificationSession,
    current_time: datetime,
) -> tuple[ClarificationSession, bool]:
    """Enforce deterministic expiration transition without allowing resume once expired."""
    if current_time >= session.expires_at and session.status != "expired":
        expired = session.model_copy(
            deep=True,
            update={
                "status": "expired",
                "ready": False,
                "travel_request": None,
                "current_question": None,
                "updated_at": current_time,
            },
        )
        return expired, True
    return session, False


class BaseClarificationSessionStore(ABC):
    """Isolated session storage contract for multi-turn travel clarification."""

    @property
    @abstractmethod
    def ttl_seconds(self) -> float:
        """Configured session expiration window in seconds."""

    @abstractmethod
    def save(self, session: ClarificationSession) -> None:
        """Persist or update a clarification session keyed by session_id."""

    @abstractmethod
    def get(self, session_id: str) -> Optional[ClarificationSession]:
        """Retrieve a clarification session by session_id, or None if unknown."""

    @abstractmethod
    def list_by_profile(self, profile_id: str) -> List[ClarificationSession]:
        """List stored clarification sessions belonging strictly to profile_id."""

    @abstractmethod
    def clear(self) -> None:
        """Remove all stored clarification sessions (primarily for isolated tests)."""

    @abstractmethod
    def now(self) -> datetime:
        """Return current timezone-aware UTC timestamp used for expiry checks."""


class InMemoryClarificationSessionStore(BaseClarificationSessionStore):
    """Process-local in-memory session store independent of BaseTripStore."""

    def __init__(
        self,
        *,
        ttl_seconds: Optional[float] = None,
        now_fn: Optional[Callable[[], datetime]] = None,
    ) -> None:
        resolved_ttl = (
            float(ttl_seconds)
            if ttl_seconds is not None
            else float(Settings().clarification_session_ttl_seconds)
        )
        if resolved_ttl <= 0:
            raise ValueError("Clarification session TTL must be greater than zero.")
        self._ttl_seconds = resolved_ttl
        self._now_fn = now_fn or _utc_now
        self._sessions: Dict[str, ClarificationSession] = {}

    @property
    def ttl_seconds(self) -> float:
        return self._ttl_seconds

    def now(self) -> datetime:
        return self._now_fn()

    def save(self, session: ClarificationSession) -> None:
        self._sessions[session.session_id] = session.model_copy(deep=True)

    def get(self, session_id: str) -> Optional[ClarificationSession]:
        stored = self._sessions.get(session_id)
        if stored is None:
            return None

        resolved, changed = _expire_if_needed(stored, self.now())
        if changed:
            self._sessions[session_id] = resolved.model_copy(deep=True)
        return resolved.model_copy(deep=True)

    def list_by_profile(self, profile_id: str) -> List[ClarificationSession]:
        current_time = self.now()
        results: List[ClarificationSession] = []
        for sid, stored in list(self._sessions.items()):
            if stored.profile_id != profile_id:
                continue
            resolved, changed = _expire_if_needed(stored, current_time)
            if changed:
                self._sessions[sid] = resolved.model_copy(deep=True)
            results.append(resolved.model_copy(deep=True))
        results.sort(key=lambda s: (s.updated_at, s.created_at), reverse=True)
        return results

    def clear(self) -> None:
        self._sessions.clear()


class SQLiteClarificationSessionStore(BaseClarificationSessionStore):
    """SQLite-backed clarification session repository preserving expiry across restarts."""

    def __init__(
        self,
        database: Optional[SQLiteDatabase] = None,
        *,
        ttl_seconds: Optional[float] = None,
        now_fn: Optional[Callable[[], datetime]] = None,
    ) -> None:
        resolved_ttl = (
            float(ttl_seconds)
            if ttl_seconds is not None
            else float(Settings().clarification_session_ttl_seconds)
        )
        if resolved_ttl <= 0:
            raise ValueError("Clarification session TTL must be greater than zero.")
        self._db = database or get_database()
        self._ttl_seconds = resolved_ttl
        self._now_fn = now_fn or _utc_now

    @property
    def ttl_seconds(self) -> float:
        return self._ttl_seconds

    def now(self) -> datetime:
        return self._now_fn()

    def save(self, session: ClarificationSession) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO clarification_sessions (
                    session_id, profile_id, status, ready, original_query,
                    session_json, created_at, updated_at, expires_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    profile_id = excluded.profile_id,
                    status = excluded.status,
                    ready = excluded.ready,
                    original_query = excluded.original_query,
                    session_json = excluded.session_json,
                    updated_at = excluded.updated_at,
                    expires_at = excluded.expires_at;
                """,
                (
                    session.session_id,
                    session.profile_id,
                    session.status,
                    1 if session.ready else 0,
                    session.original_query,
                    session.model_dump_json(),
                    session.created_at.isoformat(),
                    session.updated_at.isoformat(),
                    session.expires_at.isoformat(),
                ),
            )

    def get(self, session_id: str) -> Optional[ClarificationSession]:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT session_json FROM clarification_sessions WHERE session_id = ?;",
                (session_id,),
            ).fetchone()
            if row is None:
                return None
            session = ClarificationSession.model_validate_json(row["session_json"])

        resolved, changed = _expire_if_needed(session, self.now())
        if changed:
            self.save(resolved)
        return resolved.model_copy(deep=True)

    def list_by_profile(self, profile_id: str) -> List[ClarificationSession]:
        with self._db.connection() as conn:
            rows = conn.execute(
                """
                SELECT session_json FROM clarification_sessions
                WHERE profile_id = ?
                ORDER BY updated_at DESC, created_at DESC;
                """,
                (profile_id,),
            ).fetchall()

        current_time = self.now()
        results: List[ClarificationSession] = []
        expired_updates: List[ClarificationSession] = []
        for row in rows:
            session = ClarificationSession.model_validate_json(row["session_json"])
            resolved, changed = _expire_if_needed(session, current_time)
            if changed:
                expired_updates.append(resolved)
            results.append(resolved.model_copy(deep=True))

        for expired in expired_updates:
            self.save(expired)

        results.sort(key=lambda s: (s.updated_at, s.created_at), reverse=True)
        return results

    def clear(self) -> None:
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM clarification_sessions;")


@lru_cache
def get_clarification_session_store() -> BaseClarificationSessionStore:
    """Return singleton SQLite-backed clarification session store."""
    return SQLiteClarificationSessionStore(get_database())
