import json
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple
from uuid import uuid4

from pydantic import ValidationError

from app.agents.registry import AgentRegistry
from app.graph import sanitize_sensitive_text
from app.schemas.clarification import ClarificationQuestion
from app.schemas.intent import PreservedIntentContext
from app.schemas.modification import (
    ModificationChangeEntry,
    TripModification,
    TripModificationExecuteRequest,
    TripModificationFieldStatus,
    TripModificationHistoryEntry,
    TripModificationRequest,
    TripModificationResponse,
    TripModificationStatus,
)
from app.schemas.trip import (
    CurrencyCode,
    TransportPreference,
    TravelPlanRequest,
    TravelPlanResponse,
    TravelPreference,
)
from app.services.llm.base import IntentExtractionError, IntentModelOutputError
from app.services.llm.gateway import LLMGateway
from app.services.llm.intent_extraction import parse_intent_json_output
from app.services.llm.intent_mapping import resolve_unambiguous_date_phrase
from app.services.trip_store import (
    BaseTripStore,
    StoredTripRecord,
    get_trip_store,
)

_PLAN_REQUEST_FIELDS: Tuple[str, ...] = tuple(TravelPlanRequest.model_fields.keys())
_ALL_MODIFICATION_FIELDS: Tuple[str, ...] = (
    "source",
    "destination",
    "departure_date",
    "return_date",
    "trip_duration_days",
    "duration_delta_days",
    "travelers",
    "total_budget",
    "currency",
    "transport_preference",
    "include_hotel_recommendations",
    "travel_preferences",
    "interests_and_activities",
    "accommodation_preferences",
    "constraints",
)


class TripNotFoundError(IntentExtractionError):
    """Raised when modifying a non-existent trip request_id."""

    status_code = 404
    category = "unavailable"
    retryable = False


class TripModificationConflictError(IntentExtractionError):
    """Raised when path request_id conflicts with request body."""

    status_code = 422
    category = "validation_error"
    retryable = False


def _serialize_plan_summary_for_prompt(response: TravelPlanResponse) -> str:
    """Build a compact credential-free summary of an existing FinalTripResponse."""
    summary: Dict[str, Any] = {
        "request_id": response.request_id,
        "status": response.status,
        "trip_duration_days": response.trip_duration_days,
        "message": response.message,
    }
    if response.final_response is not None:
        fr = response.final_response
        summary["summary_text"] = fr.summary_text
        if fr.budget is not None:
            summary["budget_status"] = fr.budget.status
            summary["budget_estimated"] = fr.budget.total_estimated
            summary["budget_currency"] = fr.budget.currency
        summary["unavailable_sections"] = [
            item.model_dump(mode="json") if hasattr(item, "model_dump") else str(item)
            for item in fr.unavailable_sections
        ]
    return json.dumps(summary, ensure_ascii=False)


def build_modification_extraction_messages(
    original_request: TravelPlanRequest,
    plan_response: TravelPlanResponse,
    message: str,
    *,
    reference_date: Optional[date] = None,
) -> List[Dict[str, str]]:
    """Construct strict JSON modification extraction prompt for cloud LLM providers."""
    allowed_currencies = ", ".join(c.value for c in CurrencyCode)
    allowed_transports = ", ".join(t.value for t in TransportPreference)
    allowed_prefs = ", ".join(p.value for p in TravelPreference)

    orig_req_json = json.dumps(original_request.model_dump(mode="json"), ensure_ascii=False)
    plan_summary_json = _serialize_plan_summary_for_prompt(plan_response)
    ref_line = (
        f"Explicit reference_date: {reference_date.isoformat()}."
        if reference_date is not None
        else "No reference_date provided."
    )

    system_prompt = (
        "You are TripMate AI's strict trip modification extractor.\n"
        "Compare the user's modification instruction against their existing trip request and summary.\n"
        "Return ONLY JSON conforming to the TripModification schema containing ONLY changes requested.\n\n"
        "Each field wrapper MUST be:\n"
        '{"status": "changed|unchanged|unresolved|conflicting", "value": <typed or null>, '
        '"raw_text": <string or null>, "notes": <string or null>}\n\n'
        "Rules:\n"
        "- Mark ONLY explicitly modified fields as status='changed' with typed non-null value.\n"
        "- Leave untouched fields omitted or status='unchanged' with value=null.\n"
        "- NEVER invent a new budget, preference, or date.\n"
        "- If the user says 'extend it by N days' or 'shorten by N days', set duration_delta_days "
        "(e.g. +2 or -1) or exact trip_duration_days.\n"
        "- If the user says 'make the trip cheaper' / 'lower cost' WITHOUT stating an exact amount, "
        "set `budget_optimization_requested: true` and `total_budget: "
        '{"status": "unresolved", "value": null, "raw_text": "make it cheaper", "notes": "No target budget specified."}`.\n'
        "- If an instruction is vague (e.g. 'next month', 'extend a bit'), mark status='unresolved' "
        "with value=null and raw_text.\n"
        "- If instructions contradict each other, mark conflicting fields with status='conflicting' "
        "and value=null, or output the literal conflicting fields so validation catches it.\n\n"
        "Allowed top-level keys:\n"
        "source, destination, departure_date (YYYY-MM-DD), return_date (YYYY-MM-DD), "
        "trip_duration_days (int), duration_delta_days (int), travelers (int 1..20), "
        f"total_budget (number >=0), currency ({allowed_currencies}), "
        f"transport_preference ({allowed_transports}), include_hotel_recommendations (bool), "
        f"travel_preferences (list from {allowed_prefs}), interests_and_activities (list[str]), "
        "accommodation_preferences (list[str]), constraints (list[str]), "
        "budget_optimization_requested (bool).\n\n"
        f"{ref_line}\n"
        f"Existing normalized request:\n{orig_req_json}\n\n"
        f"Current final plan summary:\n{plan_summary_json}\n"
        "Return ONLY valid JSON."
    )

    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": message},
    ]


def _serialize_field_value(value: Any) -> Any:
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, list):
        return [_serialize_field_value(v) for v in value]
    if hasattr(value, "value"):
        return value.value
    return value


def _compute_request_diff(
    original_req: TravelPlanRequest,
    updated_req: TravelPlanRequest,
    *,
    extra_changes: Optional[List[ModificationChangeEntry]] = None,
) -> Tuple[List[ModificationChangeEntry], List[str], List[str]]:
    changes: List[ModificationChangeEntry] = []
    changed_fields: List[str] = []
    unchanged_fields: List[str] = []

    for field_name in _PLAN_REQUEST_FIELDS:
        old_val = _serialize_field_value(getattr(original_req, field_name))
        new_val = _serialize_field_value(getattr(updated_req, field_name))
        if old_val != new_val:
            changes.append(
                ModificationChangeEntry(
                    field=field_name,
                    previous_value=old_val,
                    new_value=new_val,
                )
            )
            changed_fields.append(field_name)
        else:
            unchanged_fields.append(field_name)

    if extra_changes:
        for entry in extra_changes:
            if entry.field not in changed_fields:
                changes.append(entry)
                changed_fields.append(entry.field)

    return changes, changed_fields, unchanged_fields


def apply_trip_modification(
    original_record: StoredTripRecord,
    modification: TripModification,
    *,
    message: str,
    reference_date: Optional[date] = None,
    modification_id: Optional[str] = None,
    session_id: Optional[str] = None,
    modification_history: Optional[List[TripModificationHistoryEntry]] = None,
) -> TripModificationResponse:
    """Deterministically apply a validated TripModification onto an existing stored trip."""
    original_req = original_record.response.normalized_request
    orig_dep = original_req.departure_date
    orig_ret = original_req.return_date
    orig_dur = (orig_ret - orig_dep).days + 1
    root_id = original_record.original_request_id or original_record.request_id
    mod_id = modification_id or f"mod_{uuid4().hex[:12]}"
    created_at = datetime.now(timezone.utc)

    unresolved_instructions: List[str] = []
    conflicting_instructions: List[str] = []
    clarification_requirements: List[str] = []
    validation_errors: Dict[str, str] = {}
    warnings: List[str] = []
    clarification_question: Optional[ClarificationQuestion] = None

    def _add_clarification(target_field: str, question_text: str, reason: str) -> None:
        nonlocal clarification_question
        if clarification_question is None:
            clarification_question = ClarificationQuestion(
                target_field=target_field,
                question=question_text,
                reason=reason,  # type: ignore[arg-type]
            )

    # 1. Inspect explicit unresolved/conflicting markers from Qwen3 extraction
    resolved_dep_from_phrase: Optional[date] = None
    resolved_ret_from_phrase: Optional[date] = None

    for field_name in _ALL_MODIFICATION_FIELDS:
        mod_field = getattr(modification, field_name)
        if mod_field.status == TripModificationFieldStatus.CONFLICTING:
            desc = (
                f"{field_name}: {mod_field.notes or mod_field.raw_text or 'Conflicting modification instruction.'}"
            )
            conflicting_instructions.append(desc)
            validation_errors[field_name] = desc
            clarification_requirements.append(desc)
            _add_clarification(
                field_name,
                f"Conflicting instructions detected for '{field_name}'. Which exact value should we use?",
                "conflict",
            )
        elif mod_field.status == TripModificationFieldStatus.UNRESOLVED:
            if field_name == "departure_date":
                dt, _, reason = resolve_unambiguous_date_phrase(
                    "departure_date", mod_field.raw_text, reference_date
                )
                if dt is not None:
                    resolved_dep_from_phrase = dt
                    continue
                detail = reason or f"departure_date ('{mod_field.raw_text}') needs clarification."
            elif field_name == "return_date":
                dt, _, reason = resolve_unambiguous_date_phrase(
                    "return_date", mod_field.raw_text, reference_date
                )
                if dt is not None:
                    resolved_ret_from_phrase = dt
                    continue
                detail = reason or f"return_date ('{mod_field.raw_text}') needs clarification."
            else:
                detail = (
                    f"{field_name}"
                    + (f" ('{mod_field.raw_text}')" if mod_field.raw_text else "")
                    + (f": {mod_field.notes}" if mod_field.notes else " requires clarification.")
                )
            unresolved_instructions.append(detail)
            clarification_requirements.append(detail)

    # 2. Check "make it cheaper" budget optimization request without explicit target amount
    if (
        modification.budget_optimization_requested
        and modification.total_budget.status != TripModificationFieldStatus.CHANGED
    ):
        budget_desc = (
            f"{original_req.total_budget:g} {original_req.currency.value}"
            if original_req.total_budget is not None
            else "unset"
        )
        if "total_budget" not in modification.model_fields_set or modification.total_budget.status != TripModificationFieldStatus.UNRESOLVED:
            msg_note = (
                "Budget optimization requested without specifying a target budget amount; "
                f"preserving existing budget ({budget_desc})."
            )
            if msg_note not in unresolved_instructions:
                unresolved_instructions.append(msg_note)
                clarification_requirements.append(msg_note)
        budget_section = (
            original_record.response.final_response.budget
            if original_record.response.final_response is not None
            else None
        )
        savings_hint = ""
        if budget_section is not None and budget_section.recommendations:
            rec = budget_section.recommendations[0]
            savings_hint = f" Existing optimization option: {rec.title} — {rec.description}"
        warnings.append(
            f"Budget optimization requested without changing total_budget.{savings_hint}".strip()
        )
        clarify_prompt = (
            f"What target budget (currently {original_req.total_budget:g} "
            f"{original_req.currency.value}) would you like to aim for?"
            if original_req.total_budget is not None
            else f"What target budget in {original_req.currency.value} would you like to aim for (no budget cap is currently set)?"
        )
        _add_clarification(
            "total_budget",
            clarify_prompt,
            "unresolved",
        )

    # 3. Deterministic date & duration recalculation
    candidate_dep = orig_dep
    dep_changed = False
    if modification.departure_date.status == TripModificationFieldStatus.CHANGED and modification.departure_date.value is not None:
        candidate_dep = modification.departure_date.value
        dep_changed = True
    elif resolved_dep_from_phrase is not None:
        candidate_dep = resolved_dep_from_phrase
        dep_changed = True

    explicit_ret = (
        modification.return_date.value
        if modification.return_date.status == TripModificationFieldStatus.CHANGED
        else resolved_ret_from_phrase
    )
    ret_changed = explicit_ret is not None

    explicit_dur = (
        modification.trip_duration_days.value
        if modification.trip_duration_days.status == TripModificationFieldStatus.CHANGED
        else None
    )
    delta_dur = (
        modification.duration_delta_days.value
        if modification.duration_delta_days.status == TripModificationFieldStatus.CHANGED
        else None
    )

    target_dur: Optional[int] = None
    if explicit_dur is not None and delta_dur is not None:
        if orig_dur + delta_dur != explicit_dur:
            conflict_msg = (
                f"Requested duration ({explicit_dur} days) conflicts with "
                f"duration delta ({delta_dur:+d} days from {orig_dur} days)."
            )
            conflicting_instructions.append(conflict_msg)
            validation_errors["trip_duration_days"] = conflict_msg
            clarification_requirements.append(conflict_msg)
            _add_clarification("trip_duration_days", conflict_msg, "conflict")
        else:
            target_dur = explicit_dur
    elif explicit_dur is not None:
        target_dur = explicit_dur
    elif delta_dur is not None:
        target_dur = orig_dur + delta_dur
        if target_dur < 1:
            conflict_msg = (
                f"Shortening a {orig_dur}-day trip by {abs(delta_dur)} days results in "
                "fewer than 1 day."
            )
            conflicting_instructions.append(conflict_msg)
            validation_errors["trip_duration_days"] = conflict_msg
            clarification_requirements.append(conflict_msg)
            _add_clarification(
                "trip_duration_days",
                f"{conflict_msg} How many total days should the trip be?",
                "conflict",
            )

    candidate_ret = orig_ret
    if explicit_ret is not None and target_dur is not None:
        if explicit_ret < candidate_dep:
            conflict_msg = (
                f"Modified return_date ({explicit_ret.isoformat()}) precedes "
                f"departure_date ({candidate_dep.isoformat()})."
            )
            conflicting_instructions.append(conflict_msg)
            validation_errors["return_date"] = conflict_msg
            clarification_requirements.append(conflict_msg)
            _add_clarification("return_date", f"{conflict_msg} Which return date should we use?", "conflict")
        else:
            span_days = (explicit_ret - candidate_dep).days + 1
            if span_days != target_dur:
                conflict_msg = (
                    f"Modified dates ({candidate_dep.isoformat()} to {explicit_ret.isoformat()}, "
                    f"{span_days} days) conflict with requested trip duration ({target_dur} days)."
                )
                conflicting_instructions.append(conflict_msg)
                validation_errors["return_date"] = conflict_msg
                clarification_requirements.append(conflict_msg)
                _add_clarification(
                    "return_date",
                    f"{conflict_msg} Please clarify either the return date or the duration.",
                    "conflict",
                )
            else:
                candidate_ret = explicit_ret
    elif explicit_ret is not None:
        if explicit_ret < candidate_dep:
            conflict_msg = (
                f"Modified return_date ({explicit_ret.isoformat()}) precedes "
                f"departure_date ({candidate_dep.isoformat()})."
            )
            conflicting_instructions.append(conflict_msg)
            validation_errors["return_date"] = conflict_msg
            clarification_requirements.append(conflict_msg)
            _add_clarification("return_date", f"{conflict_msg} What return date would you like?", "conflict")
        else:
            candidate_ret = explicit_ret
    elif target_dur is not None:
        candidate_ret = candidate_dep + timedelta(days=target_dur - 1)
    elif dep_changed:
        # Preserve original trip duration deterministically when only departure_date moved
        candidate_ret = candidate_dep + timedelta(days=orig_dur - 1)
        if candidate_ret != orig_ret:
            warnings.append(
                f"Shifted return_date to {candidate_ret.isoformat()} to preserve the {orig_dur}-day trip duration."
            )

    # 4. Build candidate TravelPlanRequest dictionary applying ONLY explicitly changed fields
    candidate_data: Dict[str, Any] = original_req.model_dump(mode="python")
    candidate_data["departure_date"] = candidate_dep
    candidate_data["return_date"] = candidate_ret

    direct_fields = (
        "source",
        "destination",
        "travelers",
        "total_budget",
        "currency",
        "transport_preference",
        "include_hotel_recommendations",
        "travel_preferences",
    )
    for field_name in direct_fields:
        mod_field = getattr(modification, field_name)
        if mod_field.status == TripModificationFieldStatus.CHANGED and mod_field.value is not None:
            candidate_data[field_name] = mod_field.value

    new_dur = (candidate_ret - candidate_dep).days + 1
    extra_changes: List[ModificationChangeEntry] = []
    if new_dur != orig_dur:
        extra_changes.append(
            ModificationChangeEntry(
                field="trip_duration_days",
                previous_value=orig_dur,
                new_value=new_dur,
            )
        )

    preserved_context = PreservedIntentContext(
        trip_duration_days=new_dur,
        interests_and_activities=(
            list(modification.interests_and_activities.value)
            if modification.interests_and_activities.status == TripModificationFieldStatus.CHANGED
            and modification.interests_and_activities.value is not None
            else []
        ),
        accommodation_preferences=(
            list(modification.accommodation_preferences.value)
            if modification.accommodation_preferences.status == TripModificationFieldStatus.CHANGED
            and modification.accommodation_preferences.value is not None
            else []
        ),
        constraints=(
            list(modification.constraints.value)
            if modification.constraints.status == TripModificationFieldStatus.CHANGED
            and modification.constraints.value is not None
            else []
        ),
    )
    for ctx_field in ("interests_and_activities", "accommodation_preferences", "constraints"):
        mod_ctx = getattr(modification, ctx_field)
        if mod_ctx.status == TripModificationFieldStatus.CHANGED and mod_ctx.value is not None:
            extra_changes.append(
                ModificationChangeEntry(
                    field=ctx_field,
                    previous_value=None,
                    new_value=list(mod_ctx.value),
                )
            )

    history_list = (
        modification_history
        if modification_history is not None
        else original_record.modification_history
    )

    if clarification_question is None and unresolved_instructions:
        first_unresolved_field = next(
            (
                fname
                for fname in _ALL_MODIFICATION_FIELDS
                if getattr(modification, fname).status == TripModificationFieldStatus.UNRESOLVED
            ),
            "modification",
        )
        _add_clarification(
            first_unresolved_field,
            f"Please clarify: {unresolved_instructions[0]}",
            "unresolved",
        )

    # 5. Handle conflicts before attempting final request construction
    if conflicting_instructions or validation_errors:
        return TripModificationResponse(
            modification_id=mod_id,
            original_request_id=root_id,
            parent_request_id=original_record.request_id,
            resulting_request_id=None,
            version=original_record.version,
            status=TripModificationStatus.CONFLICT,
            ready_to_execute=False,
            original_request=original_req,
            modification=modification,
            changed_fields=[],
            changes=[],
            unchanged_fields=list(_PLAN_REQUEST_FIELDS),
            unresolved_instructions=[sanitize_sensitive_text(u) or u for u in unresolved_instructions],
            conflicting_instructions=[sanitize_sensitive_text(c) or c for c in conflicting_instructions],
            clarification_question=clarification_question,
            clarification_requirements=[sanitize_sensitive_text(r) or r for r in clarification_requirements],
            updated_request_preview=None,
            updated_plan=None,
            preserved_context=preserved_context,
            warnings=[sanitize_sensitive_text(w) or w for w in warnings],
            validation_errors={k: sanitize_sensitive_text(v) or v for k, v in validation_errors.items()},
            modification_history=history_list,
            session_id=session_id,
            created_at=created_at,
        )

    # 6. Validate candidate request via TravelPlanRequest Pydantic contract
    try:
        validated_req = TravelPlanRequest.model_validate(candidate_data)
    except ValidationError as exc:
        for err in exc.errors():
            loc = [str(part) for part in err.get("loc", ())]
            fkey = loc[0] if loc else "_request"
            msg = str(err.get("msg") or "Invalid modified travel request.")
            if msg.startswith("Value error, "):
                msg = msg[len("Value error, ") :]
            if fkey not in validation_errors:
                validation_errors[fkey] = sanitize_sensitive_text(msg) or msg
                clarification_requirements.append(f"{fkey}: {validation_errors[fkey]}")
        first_err_field, first_err_msg = next(iter(validation_errors.items()))
        _add_clarification(
            first_err_field,
            f"The requested modification is invalid ({first_err_msg}). How would you like to adjust '{first_err_field}'?",
            "conflict",
        )
        return TripModificationResponse(
            modification_id=mod_id,
            original_request_id=root_id,
            parent_request_id=original_record.request_id,
            resulting_request_id=None,
            version=original_record.version,
            status=TripModificationStatus.CONFLICT,
            ready_to_execute=False,
            original_request=original_req,
            modification=modification,
            changed_fields=[],
            changes=[],
            unchanged_fields=list(_PLAN_REQUEST_FIELDS),
            unresolved_instructions=[sanitize_sensitive_text(u) or u for u in unresolved_instructions],
            conflicting_instructions=list(validation_errors.values()),
            clarification_question=clarification_question,
            clarification_requirements=clarification_requirements,
            updated_request_preview=None,
            updated_plan=None,
            preserved_context=preserved_context,
            warnings=[sanitize_sensitive_text(w) or w for w in warnings],
            validation_errors=validation_errors,
            modification_history=history_list,
            session_id=session_id,
            created_at=created_at,
        )

    changes, changed_fields, unchanged_fields = _compute_request_diff(
        original_req,
        validated_req,
        extra_changes=extra_changes,
    )

    if unresolved_instructions:
        return TripModificationResponse(
            modification_id=mod_id,
            original_request_id=root_id,
            parent_request_id=original_record.request_id,
            resulting_request_id=None,
            version=original_record.version,
            status=TripModificationStatus.NEEDS_CLARIFICATION,
            ready_to_execute=False,
            original_request=original_req,
            modification=modification,
            changed_fields=changed_fields,
            changes=changes,
            unchanged_fields=unchanged_fields,
            unresolved_instructions=[sanitize_sensitive_text(u) or u for u in unresolved_instructions],
            conflicting_instructions=[],
            clarification_question=clarification_question,
            clarification_requirements=[sanitize_sensitive_text(r) or r for r in clarification_requirements],
            updated_request_preview=None,
            updated_plan=None,
            preserved_context=preserved_context,
            warnings=[sanitize_sensitive_text(w) or w for w in warnings],
            validation_errors={},
            modification_history=history_list,
            session_id=session_id,
            created_at=created_at,
        )

    if not changed_fields:
        no_change_msg = "No explicit modification was detected in your message."
        _add_clarification(
            "message",
            "Which detail of your trip would you like to change (dates, destination, budget, travelers, or transport)?",
            "unresolved",
        )
        return TripModificationResponse(
            modification_id=mod_id,
            original_request_id=root_id,
            parent_request_id=original_record.request_id,
            resulting_request_id=None,
            version=original_record.version,
            status=TripModificationStatus.NEEDS_CLARIFICATION,
            ready_to_execute=False,
            original_request=original_req,
            modification=modification,
            changed_fields=[],
            changes=[],
            unchanged_fields=unchanged_fields,
            unresolved_instructions=[no_change_msg],
            conflicting_instructions=[],
            clarification_question=clarification_question,
            clarification_requirements=[no_change_msg],
            updated_request_preview=None,
            updated_plan=None,
            preserved_context=preserved_context,
            warnings=[sanitize_sensitive_text(w) or w for w in warnings],
            validation_errors={},
            modification_history=history_list,
            session_id=session_id,
            created_at=created_at,
        )

    return TripModificationResponse(
        modification_id=mod_id,
        original_request_id=root_id,
        parent_request_id=original_record.request_id,
        resulting_request_id=None,
        version=original_record.version,
        status=TripModificationStatus.READY,
        ready_to_execute=True,
        original_request=original_req,
        modification=modification,
        changed_fields=changed_fields,
        changes=changes,
        unchanged_fields=unchanged_fields,
        unresolved_instructions=[],
        conflicting_instructions=[],
        clarification_question=None,
        clarification_requirements=[],
        updated_request_preview=validated_req,
        updated_plan=None,
        preserved_context=preserved_context,
        warnings=[sanitize_sensitive_text(w) or w for w in warnings],
        validation_errors={},
        modification_history=history_list,
        session_id=session_id,
        created_at=created_at,
    )


class TripModificationService:
    """Service extracting, previewing, and executing chat-based trip modifications."""

    def __init__(
        self,
        *,
        gateway: Optional[LLMGateway] = None,
        trip_store: Optional[BaseTripStore] = None,
    ) -> None:
        self._gateway = gateway
        self._trip_store = trip_store

    def _get_gateway(self) -> LLMGateway:
        return self._gateway or LLMGateway()

    def _get_store(self) -> BaseTripStore:
        return self._trip_store or get_trip_store()

    def _require_stored_trip(self, request_id: str) -> StoredTripRecord:
        record = self._get_store().get(request_id)
        if record is None:
            raise TripNotFoundError(f"Trip request '{request_id}' was not found.")
        return record

    @staticmethod
    def _parse_and_validate_modification(raw_content: str) -> TripModification:
        parsed = parse_intent_json_output(raw_content)
        try:
            return TripModification.model_validate(parsed)
        except ValidationError as exc:
            first_err = exc.errors()[0] if exc.errors() else {}
            loc = ".".join(str(part) for part in first_err.get("loc", ())) or "modification"
            msg = str(first_err.get("msg") or "Invalid trip modification schema.")
            if msg.startswith("Value error, "):
                msg = msg[len("Value error, ") :]
            raise IntentModelOutputError(
                f"Extracted modification failed schema validation at '{loc}': {msg}",
                category="validation_error",
            ) from exc

    async def extract_modification(
        self,
        original_record: StoredTripRecord,
        payload: TripModificationRequest,
    ) -> TripModification:
        """Use centralized cloud LLM gateway to extract structured TripModification delta."""
        gateway = self._get_gateway()
        messages = build_modification_extraction_messages(
            original_record.response.normalized_request,
            original_record.response,
            payload.message,
            reference_date=payload.reference_date,
        )
        modification, _completion = await gateway.complete_structured_json(
            messages,
            self._parse_and_validate_modification,
        )
        return modification

    async def preview_modification(
        self,
        request_id: str,
        payload: TripModificationRequest,
    ) -> TripModificationResponse:
        """Preview structured modification without executing LangGraph or travel providers."""
        if payload.request_id is not None and payload.request_id != request_id:
            raise TripModificationConflictError(
                f"Body request_id '{payload.request_id}' does not match path '{request_id}'."
            )

        original_record = self._require_stored_trip(request_id)
        modification = await self.extract_modification(original_record, payload)
        history = self._get_store().get_modification_history(request_id)
        return apply_trip_modification(
            original_record,
            modification,
            message=payload.message,
            reference_date=payload.reference_date,
            session_id=payload.session_id,
            modification_history=history,
        )

    async def execute_modification(
        self,
        request_id: str,
        payload: TripModificationExecuteRequest,
        *,
        run_workflow_fn: Callable[
            [TravelPlanRequest, Optional[AgentRegistry]], Any
        ],
        build_response_fn: Callable[
            [TravelPlanRequest, Mapping[str, Any]], Tuple[TravelPlanResponse, StoredTripRecord]
        ],
        workflow_registry: Optional[AgentRegistry] = None,
    ) -> TripModificationResponse:
        """Execute a validated trip modification and save a new linked trip version."""
        store = self._get_store()
        original_record = self._require_stored_trip(request_id)
        original_req = original_record.response.normalized_request
        root_id = original_record.original_request_id or original_record.request_id
        mod_id = f"mod_{uuid4().hex[:12]}"
        now = datetime.now(timezone.utc)

        if payload.modified_request is not None:
            modified_req = payload.modified_request
            orig_dur = (original_req.return_date - original_req.departure_date).days + 1
            new_dur = (modified_req.return_date - modified_req.departure_date).days + 1
            extra = (
                [
                    ModificationChangeEntry(
                        field="trip_duration_days",
                        previous_value=orig_dur,
                        new_value=new_dur,
                    )
                ]
                if new_dur != orig_dur
                else None
            )
            changes, changed_fields, unchanged_fields = _compute_request_diff(
                original_req,
                modified_req,
                extra_changes=extra,
            )
            mod_model = payload.modification or TripModification()
            preview_warnings: List[str] = []
            preserved_context = PreservedIntentContext(trip_duration_days=new_dur)
            mod_message = payload.message or "Confirmed modification preview"
        else:
            if payload.modification is not None:
                preview = apply_trip_modification(
                    original_record,
                    payload.modification,
                    message=payload.message or "Structured modification request",
                    reference_date=payload.reference_date,
                    modification_id=mod_id,
                    session_id=payload.session_id,
                    modification_history=store.get_modification_history(request_id),
                )
            else:
                preview = await self.preview_modification(
                    request_id,
                    TripModificationRequest(
                        request_id=request_id,
                        message=payload.message or "",
                        session_id=payload.session_id,
                        reference_date=payload.reference_date,
                    ),
                )

            if not preview.ready_to_execute or preview.updated_request_preview is None:
                return preview

            modified_req = preview.updated_request_preview
            changes = preview.changes
            changed_fields = preview.changed_fields
            unchanged_fields = preview.unchanged_fields
            mod_model = preview.modification
            preview_warnings = preview.warnings
            preserved_context = preview.preserved_context
            mod_message = payload.message or "Natural-language modification"

        versions = store.get_versions(root_id)
        next_version = (max((v.version for v in versions), default=original_record.version) + 1)

        try:
            final_state = await run_workflow_fn(modified_req, workflow_registry)
        except Exception as exc:
            safe_detail = sanitize_sensitive_text(str(exc)) or type(exc).__name__
            failed_entry = TripModificationHistoryEntry(
                modification_id=mod_id,
                timestamp=now,
                original_request_id=root_id,
                parent_request_id=request_id,
                resulting_request_id=None,
                version=original_record.version,
                status=TripModificationStatus.FAILED,
                message=sanitize_sensitive_text(mod_message) or mod_message,
                changed_fields=changed_fields,
                changes=changes,
                summary=f"Modification workflow failed ({type(exc).__name__}); original plan preserved.",
            )
            store.record_modification(request_id, failed_entry, modified_record=None)
            updated_history = store.get_modification_history(root_id)
            return TripModificationResponse(
                modification_id=mod_id,
                original_request_id=root_id,
                parent_request_id=request_id,
                resulting_request_id=None,
                version=original_record.version,
                status=TripModificationStatus.FAILED,
                ready_to_execute=False,
                original_request=original_req,
                modification=mod_model,
                changed_fields=changed_fields,
                changes=changes,
                unchanged_fields=unchanged_fields,
                updated_request_preview=modified_req,
                updated_plan=None,
                preserved_context=preserved_context,
                warnings=preview_warnings,
                validation_errors={
                    "workflow": f"Modified workflow failed safely ({safe_detail}); original plan '{request_id}' was preserved."
                },
                modification_history=updated_history,
                session_id=payload.session_id,
                created_at=now,
            )

        updated_response, base_new_record = build_response_fn(modified_req, final_state)

        if updated_response.status == "failed":
            failed_entry = TripModificationHistoryEntry(
                modification_id=mod_id,
                timestamp=now,
                original_request_id=root_id,
                parent_request_id=request_id,
                resulting_request_id=None,
                version=original_record.version,
                status=TripModificationStatus.FAILED,
                message=sanitize_sensitive_text(mod_message) or mod_message,
                changed_fields=changed_fields,
                changes=changes,
                summary="Modified trip workflow ended in failed status; original plan preserved.",
            )
            store.record_modification(request_id, failed_entry, modified_record=None)
            updated_history = store.get_modification_history(root_id)
            return TripModificationResponse(
                modification_id=mod_id,
                original_request_id=root_id,
                parent_request_id=request_id,
                resulting_request_id=None,
                version=original_record.version,
                status=TripModificationStatus.FAILED,
                ready_to_execute=False,
                original_request=original_req,
                modification=mod_model,
                changed_fields=changed_fields,
                changes=changes,
                unchanged_fields=unchanged_fields,
                updated_request_preview=modified_req,
                updated_plan=updated_response,
                preserved_context=preserved_context,
                warnings=[*preview_warnings, *updated_response.warnings],
                validation_errors={"workflow": updated_response.message},
                modification_history=updated_history,
                session_id=payload.session_id,
                created_at=now,
            )

        exec_status = (
            TripModificationStatus.COMPLETED_WITH_WARNINGS
            if updated_response.status == "completed_with_warnings"
            else TripModificationStatus.COMPLETED
        )
        new_record = base_new_record.model_copy(
            deep=True,
            update={
                "version": next_version,
                "original_request_id": root_id,
                "parent_request_id": request_id,
            },
        )
        success_entry = TripModificationHistoryEntry(
            modification_id=mod_id,
            timestamp=now,
            original_request_id=root_id,
            parent_request_id=request_id,
            resulting_request_id=updated_response.request_id,
            version=next_version,
            status=exec_status,
            message=sanitize_sensitive_text(mod_message) or mod_message,
            changed_fields=changed_fields,
            changes=changes,
            summary=f"Created trip version {next_version} ({updated_response.request_id}) updating: {', '.join(changed_fields) or 'parameters'}.",
        )
        store.record_modification(request_id, success_entry, modified_record=new_record)
        updated_history = store.get_modification_history(root_id)

        combined_warnings = list(dict.fromkeys([*preview_warnings, *updated_response.warnings]))
        return TripModificationResponse(
            modification_id=mod_id,
            original_request_id=root_id,
            parent_request_id=request_id,
            resulting_request_id=updated_response.request_id,
            version=next_version,
            status=exec_status,
            ready_to_execute=True,
            original_request=original_req,
            modification=mod_model,
            changed_fields=changed_fields,
            changes=changes,
            unchanged_fields=unchanged_fields,
            updated_request_preview=modified_req,
            updated_plan=updated_response,
            preserved_context=preserved_context,
            warnings=combined_warnings,
            validation_errors={},
            modification_history=updated_history,
            session_id=payload.session_id,
            created_at=now,
        )

