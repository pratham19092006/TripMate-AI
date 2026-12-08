from contextlib import contextmanager
from datetime import datetime, timezone
from functools import lru_cache
import os
from pathlib import Path
import sqlite3
from typing import Callable, Iterator, Optional, Sequence, Tuple
from urllib.parse import unquote

from app.core.config import Settings

CURRENT_SCHEMA_VERSION = 1


class DatabasePersistenceError(Exception):
    """Sanitized database failure that omits raw SQL statements and filesystem paths."""


def resolve_sqlite_path(database_url: str) -> str:
    """Parse a SQLite database URL or path into a filesystem path (or ':memory:')."""
    raw = (database_url or "").strip()
    if not raw:
        raise ValueError("Database URL cannot be empty.")

    if raw == ":memory:" or raw == "sqlite:///:memory:":
        return ":memory:"

    if raw.startswith("sqlite+pysqlite:///"):
        raw = "sqlite:///" + raw[len("sqlite+pysqlite:///"):]
    elif raw.startswith("sqlite+aiosqlite:///"):
        raw = "sqlite:///" + raw[len("sqlite+aiosqlite:///"):]

    if raw.startswith("sqlite:///"):
        path_part = unquote(raw[len("sqlite:///"):])
        # Handle Windows slash forms like sqlite:///C:/... or sqlite:////abs/path
        if len(path_part) >= 3 and path_part[0] == "/" and path_part[2] == ":":
            path_part = path_part[1:]
        target = Path(path_part)
        target.parent.mkdir(parents=True, exist_ok=True)
        return str(target)

    if "://" in raw:
        scheme = raw.split("://", 1)[0]
        raise ValueError(
            f"Unsupported database scheme '{scheme}'. TripMate AI currently supports SQLite ('sqlite:///...')."
        )

    target = Path(raw)
    target.parent.mkdir(parents=True, exist_ok=True)
    return str(target)


_MIGRATION_V1_STATEMENTS: Tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS travel_profiles (
        profile_id TEXT PRIMARY KEY,
        display_name TEXT,
        preferred_currency TEXT,
        preferred_trip_pace TEXT,
        travel_style TEXT,
        profile_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 1
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS trip_records (
        request_id TEXT PRIMARY KEY,
        profile_id TEXT,
        original_request_id TEXT NOT NULL,
        parent_request_id TEXT,
        version INTEGER NOT NULL DEFAULT 1,
        status TEXT NOT NULL,
        phase TEXT NOT NULL,
        next_route TEXT NOT NULL,
        source TEXT NOT NULL,
        destination TEXT NOT NULL,
        departure_date TEXT NOT NULL,
        return_date TEXT NOT NULL,
        trip_duration_days INTEGER NOT NULL,
        total_budget REAL NOT NULL,
        currency TEXT NOT NULL,
        child_request_ids_json TEXT NOT NULL,
        response_json TEXT NOT NULL,
        state_summary_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_trip_records_profile_id ON trip_records(profile_id);",
    "CREATE INDEX IF NOT EXISTS idx_trip_records_root_id ON trip_records(original_request_id);",
    "CREATE INDEX IF NOT EXISTS idx_trip_records_created_at ON trip_records(created_at);",
    """
    CREATE TABLE IF NOT EXISTS trip_modification_history (
        modification_id TEXT PRIMARY KEY,
        original_request_id TEXT NOT NULL,
        parent_request_id TEXT NOT NULL,
        resulting_request_id TEXT,
        version INTEGER NOT NULL,
        status TEXT NOT NULL,
        message TEXT NOT NULL,
        changed_fields_json TEXT NOT NULL,
        changes_json TEXT NOT NULL,
        summary TEXT NOT NULL,
        timestamp TEXT NOT NULL,
        sequence_order INTEGER NOT NULL DEFAULT 0
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_mod_history_root_id ON trip_modification_history(original_request_id);",
    """
    CREATE TABLE IF NOT EXISTS clarification_sessions (
        session_id TEXT PRIMARY KEY,
        profile_id TEXT,
        status TEXT NOT NULL,
        ready INTEGER NOT NULL,
        original_query TEXT NOT NULL,
        session_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        expires_at TEXT NOT NULL
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_clarification_profile_id ON clarification_sessions(profile_id);",
    "CREATE INDEX IF NOT EXISTS idx_clarification_expires_at ON clarification_sessions(expires_at);",
)


_MIGRATIONS: Sequence[Tuple[int, str, Tuple[str, ...]]] = (
    (1, "001_initial_persistent_memory", _MIGRATION_V1_STATEMENTS),
)


class SQLiteDatabase:
    """Lightweight SQLite persistence manager with schema versioning and safe migrations."""

    def __init__(
        self,
        database_url: Optional[str] = None,
        *,
        now_fn: Optional[Callable[[], datetime]] = None,
    ) -> None:
        resolved_url = database_url or Settings().database_url
        self._database_url = resolved_url
        self._db_path = resolve_sqlite_path(resolved_url)
        self._is_memory = self._db_path == ":memory:"
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        # Shared connection for :memory: DBs so isolated test instances persist across calls
        self._memory_conn: Optional[sqlite3.Connection] = None
        if self._is_memory:
            self._memory_conn = self._open_raw_connection()
        self.initialize_schema()
        if not self._is_memory and os.name != "nt":
            try:
                db_file = Path(self._db_path)
                if db_file.exists():
                    os.chmod(db_file, 0o600)
            except OSError:
                pass

    @property
    def database_url(self) -> str:
        return self._database_url

    @property
    def db_path(self) -> str:
        return self._db_path

    def _open_raw_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self._db_path,
            timeout=30.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        if not self._is_memory:
            conn.execute("PRAGMA synchronous = NORMAL;")
            conn.execute("PRAGMA temp_store = MEMORY;")
        return conn

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """Yield a SQLite connection (closed automatically for file DBs)."""
        if self._is_memory:
            assert self._memory_conn is not None
            try:
                yield self._memory_conn
            except sqlite3.Error as exc:
                raise DatabasePersistenceError(
                    "Database operation failed while accessing persistent storage."
                ) from exc
            return

        conn: Optional[sqlite3.Connection] = None
        try:
            conn = self._open_raw_connection()
            yield conn
        except sqlite3.Error as exc:
            raise DatabasePersistenceError(
                "Database operation failed while accessing persistent storage."
            ) from exc
        finally:
            if conn is not None:
                conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Execute statements inside an atomic SQLite transaction."""
        with self.connection() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE;")
                yield conn
                conn.execute("COMMIT;")
            except sqlite3.Error as exc:
                try:
                    conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
                raise DatabasePersistenceError(
                    "Database transaction failed while persisting changes."
                ) from exc
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
                raise

    def initialize_schema(self) -> int:
        """Create schema_migrations and apply pending forward migrations safely."""
        if not self._is_memory:
            # WAL mode cannot be toggled inside an explicit BEGIN IMMEDIATE transaction.
            with self.connection() as conn:
                conn.execute("PRAGMA journal_mode = WAL;")
        with self.transaction() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    applied_at TEXT NOT NULL
                );
                """
            )
            rows = conn.execute("SELECT version FROM schema_migrations;").fetchall()
            applied_versions = {int(row["version"]) for row in rows}
            current_version = max(applied_versions, default=0)

            for version, name, statements in _MIGRATIONS:
                if version in applied_versions:
                    continue
                for stmt in statements:
                    conn.execute(stmt)
                conn.execute(
                    """
                    INSERT INTO schema_migrations (version, name, applied_at)
                    VALUES (?, ?, ?);
                    """,
                    (version, name, self._now_fn().isoformat()),
                )
                current_version = max(current_version, version)

            return current_version

    def get_schema_version(self) -> int:
        """Return the highest applied database schema migration version."""
        with self.connection() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS version FROM schema_migrations;"
            ).fetchone()
            return int(row["version"]) if row is not None else 0

    def close(self) -> None:
        if self._memory_conn is not None:
            self._memory_conn.close()
            self._memory_conn = None


@lru_cache
def get_database() -> SQLiteDatabase:
    """Return process-wide singleton SQLiteDatabase instance."""
    return SQLiteDatabase()

