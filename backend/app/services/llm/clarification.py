import json
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Tuple
from uuid import uuid4

from pydantic import ValidationError

from app.graph.agent_nodes import sanitize_sensitive_text
from app.schemas.clarification import (
    ClarificationQuestion,
    ClarificationReplyRequest,
    ClarificationSession,
    ClarificationSessionResponse,
    ClarificationStartRequest,
    ClarificationTurn,
)
from app.schemas.intent import (
    FieldExtractionStatus,
    TravelIntent,
    TravelIntentPreviewRequest,
    TravelIntentPreviewResponse,
    TravelIntentRequest,
)
from app.schemas.profile import UserTravelProfile
from app.schemas.trip import CurrencyCode, TransportPreference, TravelPreference
from app.services.clarification_store import (
    BaseClarificationSessionStore,
    get_clarification_session_store,
)
from app.services.profile_context import (
    apply_profile_context_to_intent,
    enrich_preserved_context_with_profile,
)
from app.services.profile_store import (
    BaseTravelProfileStore,
    ProfileNotFoundError,
    get_travel_profile_store,
)
from app.services.llm.base import IntentExtractionError, IntentModelOutputError, LLMCompletionResult
from app.services.llm.gateway import LLMGateway
from app.services.llm.intent_extraction import (
    IntentExtractionService,
    parse_intent_deterministically,
    parse_intent_json_output,
)
from app.services.llm.intent_mapping import map_intent_to_travel_request

_QUESTION_PRIORITY_ORDER: Tuple[str, ...] = (
    "destination",
    "source",
    "departure_date",
    "return_date",
    "travelers",
    "total_budget",
    "travel_preferences",
)


class ClarificationSessionNotFoundError(IntentExtractionError):
    """Raised when a clarification session_id does not exist."""

    status_code = 404
    category = "unavailable"
    retryable = False


class ClarificationSessionExpiredError(IntentExtractionError):
    """Raised when replying to an expired clarification session."""

    status_code = 410
    category = "unavailable"
    retryable = False

    def __init__(self, session_response: ClarificationSessionResponse) -> None:
        super().__init__(
            "Clarification session has expired. Please start a new session.",
            status_code=410,
            category="unavailable",
            retryable=False,
        )
        self.session_response = session_response


def _format_question_for_field(
    field_name: str,
    intent: TravelIntent,
    *,
    reason: str = "missing",
    conflict_detail: Optional[str] = None,
) -> ClarificationQuestion:
    if reason == "conflict" and conflict_detail:
        if field_name == "trip_duration_days":
            return ClarificationQuestion(
                target_field="return_date",
                question=f"{conflict_detail} Which return date or trip duration should we use?",
                reason="conflict",
            )
        if field_name == "departure_date":
            return ClarificationQuestion(
                target_field="departure_date",
                question=f"{conflict_detail} Please provide a future departure date (YYYY-MM-DD).",
                reason="conflict",
            )
        if field_name == "return_date":
            return ClarificationQuestion(
                target_field="return_date",
                question=f"{conflict_detail} What return date (YYYY-MM-DD) would you like?",
                reason="conflict",
            )
        if field_name in ("source", "destination"):
            return ClarificationQuestion(
                target_field=field_name,
                question=f"{conflict_detail} Please clarify distinct origin and destination cities.",
                reason="conflict",
            )
        return ClarificationQuestion(
            target_field=field_name,
            question=f"{conflict_detail} Please clarify this detail.",
            reason="conflict",
        )

    if field_name == "destination":
        if intent.destination.status == FieldExtractionStatus.UNRESOLVED and intent.destination.raw_text:
            return ClarificationQuestion(
                target_field="destination",
                question=(
                    f"You mentioned '{intent.destination.raw_text}' as your destination—"
                    "which specific city or airport would you like to visit?"
                ),
                reason="unresolved",
            )
        return ClarificationQuestion(
            target_field="destination",
            question="Where would you like to travel to?",
            reason="missing",
        )

    if field_name == "source":
        if intent.source.status == FieldExtractionStatus.UNRESOLVED and intent.source.raw_text:
            return ClarificationQuestion(
                target_field="source",
                question=(
                    f"You mentioned '{intent.source.raw_text}' as your origin—"
                    "which specific city or airport will you depart from?"
                ),
                reason="unresolved",
            )
        return ClarificationQuestion(
            target_field="source",
            question="Where will you be departing from (city or airport)?",
            reason="missing",
        )

    if field_name == "departure_date":
        if intent.departure_date.status == FieldExtractionStatus.UNRESOLVED and intent.departure_date.raw_text:
            return ClarificationQuestion(
                target_field="departure_date",
                question=(
                    f"You mentioned '{intent.departure_date.raw_text}' for departure—"
                    "what specific departure date (YYYY-MM-DD) would you like?"
                ),
                reason="unresolved",
            )
        return ClarificationQuestion(
            target_field="departure_date",
            question="What date would you like to depart (YYYY-MM-DD)?",
            reason="missing",
        )

    if field_name == "return_date":
        if intent.return_date.status == FieldExtractionStatus.UNRESOLVED and intent.return_date.raw_text:
            return ClarificationQuestion(
                target_field="return_date",
                question=(
                    f"You mentioned '{intent.return_date.raw_text}' for your return—"
                    "what specific return date (YYYY-MM-DD) or trip duration works for you?"
                ),
                reason="unresolved",
            )
        return ClarificationQuestion(
            target_field="return_date",
            question="What is your return date (YYYY-MM-DD), or how many days will the trip be?",
            reason="missing",
        )

    if field_name == "travelers":
        if intent.travelers.status == FieldExtractionStatus.UNRESOLVED and intent.travelers.raw_text:
            return ClarificationQuestion(
                target_field="travelers",
                question=(
                    f"You mentioned '{intent.travelers.raw_text}'—"
                    "how many total travelers will be going?"
                ),
                reason="unresolved",
            )
        return ClarificationQuestion(
            target_field="travelers",
            question="How many travelers will be going?",
            reason="missing",
        )

    if field_name == "total_budget":
        currency_hint = ""
        if (
            intent.currency.status == FieldExtractionStatus.EXTRACTED
            and intent.currency.value is not None
        ):
            currency_hint = f" in {intent.currency.value.value}"
        return ClarificationQuestion(
            target_field="total_budget",
            question=(
                f"You mentioned '{intent.total_budget.raw_text}' — what approximate total budget{currency_hint}"
                " would you like to aim for, or would you prefer no budget cap?"
                if intent.total_budget.status == FieldExtractionStatus.UNRESOLVED
                and intent.total_budget.raw_text
                else f"What is your approximate total budget for the trip{currency_hint}"
                " (optional — or say no budget limit)?"
            ),
            reason="unresolved"
            if intent.total_budget.status == FieldExtractionStatus.UNRESOLVED
            else "missing",
        )

    if field_name == "travel_preferences":
        return ClarificationQuestion(
            target_field="travel_preferences",
            question=(
                "What kind of trip experiences would you like prioritized (optional: "
                "Beaches, Sightseeing, Adventure, Relaxation, Heritage & Culture, "
                "Local Food, Nature & Wildlife, Nightlife, Shopping, Family Friendly)?"
            ),
            reason="unresolved"
            if intent.travel_preferences.status == FieldExtractionStatus.UNRESOLVED
            else "missing",
        )

    return ClarificationQuestion(
        target_field=field_name,
        question=f"Please provide or clarify '{field_name}'.",
        reason="missing",
    )


def select_next_clarification_question(
    intent: TravelIntent,
    preview: TravelIntentPreviewResponse,
) -> Optional[ClarificationQuestion]:
    """Generate one focused clarification question prioritizing conflicts and required fields."""
    if preview.ready and not preview.validation_errors:
        return None

    if preview.validation_errors:
        first_field, first_msg = next(iter(preview.validation_errors.items()))
        return _format_question_for_field(
            first_field,
            intent,
            reason="conflict",
            conflict_detail=first_msg,
        )

    needed = set(preview.missing_required_fields) | set(preview.unresolved_fields)
    for field_name in _QUESTION_PRIORITY_ORDER:
        if field_name in needed:
            return _format_question_for_field(field_name, intent)

    if preview.missing_required_fields:
        return _format_question_for_field(preview.missing_required_fields[0], intent)
    if preview.unresolved_fields:
        return _format_question_for_field(preview.unresolved_fields[0], intent)
    return None


def build_followup_extraction_messages(
    accumulated_intent: TravelIntent,
    current_question: Optional[ClarificationQuestion],
    answer: str,
    *,
    reference_date: Optional[date] = None,
) -> List[Dict[str, str]]:
    """Build strict prompt messages for interpreting a follow-up clarification answer."""
    allowed_currencies = ", ".join(c.value for c in CurrencyCode)
    allowed_transports = ", ".join(t.value for t in TransportPreference)
    allowed_prefs = ", ".join(p.value for p in TravelPreference)

    intent_snapshot = json.dumps(accumulated_intent.model_dump(mode="json"), ensure_ascii=False)
    question_context = (
        f"Asked target field: '{current_question.target_field}'\nQuestion asked: {current_question.question}"
        if current_question is not None
        else "No specific question was active; the user is refining or adding travel details."
    )
    ref_line = (
        f"Explicit reference_date: {reference_date.isoformat()}."
        if reference_date is not None
        else "No reference_date provided."
    )

    system_prompt = (
        "You are TripMate AI's strict follow-up intent updater.\n"
        "Interpret the user's latest answer in context of the current question and accumulated intent.\n"
        "Return ONLY a JSON object containing ONLY the TravelIntent fields that are newly provided, "
        "clarified, or explicitly changed by the user's follow-up reply.\n\n"
        "Rules:\n"
        "- Do NOT emit unchanged fields unless the user explicitly changed them.\n"
        "- Do NOT overwrite existing facts unless the user explicitly states a new value.\n"
        "- Never guess or invent missing values.\n"
        "- If the user's answer is vague/ambiguous (e.g., 'next month', 'my family', 'maybe soon'), "
        'return {"status": "unresolved", "value": null, "raw_text": "<phrase>", "notes": "<why>"}.\n'
        "- Every field entry MUST follow: "
        '{"status": "extracted|unresolved", "value": <typed or null>, "raw_text": <string or null>, "confidence": <0..1 or null>, "notes": <string or null>}.\n'
        f"- Allowed currencies: {allowed_currencies}\n"
        f"- Allowed transport_preference: {allowed_transports}\n"
        f"- Allowed travel_preferences: {allowed_prefs}\n"
        f"{ref_line}\n\n"
        f"Current accumulated intent JSON:\n{intent_snapshot}\n\n"
        f"{question_context}\n"
        "Return ONLY valid JSON."
    )

    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": answer},
    ]


_FOLLOWUP_STATUS_ALIASES: Dict[str, str] = {
    "extracted": "extracted",
    "provided": "extracted",
    "confirmed": "extracted",
    "present": "extracted",
    "resolved": "extracted",
    "valid": "extracted",
    "found": "extracted",
    "updated": "extracted",
    "specified": "extracted",
    "given": "extracted",
    "unresolved": "unresolved",
    "ambiguous": "unresolved",
    "vague": "unresolved",
    "unclear": "unresolved",
    "relative": "unresolved",
    "needs_clarification": "unresolved",
    "unspecified": "unspecified",
    "open": "unspecified",
    "flexible": "unspecified",
    "not_specified": "unspecified",
    "missing": "missing",
    "none": "missing",
    "null": "missing",
    "empty": "missing",
    "absent": "missing",
    "unknown": "missing",
    "not_found": "missing",
    "unavailable": "missing",
}


def _coerce_followup_field_payload(raw_field_val: Any) -> Any:
    """Normalize minor LLM status/shape variations before strict TravelIntent validation."""
    if not isinstance(raw_field_val, dict):
        if raw_field_val is None:
            return {"status": "missing", "value": None}
        return {"status": "extracted", "value": raw_field_val}

    coerced = dict(raw_field_val)
    raw_status = str(coerced.get("status") or "").strip().lower()
    mapped_status = _FOLLOWUP_STATUS_ALIASES.get(raw_status)
    if mapped_status is None:
        mapped_status = "extracted" if coerced.get("value") is not None else "missing"
    coerced["status"] = mapped_status
    if mapped_status != "extracted":
        coerced["value"] = None
    return coerced


def _validate_and_merge_intent_delta(
    current_intent: TravelIntent,
    parsed_delta: Dict[str, Any],
    target_field: Optional[str] = None,
) -> Tuple[TravelIntent, Dict[str, str]]:
    """Validate delta fields via TravelIntent and safely merge without losing unrelated fields."""
    valid_field_names = set(TravelIntent.model_fields.keys())
    metadata_keys = {"status", "value", "raw_text", "confidence", "notes"}

    if (
        target_field
        and target_field in valid_field_names
        and parsed_delta
        and not any(k in valid_field_names for k in parsed_delta.keys())
        and set(parsed_delta.keys()).issubset(metadata_keys)
    ):
        parsed_delta = {target_field: parsed_delta}

    unknown_keys = [k for k in parsed_delta.keys() if k not in valid_field_names]
    if unknown_keys:
        raise IntentModelOutputError(
            f"Follow-up extraction returned unsupported field(s): {', '.join(unknown_keys)}.",
            category="validation_error",
        )

    validated_updates: Dict[str, Any] = {}
    for field_name, raw_field_val in parsed_delta.items():
        normalized_field_val = _coerce_followup_field_payload(raw_field_val)
        try:
            validated_single = TravelIntent.model_validate({field_name: normalized_field_val})
        except ValidationError as exc:
            first_err = exc.errors()[0] if exc.errors() else {}
            msg = str(first_err.get("msg") or f"Invalid value for '{field_name}'.")
            if msg.startswith("Value error, "):
                msg = msg[len("Value error, ") :]
            raise IntentModelOutputError(
                f"Follow-up intent failed validation at '{field_name}': {msg}",
                category="validation_error",
            ) from exc

        extracted_field = getattr(validated_single, field_name)
        if extracted_field.status == FieldExtractionStatus.EXTRACTED:
            validated_updates[field_name] = extracted_field.model_dump(mode="python")
        elif (
            extracted_field.status == FieldExtractionStatus.UNRESOLVED
            and extracted_field.raw_text
        ):
            validated_updates[field_name] = extracted_field.model_dump(mode="python")

    if (
        target_field in {"return_date", "departure_date"}
        and "return_date" in validated_updates
        and validated_updates["return_date"].get("status") == "extracted"
        and current_intent.trip_duration_days.status == FieldExtractionStatus.EXTRACTED
        and "trip_duration_days" not in validated_updates
    ):
        validated_updates["trip_duration_days"] = {
            "status": "missing",
            "value": None,
            "raw_text": None,
            "confidence": None,
            "notes": None,
        }

    if not validated_updates:
        return current_intent, {}

    merged_payload = current_intent.model_dump(mode="python")
    merged_payload.update(validated_updates)

    try:
        merged_intent = TravelIntent.model_validate(merged_payload)
        return merged_intent, {}
    except ValidationError as exc:
        # Cross-field contradiction (e.g., new return_date < existing departure_date, or source == destination)
        conflicts: Dict[str, str] = {}
        for err in exc.errors():
            msg = str(err.get("msg") or "Contradictory travel detail provided.")
            if msg.startswith("Value error, "):
                msg = msg[len("Value error, ") :]
            lowered = msg.lower()
            if "return date" in lowered:
                key = "return_date"
            elif "destination" in lowered and "source" in lowered:
                key = "destination" if "destination" in validated_updates else "source"
            else:
                key = next(iter(validated_updates.keys()), "_intent")
            conflicts[key] = sanitize_sensitive_text(msg) or msg
        return current_intent, conflicts


def _session_to_response(session: ClarificationSession) -> ClarificationSessionResponse:
    return ClarificationSessionResponse(
        session_id=session.session_id,
        status=session.status,
        provider=session.provider,
        model_id=session.model_id,
        fallback_used=session.fallback_used,
        original_query=session.original_query,
        accumulated_intent=session.accumulated_intent,
        conversation_history=session.conversation_history,
        current_question=session.current_question,
        missing_required_fields=session.missing_required_fields,
        unresolved_fields=session.unresolved_fields,
        unspecified_fields=session.unspecified_fields,
        ready=session.ready,
        travel_request=session.travel_request,
        preserved_context=session.preserved_context,
        date_resolution=session.date_resolution,
        warnings=session.warnings,
        validation_errors=session.validation_errors,
        reference_date=session.reference_date,
        profile_id=session.profile_id,
        created_at=session.created_at,
        updated_at=session.updated_at,
        expires_at=session.expires_at,
    )


class ClarificationService:
    """Multi-turn clarification workflow using centralized cloud LLM gateway and deterministic mapping."""

    def __init__(
        self,
        *,
        gateway: Optional[LLMGateway] = None,
        extraction_service: Optional[IntentExtractionService] = None,
        session_store: Optional[BaseClarificationSessionStore] = None,
        profile_store: Optional[BaseTravelProfileStore] = None,
    ) -> None:
        self._gateway = gateway
        self._extraction_service = extraction_service
        self._session_store = session_store
        self._profile_store = profile_store

    def _get_gateway(self) -> LLMGateway:
        return self._gateway or LLMGateway()

    def _get_extraction_service(self) -> IntentExtractionService:
        if self._extraction_service is not None:
            return self._extraction_service
        if self._gateway is not None:
            return IntentExtractionService(gateway=self._gateway)
        return IntentExtractionService()

    def _get_store(self) -> BaseClarificationSessionStore:
        return self._session_store or get_clarification_session_store()

    def _get_profile_store(self) -> BaseTravelProfileStore:
        return self._profile_store or get_travel_profile_store()

    def _resolve_optional_profile(
        self,
        profile_id: Optional[str],
        *,
        strict: bool = True,
    ) -> Optional[UserTravelProfile]:
        if not profile_id:
            return None
        profile = self._get_profile_store().get(profile_id)
        if profile is None and strict:
            raise ProfileNotFoundError(f"Travel profile '{profile_id}' was not found.")
        return profile

    def _evaluate_session_state(
        self,
        *,
        intent: TravelIntent,
        reference_date: Optional[date],
        contradictions: Optional[Dict[str, str]] = None,
        profile: Optional[UserTravelProfile] = None,
        apply_profile_fields: bool = False,
    ) -> Tuple[TravelIntent, TravelIntentPreviewResponse, Optional[ClarificationQuestion]]:
        working_intent = intent
        if profile is not None and apply_profile_fields:
            preview = map_intent_to_travel_request(
                TravelIntentPreviewRequest(intent=intent, reference_date=reference_date),
                profile=profile,
            )
            working_intent, _, _, _ = apply_profile_context_to_intent(intent, profile)
        else:
            preview = map_intent_to_travel_request(
                TravelIntentPreviewRequest(intent=intent, reference_date=reference_date)
            )
            if profile is not None:
                _, _, _, profile_meta = apply_profile_context_to_intent(intent, profile)
                preview = preview.model_copy(
                    update={
                        "preserved_context": enrich_preserved_context_with_profile(
                            preview.preserved_context,
                            profile_meta,
                        )
                    }
                )
        if contradictions:
            merged_errors = {**preview.validation_errors, **contradictions}
            preview = preview.model_copy(
                update={
                    "status": "validation_error",
                    "ready": False,
                    "travel_request": None,
                    "validation_errors": merged_errors,
                }
            )
        next_question = select_next_clarification_question(working_intent, preview)
        return working_intent, preview, next_question

    async def start_session(
        self,
        payload: ClarificationStartRequest,
    ) -> ClarificationSessionResponse:
        """Create a new clarification session from an initial natural-language travel request."""
        profile = self._resolve_optional_profile(payload.profile_id, strict=True)

        extraction_service = self._get_extraction_service()
        extracted = await extraction_service.extract_intent(
            TravelIntentRequest(query=payload.query, reference_date=payload.reference_date),
            allow_deterministic_fallback=(self._gateway is None),
        )
        if extracted.extracted_intent is None:
            raise IntentModelOutputError(
                "Initial intent extraction did not produce a structured TravelIntent.",
                category="validation_error",
            )

        store = self._get_store()
        now = store.now()
        expires_at = now + timedelta(seconds=store.ttl_seconds)
        session_id = f"clarify_{uuid4().hex[:12]}"

        working_intent, preview, next_question = self._evaluate_session_state(
            intent=extracted.extracted_intent,
            reference_date=payload.reference_date,
            profile=profile,
            apply_profile_fields=True,
        )
        is_ready = bool(preview.ready and not preview.validation_errors)
        status_value = "ready" if is_ready else "collecting"

        history: List[ClarificationTurn] = [
            ClarificationTurn(
                role="user",
                content=payload.query,
                target_field=None,
                timestamp=now,
            )
        ]
        if next_question is not None:
            history.append(
                ClarificationTurn(
                    role="assistant",
                    content=next_question.question,
                    target_field=next_question.target_field,
                    timestamp=now,
                )
            )

        combined_warnings = list(dict.fromkeys([*extracted.warnings, *preview.warnings]))

        session = ClarificationSession(
            session_id=session_id,
            original_query=payload.query,
            accumulated_intent=working_intent,
            conversation_history=history,
            current_question=next_question,
            missing_required_fields=preview.missing_required_fields,
            unresolved_fields=preview.unresolved_fields,
            unspecified_fields=preview.unspecified_fields,
            status=status_value,
            ready=is_ready,
            created_at=now,
            updated_at=now,
            expires_at=expires_at,
            reference_date=payload.reference_date,
            profile_id=payload.profile_id,
            provider=extracted.provider,
            model_id=extracted.model_id,
            fallback_used=extracted.fallback_used,
            travel_request=preview.travel_request if is_ready else None,
            preserved_context=preview.preserved_context,
            date_resolution=preview.date_resolution,
            warnings=combined_warnings,
            validation_errors=preview.validation_errors,
        )
        store.save(session)
        return _session_to_response(session)

    def get_session(self, session_id: str) -> ClarificationSessionResponse:
        """Retrieve current session state by session_id, raising 404 if unknown."""
        store = self._get_store()
        session = store.get(session_id)
        if session is None:
            raise ClarificationSessionNotFoundError(
                f"Clarification session '{session_id}' was not found."
            )
        return _session_to_response(session)

    async def reply_to_session(
        self,
        session_id: str,
        payload: ClarificationReplyRequest,
    ) -> ClarificationSessionResponse:
        """Process a user's follow-up clarification answer and re-evaluate session readiness."""
        store = self._get_store()
        session = store.get(session_id)
        if session is None:
            raise ClarificationSessionNotFoundError(
                f"Clarification session '{session_id}' was not found."
            )

        if session.status == "expired":
            raise ClarificationSessionExpiredError(_session_to_response(session))

        active_reference_date = (
            payload.reference_date
            if payload.reference_date is not None
            else session.reference_date
        )

        gateway = self._get_gateway()
        messages = build_followup_extraction_messages(
            session.accumulated_intent,
            session.current_question,
            payload.answer,
            reference_date=active_reference_date,
        )

        def _parse_and_merge(
            raw_content: str,
        ) -> Tuple[TravelIntent, Dict[str, str]]:
            parsed_delta = parse_intent_json_output(raw_content)
            return _validate_and_merge_intent_delta(
                session.accumulated_intent,
                parsed_delta,
                target_field=session.current_question.target_field if session.current_question else None,
            )

        try:
            (merged_intent, contradictions), completion = await gateway.complete_structured_json(
                messages,
                _parse_and_merge,
            )
        except IntentExtractionError:
            if self._gateway is not None:
                raise
            parsed_fallback = parse_intent_deterministically(
                payload.answer,
                reference_date=active_reference_date,
            )
            delta_dict: Dict[str, Any] = {}
            for fname in TravelIntent.model_fields.keys():
                fval = getattr(parsed_fallback, fname)
                if fval.status == FieldExtractionStatus.EXTRACTED:
                    delta_dict[fname] = fval.model_dump(mode="python")

            target_field = session.current_question.target_field if session.current_question else None
            if target_field and target_field not in delta_dict:
                ans = payload.answer.strip()
                if ans:
                    if target_field in {"source", "destination"}:
                        delta_dict[target_field] = {"status": "extracted", "value": ans}
                    elif target_field == "travelers" and ans.isdigit():
                        delta_dict["travelers"] = {"status": "extracted", "value": int(ans)}

            merged_intent, contradictions = _validate_and_merge_intent_delta(
                session.accumulated_intent,
                delta_dict,
                target_field=target_field,
            )
            completion = LLMCompletionResult(
                provider_id="local_parser",
                model_id="deterministic_fallback",
                content="{}",
                fallback_used=True,
                attempts=[],
            )

        now = store.now()
        profile = self._resolve_optional_profile(session.profile_id, strict=False)
        working_intent, preview, next_question = self._evaluate_session_state(
            intent=merged_intent,
            reference_date=active_reference_date,
            contradictions=contradictions or None,
            profile=profile,
            apply_profile_fields=False,
        )
        if session.preserved_context.profile_applied_fields and profile is not None:
            preview = preview.model_copy(
                update={
                    "preserved_context": preview.preserved_context.model_copy(
                        update={
                            "profile_applied_fields": list(
                                session.preserved_context.profile_applied_fields
                            )
                        }
                    )
                }
            )
        is_ready = bool(preview.ready and not preview.validation_errors)
        status_value = "ready" if is_ready else "collecting"

        target_field = (
            session.current_question.target_field
            if session.current_question is not None
            else None
        )
        updated_history = [
            *session.conversation_history,
            ClarificationTurn(
                role="user",
                content=payload.answer,
                target_field=target_field,
                timestamp=now,
            ),
        ]
        if next_question is not None:
            updated_history.append(
                ClarificationTurn(
                    role="assistant",
                    content=next_question.question,
                    target_field=next_question.target_field,
                    timestamp=now,
                )
            )

        updated_session = session.model_copy(
            update={
                "accumulated_intent": working_intent,
                "conversation_history": updated_history,
                "current_question": next_question,
                "missing_required_fields": preview.missing_required_fields,
                "unresolved_fields": preview.unresolved_fields,
                "unspecified_fields": preview.unspecified_fields,
                "status": status_value,
                "ready": is_ready,
                "updated_at": now,
                "reference_date": active_reference_date,
                "provider": completion.provider_id,
                "model_id": completion.model_id,
                "fallback_used": completion.fallback_used,
                "travel_request": preview.travel_request if is_ready else None,
                "preserved_context": preview.preserved_context,
                "date_resolution": preview.date_resolution,
                "warnings": preview.warnings,
                "validation_errors": preview.validation_errors,
            }
        )
        store.save(updated_session)
        return _session_to_response(updated_session)

