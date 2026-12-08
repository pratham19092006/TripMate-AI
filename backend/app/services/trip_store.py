from abc import ABC, abstractmethod
from datetime import date, datetime, timezone
from functools import lru_cache
import json
from typing import Any, Dict, List, Mapping, Optional

from pydantic import BaseModel, Field

from app.schemas.history import SavedTripSummary, TripLineageResponse
from app.schemas.modification import (
    ModificationChangeEntry,
    TripModificationHistoryEntry,
    TripModificationStatus,
)
from app.schemas.trip import CurrencyCode, TravelPlanResponse
from app.services.db import SQLiteDatabase, get_database


class StoredTripRecord(BaseModel):
    """Persisted trip planning snapshot and structured response (credential-free)."""

    request_id: str
    profile_id: Optional[str] = None
    created_at: datetime
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    status: str
    phase: str
    next_route: str
    response: TravelPlanResponse
    state_summary: Dict[str, Any] = Field(default_factory=dict)
    version: int = 1
    original_request_id: Optional[str] = None
    parent_request_id: Optional[str] = None
    child_request_ids: List[str] = Field(default_factory=list)
    modification_history: List[TripModificationHistoryEntry] = Field(default_factory=list)


def build_sanitized_state_summary(state: Mapping[str, Any]) -> Dict[str, Any]:
    """Extract a credential-free state summary for storage without raw provider payloads."""
    summary_keys = (
        "request_id",
        "created_at",
        "status",
        "current_node",
        "next_route",
        "completed_steps",
        "pending_steps",
        "warnings",
        "errors",
        "agent_statuses",
        "validation_report",
        "final_response",
    )
    return {key: state.get(key) for key in summary_keys if key in state}


class BaseTripStore(ABC):
    """Storage interface allowing an in-memory store to be swapped for a database later."""

    @abstractmethod
    def save(self, record: StoredTripRecord) -> None:
        """Persist or update a trip record keyed by request_id."""

    @abstractmethod
    def get(self, request_id: str) -> Optional[StoredTripRecord]:
        """Retrieve a stored trip record by request_id, or None if missing."""

    @abstractmethod
    def record_modification(
        self,
        parent_request_id: str,
        history_entry: TripModificationHistoryEntry,
        modified_record: Optional[StoredTripRecord] = None,
    ) -> None:
        """Record a modification attempt/version without overwriting the original plan."""

    @abstractmethod
    def get_versions(self, request_id: str) -> List[StoredTripRecord]:
        """Return all stored trip versions sharing the same lineage root."""

    @abstractmethod
    def get_modification_history(self, request_id: str) -> List[TripModificationHistoryEntry]:
        """Return ordered modification history for the trip lineage containing request_id."""

    @abstractmethod
    def list_by_profile(self, profile_id: str) -> List[StoredTripRecord]:
        """Return all stored trip records owned strictly by profile_id."""

    def list_summaries_by_profile(
        self,
        profile_id: str,
        *,
        include_all_versions: bool = False,
    ) -> List[SavedTripSummary]:
        """Return lightweight SavedTripSummary items for profile_id without heavy state payloads."""
        records = self.list_by_profile(profile_id)
        return _summarize_trip_records(records, include_all_versions=include_all_versions)

    def get_lineage(self, request_id: str) -> Optional[TripLineageResponse]:
        """Retrieve complete version lineage and modification history in a single pass."""
        anchor = self.get(request_id)
        if anchor is None:
            return None
        versions = self.get_versions(request_id)
        history = self.get_modification_history(request_id)
        root_id = anchor.original_request_id or anchor.request_id
        return TripLineageResponse(
            original_request_id=root_id,
            active_request_id=request_id,
            profile_id=anchor.profile_id,
            versions=[v.response for v in versions],
            modification_history=history,
            total_versions=len(versions),
        )

    @abstractmethod
    def delete(self, request_id: str, *, delete_lineage: bool = False) -> List[str]:
        """Delete a stored trip record (or full lineage) safely; return deleted request_ids."""

    @abstractmethod
    def clear(self) -> None:
        """Clear all stored trip records (primarily for isolated tests)."""


def _summarize_trip_records(
    records: List[StoredTripRecord],
    *,
    include_all_versions: bool = False,
) -> List[SavedTripSummary]:
    grouped: Dict[str, List[StoredTripRecord]] = {}
    for rec in records:
        root_id = rec.original_request_id or rec.request_id
        grouped.setdefault(root_id, []).append(rec)

    def _to_summary(
        record: StoredTripRecord,
        *,
        latest_version: int,
        versions_count: int,
    ) -> SavedTripSummary:
        req = record.response.normalized_request
        root_id = record.original_request_id or record.request_id
        return SavedTripSummary(
            request_id=record.request_id,
            original_request_id=root_id,
            parent_request_id=record.parent_request_id,
            profile_id=record.profile_id,
            version=record.version,
            latest_version=latest_version,
            versions_count=versions_count,
            status=record.response.status,
            source=req.source,
            destination=req.destination,
            departure_date=req.departure_date,
            return_date=req.return_date,
            trip_duration_days=record.response.trip_duration_days,
            travelers=req.travelers,
            total_budget=req.total_budget,
            currency=req.currency,
            summary_text=record.response.message,
            created_at=record.created_at,
            updated_at=record.updated_at,
            has_modifications=versions_count > 1 or len(record.modification_history) > 0,
        )

    summaries: List[SavedTripSummary] = []
    if include_all_versions:
        for rec in records:
            root_id = rec.original_request_id or rec.request_id
            lineage = grouped.get(root_id, [rec])
            latest_ver = max((r.version for r in lineage), default=rec.version)
            summaries.append(
                _to_summary(rec, latest_version=latest_ver, versions_count=len(lineage))
            )
        return summaries

    for lineage in grouped.values():
        lineage_sorted = sorted(lineage, key=lambda r: (r.version, r.updated_at), reverse=True)
        latest = lineage_sorted[0]
        summaries.append(
            _to_summary(
                latest,
                latest_version=latest.version,
                versions_count=len(lineage_sorted),
            )
        )
    summaries.sort(key=lambda s: (s.updated_at, s.created_at, s.latest_version), reverse=True)
    return summaries


class InMemoryTripStore(BaseTripStore):
    """Process-local in-memory trip persistence layer with non-destructive versioning."""

    def __init__(self) -> None:
        self._records: Dict[str, StoredTripRecord] = {}

    def save(self, record: StoredTripRecord) -> None:
        resolved_profile_id = record.profile_id or record.response.profile_id
        updated_response = (
            record.response.model_copy(deep=True, update={"profile_id": resolved_profile_id})
            if resolved_profile_id != record.response.profile_id
            else record.response.model_copy(deep=True)
        )
        stored = record.model_copy(
            deep=True,
            update={
                "profile_id": resolved_profile_id,
                "response": updated_response,
                "original_request_id": record.original_request_id or record.request_id,
            },
        )
        self._records[stored.request_id] = stored

    def get(self, request_id: str) -> Optional[StoredTripRecord]:
        rec = self._records.get(request_id)
        return rec.model_copy(deep=True) if rec is not None else None

    def _resolve_root_id(self, request_id: str) -> Optional[str]:
        rec = self._records.get(request_id)
        if rec is None:
            return None
        return rec.original_request_id or rec.request_id

    def record_modification(
        self,
        parent_request_id: str,
        history_entry: TripModificationHistoryEntry,
        modified_record: Optional[StoredTripRecord] = None,
    ) -> None:
        parent = self._records.get(parent_request_id)
        if parent is None:
            raise KeyError(f"Parent trip request '{parent_request_id}' not found in store.")

        root_id = parent.original_request_id or parent.request_id
        root = self._records.get(root_id, parent)
        lineage_profile_id = root.profile_id or parent.profile_id

        updated_history = [*root.modification_history, history_entry.model_copy(deep=True)]
        root_children = list(root.child_request_ids)

        if modified_record is not None:
            new_id = modified_record.request_id
            eff_profile_id = modified_record.profile_id or lineage_profile_id
            if parent.request_id == root.request_id:
                if new_id not in root_children:
                    root_children.append(new_id)
            else:
                parent_children = list(parent.child_request_ids)
                if new_id not in parent_children:
                    parent_children.append(new_id)
                self._records[parent.request_id] = parent.model_copy(
                    deep=True,
                    update={
                        "child_request_ids": parent_children,
                        "modification_history": updated_history,
                    },
                )

            updated_mod_resp = modified_record.response.model_copy(
                deep=True, update={"profile_id": eff_profile_id}
            )
            new_stored = modified_record.model_copy(
                deep=True,
                update={
                    "profile_id": eff_profile_id,
                    "response": updated_mod_resp,
                    "original_request_id": root_id,
                    "parent_request_id": parent_request_id,
                    "modification_history": updated_history,
                },
            )
            self._records[new_id] = new_stored

        self._records[root.request_id] = root.model_copy(
            deep=True,
            update={
                "child_request_ids": root_children,
                "modification_history": updated_history,
            },
        )

    def get_versions(self, request_id: str) -> List[StoredTripRecord]:
        root_id = self._resolve_root_id(request_id)
        if root_id is None:
            return []
        lineage = [
            rec.model_copy(deep=True)
            for rec in self._records.values()
            if (rec.original_request_id or rec.request_id) == root_id
        ]
        lineage.sort(key=lambda r: (r.version, r.created_at))
        return lineage

    def get_modification_history(self, request_id: str) -> List[TripModificationHistoryEntry]:
        root_id = self._resolve_root_id(request_id)
        if root_id is None:
            return []
        root = self._records.get(root_id)
        if root is None:
            return []
        return [entry.model_copy(deep=True) for entry in root.modification_history]

    def list_by_profile(self, profile_id: str) -> List[StoredTripRecord]:
        matches = [
            rec.model_copy(deep=True)
            for rec in self._records.values()
            if rec.profile_id == profile_id
        ]
        matches.sort(key=lambda r: (r.updated_at, r.created_at, r.version), reverse=True)
        return matches

    def delete(self, request_id: str, *, delete_lineage: bool = False) -> List[str]:
        target = self._records.get(request_id)
        if target is None:
            return []
        root_id = target.original_request_id or target.request_id
        lineage = self.get_versions(request_id)

        if delete_lineage or len(lineage) <= 1:
            deleted_ids = [rec.request_id for rec in lineage] or [request_id]
            for rid in deleted_ids:
                self._records.pop(rid, None)
            return deleted_ids

        self._records.pop(request_id, None)
        surviving = [rec for rec in lineage if rec.request_id != request_id]
        surviving.sort(key=lambda r: (r.version, r.created_at))
        new_root = surviving[0]
        new_root_id = new_root.request_id if request_id == root_id else root_id

        for rec in surviving:
            new_children = [cid for cid in rec.child_request_ids if cid != request_id]
            new_parent = rec.parent_request_id
            if rec.request_id == new_root_id and request_id == root_id:
                new_parent = None
            elif new_parent == request_id:
                new_parent = target.parent_request_id

            relinked_history = [
                entry.model_copy(
                    deep=True,
                    update={
                        "original_request_id": new_root_id,
                        "resulting_request_id": (
                            None
                            if entry.resulting_request_id == request_id
                            else entry.resulting_request_id
                        ),
                    },
                )
                for entry in rec.modification_history
            ]
            self._records[rec.request_id] = rec.model_copy(
                deep=True,
                update={
                    "original_request_id": new_root_id,
                    "parent_request_id": new_parent,
                    "child_request_ids": new_children,
                    "modification_history": relinked_history,
                },
            )
        return [request_id]

    def clear(self) -> None:
        self._records.clear()


class SQLiteTripStore(BaseTripStore):
    """SQLite-backed persistent trip repository preserving versioning and lineage."""

    def __init__(self, database: Optional[SQLiteDatabase] = None) -> None:
        self._db = database or get_database()

    def _row_to_record(
        self,
        row: Any,
        history: Optional[List[TripModificationHistoryEntry]] = None,
    ) -> StoredTripRecord:
        response = TravelPlanResponse.model_validate_json(row["response_json"])
        if row["profile_id"] != response.profile_id:
            response = response.model_copy(update={"profile_id": row["profile_id"]})
        state_summary = json.loads(row["state_summary_json"] or "{}")
        child_ids = json.loads(row["child_request_ids_json"] or "[]")
        return StoredTripRecord(
            request_id=row["request_id"],
            profile_id=row["profile_id"],
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            status=row["status"],
            phase=row["phase"],
            next_route=row["next_route"],
            response=response,
            state_summary=state_summary,
            version=int(row["version"]),
            original_request_id=row["original_request_id"],
            parent_request_id=row["parent_request_id"],
            child_request_ids=list(child_ids),
            modification_history=history or [],
        )

    def _load_history_for_root(self, conn: Any, root_id: str) -> List[TripModificationHistoryEntry]:
        rows = conn.execute(
            """
            SELECT modification_id, timestamp, original_request_id, parent_request_id,
                   resulting_request_id, version, status, message, changed_fields_json,
                   changes_json, summary
            FROM trip_modification_history
            WHERE original_request_id = ?
            ORDER BY sequence_order ASC, timestamp ASC;
            """,
            (root_id,),
        ).fetchall()
        entries: List[TripModificationHistoryEntry] = []
        for r in rows:
            raw_changes = json.loads(r["changes_json"] or "[]")
            entries.append(
                TripModificationHistoryEntry(
                    modification_id=r["modification_id"],
                    timestamp=datetime.fromisoformat(r["timestamp"]),
                    original_request_id=r["original_request_id"],
                    parent_request_id=r["parent_request_id"],
                    resulting_request_id=r["resulting_request_id"],
                    version=int(r["version"]),
                    status=TripModificationStatus(r["status"]),
                    message=r["message"],
                    changed_fields=json.loads(r["changed_fields_json"] or "[]"),
                    changes=[ModificationChangeEntry.model_validate(c) for c in raw_changes],
                    summary=r["summary"],
                )
            )
        return entries

    def _upsert_record_in_tx(self, conn: Any, stored: StoredTripRecord) -> None:
        req = stored.response.normalized_request
        root_id = stored.original_request_id or stored.request_id
        conn.execute(
            """
            INSERT INTO trip_records (
                request_id, profile_id, original_request_id, parent_request_id,
                version, status, phase, next_route, source, destination,
                departure_date, return_date, trip_duration_days, total_budget,
                currency, child_request_ids_json, response_json, state_summary_json,
                created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(request_id) DO UPDATE SET
                profile_id = excluded.profile_id,
                original_request_id = excluded.original_request_id,
                parent_request_id = excluded.parent_request_id,
                version = excluded.version,
                status = excluded.status,
                phase = excluded.phase,
                next_route = excluded.next_route,
                source = excluded.source,
                destination = excluded.destination,
                departure_date = excluded.departure_date,
                return_date = excluded.return_date,
                trip_duration_days = excluded.trip_duration_days,
                total_budget = excluded.total_budget,
                currency = excluded.currency,
                child_request_ids_json = excluded.child_request_ids_json,
                response_json = excluded.response_json,
                state_summary_json = excluded.state_summary_json,
                updated_at = excluded.updated_at;
            """,
            (
                stored.request_id,
                stored.profile_id,
                root_id,
                stored.parent_request_id,
                stored.version,
                stored.status,
                stored.phase,
                stored.next_route,
                req.source,
                req.destination,
                req.departure_date.isoformat(),
                req.return_date.isoformat(),
                stored.response.trip_duration_days,
                float(req.total_budget) if req.total_budget is not None else 0.0,
                req.currency.value,
                json.dumps(stored.child_request_ids),
                stored.response.model_dump_json(),
                json.dumps(stored.state_summary, default=str),
                stored.created_at.isoformat(),
                stored.updated_at.isoformat(),
            ),
        )

    def save(self, record: StoredTripRecord) -> None:
        resolved_profile_id = record.profile_id or record.response.profile_id
        updated_response = (
            record.response.model_copy(deep=True, update={"profile_id": resolved_profile_id})
            if resolved_profile_id != record.response.profile_id
            else record.response.model_copy(deep=True)
        )
        root_id = record.original_request_id or record.request_id
        stored = record.model_copy(
            deep=True,
            update={
                "profile_id": resolved_profile_id,
                "response": updated_response,
                "original_request_id": root_id,
            },
        )
        with self._db.transaction() as conn:
            self._upsert_record_in_tx(conn, stored)
            if stored.modification_history:
                existing_rows = conn.execute(
                    "SELECT modification_id FROM trip_modification_history WHERE original_request_id = ?;",
                    (root_id,),
                ).fetchall()
                existing_ids = {r["modification_id"] for r in existing_rows}
                for idx, entry in enumerate(stored.modification_history):
                    if entry.modification_id in existing_ids:
                        continue
                    conn.execute(
                        """
                        INSERT INTO trip_modification_history (
                            modification_id, original_request_id, parent_request_id,
                            resulting_request_id, version, status, message,
                            changed_fields_json, changes_json, summary, timestamp, sequence_order
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                        """,
                        (
                            entry.modification_id,
                            entry.original_request_id or root_id,
                            entry.parent_request_id,
                            entry.resulting_request_id,
                            entry.version,
                            entry.status.value,
                            entry.message,
                            json.dumps(entry.changed_fields),
                            json.dumps([c.model_dump(mode="json") for c in entry.changes]),
                            entry.summary,
                            entry.timestamp.isoformat(),
                            idx + 1,
                        ),
                    )

    def get(self, request_id: str) -> Optional[StoredTripRecord]:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM trip_records WHERE request_id = ?;",
                (request_id,),
            ).fetchone()
            if row is None:
                return None
            root_id = row["original_request_id"] or row["request_id"]
            history = self._load_history_for_root(conn, root_id)
            return self._row_to_record(row, history=history)

    def record_modification(
        self,
        parent_request_id: str,
        history_entry: TripModificationHistoryEntry,
        modified_record: Optional[StoredTripRecord] = None,
    ) -> None:
        with self._db.transaction() as conn:
            parent_row = conn.execute(
                "SELECT * FROM trip_records WHERE request_id = ?;",
                (parent_request_id,),
            ).fetchone()
            if parent_row is None:
                raise KeyError(f"Parent trip request '{parent_request_id}' not found in store.")

            root_id = parent_row["original_request_id"] or parent_row["request_id"]
            root_row = conn.execute(
                "SELECT * FROM trip_records WHERE request_id = ?;",
                (root_id,),
            ).fetchone()
            if root_row is None:
                root_row = parent_row

            lineage_profile_id = root_row["profile_id"] or parent_row["profile_id"]
            seq_row = conn.execute(
                "SELECT COALESCE(MAX(sequence_order), 0) AS max_seq FROM trip_modification_history WHERE original_request_id = ?;",
                (root_id,),
            ).fetchone()
            next_seq = int(seq_row["max_seq"]) + 1 if seq_row is not None else 1

            conn.execute(
                """
                INSERT INTO trip_modification_history (
                    modification_id, original_request_id, parent_request_id,
                    resulting_request_id, version, status, message,
                    changed_fields_json, changes_json, summary, timestamp, sequence_order
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    history_entry.modification_id,
                    root_id,
                    history_entry.parent_request_id,
                    history_entry.resulting_request_id,
                    history_entry.version,
                    history_entry.status.value,
                    history_entry.message,
                    json.dumps(history_entry.changed_fields),
                    json.dumps([c.model_dump(mode="json") for c in history_entry.changes]),
                    history_entry.summary,
                    history_entry.timestamp.isoformat(),
                    next_seq,
                ),
            )

            root_children: List[str] = json.loads(root_row["child_request_ids_json"] or "[]")
            if modified_record is not None:
                new_id = modified_record.request_id
                eff_profile_id = modified_record.profile_id or lineage_profile_id
                if parent_row["request_id"] == root_row["request_id"]:
                    if new_id not in root_children:
                        root_children.append(new_id)
                else:
                    parent_children: List[str] = json.loads(
                        parent_row["child_request_ids_json"] or "[]"
                    )
                    if new_id not in parent_children:
                        parent_children.append(new_id)
                    conn.execute(
                        "UPDATE trip_records SET child_request_ids_json = ? WHERE request_id = ?;",
                        (json.dumps(parent_children), parent_row["request_id"]),
                    )

                updated_resp = modified_record.response.model_copy(
                    deep=True, update={"profile_id": eff_profile_id}
                )
                new_stored = modified_record.model_copy(
                    deep=True,
                    update={
                        "profile_id": eff_profile_id,
                        "response": updated_resp,
                        "original_request_id": root_id,
                        "parent_request_id": parent_request_id,
                    },
                )
                self._upsert_record_in_tx(conn, new_stored)

            conn.execute(
                "UPDATE trip_records SET child_request_ids_json = ? WHERE request_id = ?;",
                (json.dumps(root_children), root_row["request_id"]),
            )

    def get_versions(self, request_id: str) -> List[StoredTripRecord]:
        with self._db.connection() as conn:
            anchor = conn.execute(
                "SELECT original_request_id, request_id FROM trip_records WHERE request_id = ?;",
                (request_id,),
            ).fetchone()
            if anchor is None:
                return []
            root_id = anchor["original_request_id"] or anchor["request_id"]
            history = self._load_history_for_root(conn, root_id)
            rows = conn.execute(
                """
                SELECT * FROM trip_records
                WHERE original_request_id = ?
                ORDER BY version ASC, created_at ASC;
                """,
                (root_id,),
            ).fetchall()
            return [self._row_to_record(r, history=history) for r in rows]

    def get_modification_history(self, request_id: str) -> List[TripModificationHistoryEntry]:
        with self._db.connection() as conn:
            anchor = conn.execute(
                "SELECT original_request_id, request_id FROM trip_records WHERE request_id = ?;",
                (request_id,),
            ).fetchone()
            if anchor is None:
                return []
            root_id = anchor["original_request_id"] or anchor["request_id"]
            return self._load_history_for_root(conn, root_id)

    def list_by_profile(self, profile_id: str) -> List[StoredTripRecord]:
        with self._db.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM trip_records
                WHERE profile_id = ?
                ORDER BY updated_at DESC, created_at DESC, version DESC;
                """,
                (profile_id,),
            ).fetchall()
            history_cache: Dict[str, List[TripModificationHistoryEntry]] = {}
            results: List[StoredTripRecord] = []
            for row in rows:
                root_id = row["original_request_id"] or row["request_id"]
                if root_id not in history_cache:
                    history_cache[root_id] = self._load_history_for_root(conn, root_id)
                results.append(self._row_to_record(row, history=history_cache[root_id]))
            return results

    def list_summaries_by_profile(
        self,
        profile_id: str,
        *,
        include_all_versions: bool = False,
    ) -> List[SavedTripSummary]:
        """Fetch lightweight trip summaries via a single SQL projection without decoding state_summary_json."""
        with self._db.connection() as conn:
            rows = conn.execute(
                """
                SELECT
                    t.request_id,
                    t.original_request_id,
                    t.parent_request_id,
                    t.profile_id,
                    t.version,
                    t.status,
                    t.source,
                    t.destination,
                    t.departure_date,
                    t.return_date,
                    t.trip_duration_days,
                    t.total_budget,
                    json_extract(t.response_json, '$.normalized_request.total_budget') AS json_total_budget,
                    t.currency,
                    t.created_at,
                    t.updated_at,
                    COALESCE(CAST(json_extract(t.response_json, '$.normalized_request.travelers') AS INTEGER), 1) AS travelers,
                    COALESCE(json_extract(t.response_json, '$.message'), '') AS summary_text,
                    EXISTS(
                        SELECT 1 FROM trip_modification_history m
                        WHERE m.original_request_id = t.original_request_id
                    ) AS has_mod_rows
                FROM trip_records t
                WHERE t.profile_id = ?
                ORDER BY t.updated_at DESC, t.created_at DESC, t.version DESC;
                """,
                (profile_id,),
            ).fetchall()

        grouped: Dict[str, List[Any]] = {}
        for row in rows:
            root_id = row["original_request_id"] or row["request_id"]
            grouped.setdefault(root_id, []).append(row)

        def _row_to_summary(
            row: Any,
            *,
            latest_version: int,
            versions_count: int,
        ) -> SavedTripSummary:
            root_id = row["original_request_id"] or row["request_id"]
            return SavedTripSummary(
                request_id=row["request_id"],
                original_request_id=root_id,
                parent_request_id=row["parent_request_id"],
                profile_id=row["profile_id"],
                version=int(row["version"]),
                latest_version=latest_version,
                versions_count=versions_count,
                status=row["status"],
                source=row["source"],
                destination=row["destination"],
                departure_date=date.fromisoformat(row["departure_date"]),
                return_date=date.fromisoformat(row["return_date"]),
                trip_duration_days=int(row["trip_duration_days"]),
                travelers=int(row["travelers"] or 1),
                total_budget=(
                    float(row["json_total_budget"])
                    if row["json_total_budget"] is not None
                    else (float(row["total_budget"]) if row["total_budget"] is not None else None)
                ),
                currency=CurrencyCode(row["currency"]),
                summary_text=row["summary_text"] or "",
                created_at=datetime.fromisoformat(row["created_at"]),
                updated_at=datetime.fromisoformat(row["updated_at"]),
                has_modifications=versions_count > 1 or bool(row["has_mod_rows"]),
            )

        summaries: List[SavedTripSummary] = []
        if include_all_versions:
            for row in rows:
                root_id = row["original_request_id"] or row["request_id"]
                lineage = grouped.get(root_id, [row])
                latest_ver = max((int(r["version"]) for r in lineage), default=int(row["version"]))
                summaries.append(
                    _row_to_summary(row, latest_version=latest_ver, versions_count=len(lineage))
                )
            return summaries

        for lineage in grouped.values():
            lineage_sorted = sorted(
                lineage,
                key=lambda r: (int(r["version"]), r["updated_at"]),
                reverse=True,
            )
            latest = lineage_sorted[0]
            summaries.append(
                _row_to_summary(
                    latest,
                    latest_version=int(latest["version"]),
                    versions_count=len(lineage_sorted),
                )
            )
        summaries.sort(key=lambda s: (s.updated_at, s.created_at, s.latest_version), reverse=True)
        return summaries

    def get_lineage(self, request_id: str) -> Optional[TripLineageResponse]:
        """Fetch version lineage and modification history in one connection without state_summary blobs."""
        with self._db.connection() as conn:
            anchor = conn.execute(
                "SELECT original_request_id, request_id, profile_id FROM trip_records WHERE request_id = ?;",
                (request_id,),
            ).fetchone()
            if anchor is None:
                return None

            root_id = anchor["original_request_id"] or anchor["request_id"]
            version_rows = conn.execute(
                """
                SELECT response_json, profile_id
                FROM trip_records
                WHERE original_request_id = ?
                ORDER BY version ASC, created_at ASC;
                """,
                (root_id,),
            ).fetchall()
            history = self._load_history_for_root(conn, root_id)

        versions: List[TravelPlanResponse] = []
        for row in version_rows:
            parsed = TravelPlanResponse.model_validate_json(row["response_json"])
            if row["profile_id"] != parsed.profile_id:
                parsed = parsed.model_copy(update={"profile_id": row["profile_id"]})
            versions.append(parsed)

        return TripLineageResponse(
            original_request_id=root_id,
            active_request_id=request_id,
            profile_id=anchor["profile_id"],
            versions=versions,
            modification_history=history,
            total_versions=len(versions),
        )

    def delete(self, request_id: str, *, delete_lineage: bool = False) -> List[str]:
        with self._db.transaction() as conn:
            target_row = conn.execute(
                "SELECT * FROM trip_records WHERE request_id = ?;",
                (request_id,),
            ).fetchone()
            if target_row is None:
                return []

            root_id = target_row["original_request_id"] or target_row["request_id"]
            lineage_rows = conn.execute(
                """
                SELECT * FROM trip_records
                WHERE original_request_id = ?
                ORDER BY version ASC, created_at ASC;
                """,
                (root_id,),
            ).fetchall()

            if delete_lineage or len(lineage_rows) <= 1:
                deleted_ids = [r["request_id"] for r in lineage_rows] or [request_id]
                conn.execute(
                    "DELETE FROM trip_records WHERE original_request_id = ?;",
                    (root_id,),
                )
                conn.execute(
                    "DELETE FROM trip_modification_history WHERE original_request_id = ?;",
                    (root_id,),
                )
                return deleted_ids

            conn.execute("DELETE FROM trip_records WHERE request_id = ?;", (request_id,))
            surviving_rows = [r for r in lineage_rows if r["request_id"] != request_id]
            new_root_id = surviving_rows[0]["request_id"] if request_id == root_id else root_id

            for row in surviving_rows:
                children = [
                    cid for cid in json.loads(row["child_request_ids_json"] or "[]") if cid != request_id
                ]
                parent_id = row["parent_request_id"]
                if row["request_id"] == new_root_id and request_id == root_id:
                    parent_id = None
                elif parent_id == request_id:
                    parent_id = target_row["parent_request_id"]
                conn.execute(
                    """
                    UPDATE trip_records
                    SET original_request_id = ?, parent_request_id = ?, child_request_ids_json = ?
                    WHERE request_id = ?;
                    """,
                    (new_root_id, parent_id, json.dumps(children), row["request_id"]),
                )

            conn.execute(
                """
                UPDATE trip_modification_history
                SET original_request_id = ?,
                    resulting_request_id = CASE
                        WHEN resulting_request_id = ? THEN NULL
                        ELSE resulting_request_id
                    END
                WHERE original_request_id = ?;
                """,
                (new_root_id, request_id, root_id),
            )
            return [request_id]

    def clear(self) -> None:
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM trip_modification_history;")
            conn.execute("DELETE FROM trip_records;")


@lru_cache
def get_trip_store() -> BaseTripStore:
    """Return singleton SQLite-backed trip store instance."""
    return SQLiteTripStore(get_database())
