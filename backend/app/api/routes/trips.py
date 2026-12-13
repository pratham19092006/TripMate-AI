import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Tuple
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.agents.models import AgentErrorRecord, AgentExecutionRecord
from app.agents.registry import AgentRegistry
from app.api.routes.profiles import get_profile_store_dep
from app.graph import (
    FINAL_RESPONSE_NODE_ID,
    OPERATIONAL_AGENT_NODE_IDS,
    run_parallel_trip_graph,
    sanitize_sensitive_text,
)
from app.graph.state import FinalTripResponse
from app.schemas.clarification import (
    ClarificationReplyRequest,
    ClarificationSessionResponse,
    ClarificationStartRequest,
)
from app.schemas.history import TripDeleteResponse, TripLineageResponse
from app.schemas.intent import (
    IntentExtractionErrorDetail,
    TravelIntentPreviewRequest,
    TravelIntentPreviewResponse,
    TravelIntentRequest,
    TravelIntentResponse,
)
from app.schemas.modification import (
    TripModificationExecuteRequest,
    TripModificationHistoryEntry,
    TripModificationRequest,
    TripModificationResponse,
    TripModificationStatus,
)
from app.schemas.profile import validate_profile_id
from app.services.clarification_store import (
    BaseClarificationSessionStore,
    get_clarification_session_store,
)
from app.services.guardrails import guard_final_trip_response
from app.services.llm import (
    ClarificationService,
    ClarificationSessionExpiredError,
    ClarificationSessionNotFoundError,
    IntentExtractionError,
    IntentExtractionService,
    LLMGateway,
    TripModificationConflictError,
    TripModificationService,
    TripNotFoundError,
    map_intent_to_travel_request,
)
from app.schemas.trip import (
    CurrencyCode,
    TransportPreference,
    TravelFormOptionsResponse,
    TravelPlanRequest,
    TravelPlanResponse,
    TravelPreference,
    WorkflowStepStatus,
)
from app.services.profile_store import BaseTravelProfileStore, ProfileNotFoundError
from app.services.trip_store import (
    BaseTripStore,
    StoredTripRecord,
    build_sanitized_state_summary,
    get_trip_store,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/trips", tags=["trips"])

_STEP_LABELS = {
    "request_validation": "Validating travel details & preferences",
    "request_initialization": "Initializing LangGraph trip workflow",
    "flight_research_agent": "Flight search & offers research",
    "train_research_agent": "Train schedules, fares & availability research",
    "bus_research_agent": "Intercity bus & public transit research",
    "hotel_research_agent": "Hotel & accommodation place discovery",
    "destination_activities_agent": "Destination attractions & activities discovery",
    "itinerary_agent": "Day-wise itinerary synthesis with routing & weather",
    "budget_optimization_agent": "Budget estimation & cost optimization",
    "validation_consistency_agent": "Cross-domain validation & consistency audit",
    "final_response_agent": "Final structured trip response assembly",
}


def get_workflow_registry() -> Optional[AgentRegistry]:
    """Dependency hook returning custom AgentRegistry for tests (None uses default)."""
    return None


def get_trip_store_dep() -> BaseTripStore:
    """Dependency returning configured trip store implementation."""
    return get_trip_store()


def get_intent_extraction_service() -> IntentExtractionService:
    """Dependency returning the centralized cloud LLM intent extraction service."""
    return IntentExtractionService()


def get_clarification_store_dep() -> BaseClarificationSessionStore:
    """Dependency returning the isolated clarification session store."""
    return get_clarification_session_store()


def get_clarification_service(
    session_store: BaseClarificationSessionStore = Depends(get_clarification_store_dep),
    profile_store: BaseTravelProfileStore = Depends(get_profile_store_dep),
) -> ClarificationService:
    """Dependency returning the multi-turn clarification service."""
    return ClarificationService(
        session_store=session_store,
        profile_store=profile_store,
    )


def get_trip_modification_service(
    trip_store: BaseTripStore = Depends(get_trip_store_dep),
) -> TripModificationService:
    """Dependency returning the chat-based trip modification service."""
    return TripModificationService(trip_store=trip_store)


def _build_workflow_steps(
    completed_steps: List[str],
    agent_statuses: Mapping[str, AgentExecutionRecord],
) -> List[WorkflowStepStatus]:
    steps: List[WorkflowStepStatus] = []
    for base_step in ("request_validation", "request_initialization"):
        steps.append(
            WorkflowStepStatus(
                id=base_step,
                label=_STEP_LABELS[base_step],
                status="completed" if base_step in completed_steps else "pending",
            )
        )

    for aid in (*OPERATIONAL_AGENT_NODE_IDS, FINAL_RESPONSE_NODE_ID):
        rec = agent_statuses.get(aid)
        if rec is None:
            continue
        raw_status = rec.status.value
        mapped_status = (
            raw_status
            if raw_status in ("completed", "pending", "skipped", "failed")
            else "pending"
        )
        label = _STEP_LABELS.get(aid, rec.display_name)
        if mapped_status == "skipped" and rec.message:
            label = f"{label} ({rec.message})"
        steps.append(
            WorkflowStepStatus(
                id=aid,
                label=label,
                status=mapped_status,  # type: ignore[arg-type]
            )
        )
    return steps


@router.get("/metadata/options", response_model=TravelFormOptionsResponse)
async def get_form_options() -> TravelFormOptionsResponse:
    """Return canonical options for currencies, travel preferences, and transport modes."""
    return TravelFormOptionsResponse(
        currencies=[c.value for c in CurrencyCode],
        travel_preferences=[p.value for p in TravelPreference],
        transport_preferences=[
            {"value": TransportPreference.ANY.value, "label": "Any (Flight / Train / Bus)"},
            {"value": TransportPreference.FLIGHT.value, "label": "Flight"},
            {"value": TransportPreference.TRAIN.value, "label": "Train"},
            {"value": TransportPreference.BUS.value, "label": "Bus"},
        ],
    )


@router.post("/intent", response_model=TravelIntentResponse, status_code=status.HTTP_200_OK)
async def extract_travel_intent(
    payload: TravelIntentRequest,
    intent_service: IntentExtractionService = Depends(get_intent_extraction_service),
):
    """Extract structured travel intent from natural-language text via cloud LLM gateway.

    This endpoint performs intent extraction only and never executes planning agents or providers.
    """
    try:
        return await intent_service.extract_intent(payload)
    except IntentExtractionError as exc:
        now = datetime.now(timezone.utc)
        fallback_id = f"intent_{uuid4().hex[:12]}"
        provider_id, model_id = _safe_llm_provider_meta()

        err_detail = IntentExtractionErrorDetail(
            error_type=type(exc).__name__,
            category=exc.category,  # type: ignore[arg-type]
            message=exc.safe_message,
            retryable=exc.retryable,
        )
        failed_response = TravelIntentResponse(
            request_id=fallback_id,
            status="failed",
            provider=provider_id,
            model_id=model_id,
            created_at=now,
            extracted_intent=None,
            error=err_detail,
        )
        return JSONResponse(
            status_code=exc.status_code,
            content={
                **jsonable_encoder(failed_response),
                "message": exc.safe_message,
                "errors": {"intent_extraction": exc.safe_message},
            },
        )
    except Exception as exc:
        now = datetime.now(timezone.utc)
        fallback_id = f"intent_{uuid4().hex[:12]}"
        safe_log_detail = sanitize_sensitive_text(str(exc)) or type(exc).__name__
        logger.error(
            "Unexpected error during intent extraction %s (%s): %s",
            fallback_id,
            type(exc).__name__,
            safe_log_detail,
        )
        safe_message = "An internal error prevented travel intent extraction."
        provider_id, model_id = _safe_llm_provider_meta()
        err_detail = IntentExtractionErrorDetail(
            error_type=type(exc).__name__,
            category="internal_error",
            message=safe_message,
            retryable=False,
        )
        failed_response = TravelIntentResponse(
            request_id=fallback_id,
            status="failed",
            provider=provider_id,
            model_id=model_id,
            created_at=now,
            extracted_intent=None,
            error=err_detail,
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                **jsonable_encoder(failed_response),
                "message": safe_message,
                "errors": {"intent_extraction": safe_message},
            },
        )


@router.post(
    "/intent/preview",
    response_model=TravelIntentPreviewResponse,
    status_code=status.HTTP_200_OK,
)
async def preview_travel_request_from_intent(
    payload: TravelIntentPreviewRequest,
    profile_store: BaseTravelProfileStore = Depends(get_profile_store_dep),
):
    """Map an extracted TravelIntent into a validated TravelPlanRequest preview.

    Never executes the planning graph, calls external travel providers, or creates bookings.
    """
    profile = None
    if payload.profile_id:
        profile = profile_store.get(payload.profile_id)
        if profile is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Travel profile '{payload.profile_id}' was not found.",
            )
    try:
        preview = map_intent_to_travel_request(payload, profile=profile)
    except Exception as exc:
        now = datetime.now(timezone.utc)
        fallback_id = f"preview_{uuid4().hex[:12]}"
        safe_log_detail = sanitize_sensitive_text(str(exc)) or type(exc).__name__
        logger.error(
            "Unexpected error during intent preview %s (%s): %s",
            fallback_id,
            type(exc).__name__,
            safe_log_detail,
        )
        safe_message = "An internal error prevented travel request preview generation."
        err_preview = TravelIntentPreviewResponse(
            request_id=fallback_id,
            status="validation_error",
            ready=False,
            created_at=now,
            validation_errors={"preview": safe_message},
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                **jsonable_encoder(err_preview),
                "message": safe_message,
                "errors": {"preview": safe_message},
            },
        )

    if preview.status == "validation_error":
        summary_msg = (
            next(iter(preview.validation_errors.values()), None)
            or "Mapped travel intent failed request validation."
        )
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={
                **jsonable_encoder(preview),
                "message": summary_msg,
                "errors": preview.validation_errors,
            },
        )

    return preview


def _safe_llm_provider_meta() -> Tuple[str, str]:
    try:
        return LLMGateway().preferred_provider_meta()
    except Exception:
        return "llm", "unconfigured"


def _llm_error_response(exc: IntentExtractionError, *, error_key: str) -> JSONResponse:
    provider_id, model_id = _safe_llm_provider_meta()

    err_detail = IntentExtractionErrorDetail(
        error_type=type(exc).__name__,
        category=exc.category,  # type: ignore[arg-type]
        message=exc.safe_message,
        retryable=exc.retryable,
    )
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "status": "failed",
            "provider": provider_id,
            "model_id": model_id,
            "error": jsonable_encoder(err_detail),
            "message": exc.safe_message,
            "errors": {error_key: exc.safe_message},
        },
    )


def _clarification_error_response(exc: IntentExtractionError) -> JSONResponse:
    return _llm_error_response(exc, error_key="clarification")


@router.post(
    "/clarification",
    response_model=ClarificationSessionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_clarification_session(
    payload: ClarificationStartRequest,
    clarification_service: ClarificationService = Depends(get_clarification_service),
):
    """Create a multi-turn clarification session from natural-language travel input."""
    try:
        return await clarification_service.start_session(payload)
    except ProfileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except IntentExtractionError as exc:
        return _clarification_error_response(exc)
    except Exception as exc:
        safe_log = sanitize_sensitive_text(str(exc)) or type(exc).__name__
        logger.error("Unexpected error starting clarification session (%s): %s", type(exc).__name__, safe_log)
        safe_msg = "An internal error prevented clarification session creation."
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "status": "failed",
                "provider": "llm",
                "message": safe_msg,
                "errors": {"clarification": safe_msg},
            },
        )


@router.post(
    "/clarification/{session_id}/reply",
    response_model=ClarificationSessionResponse,
    status_code=status.HTTP_200_OK,
)
async def reply_clarification_session(
    session_id: str,
    payload: ClarificationReplyRequest,
    profile_id: Optional[str] = Query(default=None),
    clarification_service: ClarificationService = Depends(get_clarification_service),
):
    """Submit a follow-up answer to update accumulated travel intent and check readiness."""
    if profile_id is not None:
        try:
            validated_pid = validate_profile_id(profile_id)
            existing = clarification_service.get_session(session_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
            ) from exc
        except ClarificationSessionNotFoundError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=exc.safe_message
            ) from exc
        if existing.profile_id != validated_pid:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Clarification session '{session_id}' does not belong to profile '{validated_pid}'.",
            )
    try:
        return await clarification_service.reply_to_session(session_id, payload)
    except ClarificationSessionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=exc.safe_message) from exc
    except ClarificationSessionExpiredError as exc:
        return JSONResponse(
            status_code=status.HTTP_410_GONE,
            content={
                **jsonable_encoder(exc.session_response),
                "message": exc.safe_message,
                "errors": {"session": exc.safe_message},
            },
        )
    except IntentExtractionError as exc:
        return _clarification_error_response(exc)
    except Exception as exc:
        safe_log = sanitize_sensitive_text(str(exc)) or type(exc).__name__
        logger.error("Unexpected error updating clarification session %s (%s): %s", session_id, type(exc).__name__, safe_log)
        safe_msg = "An internal error prevented processing the clarification reply."
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "status": "failed",
                "provider": "llm",
                "message": safe_msg,
                "errors": {"clarification": safe_msg},
            },
        )


@router.get(
    "/clarification/{session_id}",
    response_model=ClarificationSessionResponse,
    status_code=status.HTTP_200_OK,
)
async def get_clarification_session(
    session_id: str,
    profile_id: Optional[str] = Query(default=None),
    clarification_service: ClarificationService = Depends(get_clarification_service),
):
    """Retrieve the current clarification session, accumulated intent, and next question."""
    try:
        session = clarification_service.get_session(session_id)
    except ClarificationSessionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=exc.safe_message) from exc

    if profile_id is not None:
        try:
            validated_pid = validate_profile_id(profile_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
            ) from exc
        if session.profile_id != validated_pid:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Clarification session '{session_id}' does not belong to profile '{validated_pid}'.",
            )
    return session


def _build_guarded_trip_plan_record(
    payload: TravelPlanRequest,
    final_state: Mapping[str, Any],
    *,
    profile_id: Optional[str] = None,
) -> Tuple[TravelPlanResponse, StoredTripRecord]:
    """Validate final state via guardrails and construct TravelPlanResponse + StoredTripRecord."""
    request_id = str(final_state["request_id"])
    created_at = datetime.fromisoformat(str(final_state["created_at"]))
    duration_days = int(final_state["trip_duration_days"])
    raw_status = str(final_state.get("status") or "completed_with_warnings")
    if raw_status not in ("initialized", "completed", "completed_with_warnings", "failed"):
        raw_status = "failed"
    next_route = str(final_state.get("next_route") or raw_status)

    raw_final_resp = final_state.get("final_response")
    final_resp: Optional[FinalTripResponse] = None
    if isinstance(raw_final_resp, Mapping):
        try:
            final_resp, _, _g_errors = guard_final_trip_response(raw_final_resp, final_state)
        except Exception:
            raw_status = "failed"
            final_resp = None

    parsed_statuses: Dict[str, AgentExecutionRecord] = {}
    for aid, rec in (final_state.get("agent_statuses") or {}).items():
        if isinstance(rec, Mapping):
            parsed_statuses[aid] = AgentExecutionRecord.model_validate(rec)

    parsed_errors: List[AgentErrorRecord] = []
    for err in final_state.get("errors") or []:
        if isinstance(err, Mapping):
            sanitized_msg = (
                sanitize_sensitive_text(str(err.get("message") or ""))
                or str(err.get("error_type") or "WorkflowError")
            )
            parsed_errors.append(
                AgentErrorRecord.model_validate({**err, "message": sanitized_msg})
            )

    safe_warnings = [
        sanitize_sensitive_text(str(w)) or ""
        for w in (final_state.get("warnings") or [])
        if str(w).strip()
    ]
    steps = _build_workflow_steps(list(final_state.get("completed_steps") or []), parsed_statuses)

    summary_message = (
        final_resp.summary_text
        if final_resp is not None
        else f"Trip planning finished with status '{raw_status}'."
    )
    phase_label = f"phase_5_{raw_status}"

    response = TravelPlanResponse(
        request_id=request_id,
        profile_id=profile_id,
        status=raw_status,  # type: ignore[arg-type]
        phase=phase_label,
        message=summary_message,
        created_at=created_at,
        trip_duration_days=duration_days,
        normalized_request=payload,
        next_route=next_route,
        workflow_steps=steps,
        final_response=final_resp,
        warnings=safe_warnings,
        workflow_errors=parsed_errors,
        agent_statuses=parsed_statuses,
    )

    stored = StoredTripRecord(
        request_id=request_id,
        profile_id=profile_id,
        created_at=created_at,
        updated_at=datetime.now(timezone.utc),
        status=raw_status,
        phase=phase_label,
        next_route=next_route,
        response=response,
        state_summary=build_sanitized_state_summary(final_state),
    )
    return response, stored


@router.post("/plan", response_model=TravelPlanResponse, status_code=status.HTTP_201_CREATED)
async def create_travel_plan_request(
    payload: TravelPlanRequest,
    profile_id: Optional[str] = Query(default=None),
    use_profile_context: bool = Query(default=True),
    workflow_registry: Optional[AgentRegistry] = Depends(get_workflow_registry),
    trip_store: BaseTripStore = Depends(get_trip_store_dep),
    profile_store: BaseTravelProfileStore = Depends(get_profile_store_dep),
):
    """Validate travel input, execute the parallel LangGraph workflow, and return typed response."""
    validated_profile_id: Optional[str] = None
    saved_profile = None
    if profile_id is not None and profile_id.strip():
        try:
            validated_profile_id = validate_profile_id(profile_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
            ) from exc
        saved_profile = profile_store.get(validated_profile_id)
        if saved_profile is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Travel profile '{validated_profile_id}' was not found.",
            )

    effective_payload = payload
    if use_profile_context and saved_profile is not None:
        profile_updates: Dict[str, Any] = {}
        if not payload.travel_preferences and saved_profile.preferred_travel_types:
            profile_updates["travel_preferences"] = list(saved_profile.preferred_travel_types)
        if (
            "currency" not in payload.model_fields_set
            and saved_profile.preferred_currency is not None
        ):
            profile_updates["currency"] = saved_profile.preferred_currency
        if profile_updates:
            effective_payload = payload.model_copy(update=profile_updates)

    try:
        final_state = await run_parallel_trip_graph(
            effective_payload,
            agent_registry=workflow_registry,
        )
    except Exception as exc:
        safe_detail = sanitize_sensitive_text(str(exc)) or type(exc).__name__
        fallback_id = f"trip_{uuid4().hex[:12]}"
        now = datetime.now(timezone.utc)
        logger.error(
            "Trip planning workflow raised unexpected error for %s (%s): %s",
            fallback_id,
            type(exc).__name__,
            safe_detail,
        )
        duration_days = (effective_payload.return_date - effective_payload.departure_date).days + 1
        err_record = AgentErrorRecord(
            agent_id="workflow",
            error_type=type(exc).__name__,
            message="An internal workflow error prevented trip planning from completing.",
            error_category="workflow_exception",
            is_critical=True,
            timestamp=now,
        )
        failed_response = TravelPlanResponse(
            request_id=fallback_id,
            profile_id=validated_profile_id,
            status="failed",
            phase="phase_5_failed",
            message="Unable to complete trip planning due to an internal workflow error.",
            created_at=now,
            trip_duration_days=duration_days,
            normalized_request=effective_payload,
            next_route="workflow_failed",
            workflow_steps=[
                WorkflowStepStatus(
                    id="request_validation",
                    label=_STEP_LABELS["request_validation"],
                    status="completed",
                ),
                WorkflowStepStatus(
                    id="request_initialization",
                    label=_STEP_LABELS["request_initialization"],
                    status="failed",
                ),
            ],
            final_response=None,
            warnings=[],
            workflow_errors=[err_record],
            agent_statuses={},
        )
        trip_store.save(
            StoredTripRecord(
                request_id=fallback_id,
                profile_id=validated_profile_id,
                created_at=now,
                updated_at=now,
                status="failed",
                phase="phase_5_failed",
                next_route="workflow_failed",
                response=failed_response,
                state_summary={
                    "request_id": fallback_id,
                    "status": "failed",
                    "errors": [err_record.model_dump(mode="json")],
                },
            )
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                **jsonable_encoder(failed_response),
                "errors": {"workflow": failed_response.message},
            },
        )

    response, stored = _build_guarded_trip_plan_record(
        effective_payload,
        final_state,
        profile_id=validated_profile_id,
    )
    trip_store.save(stored)

    if response.status == "failed":
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                **jsonable_encoder(response),
                "errors": {"workflow": response.message},
            },
        )

    return response


@router.post(
    "/{request_id}/modify/preview",
    response_model=TripModificationResponse,
    status_code=status.HTTP_200_OK,
)
async def preview_trip_modification(
    request_id: str,
    payload: TripModificationRequest,
    profile_id: Optional[str] = Query(default=None),
    modification_service: TripModificationService = Depends(get_trip_modification_service),
    trip_store: BaseTripStore = Depends(get_trip_store_dep),
):
    """Extract and preview natural-language modifications without executing LangGraph."""
    if profile_id is not None:
        rec = trip_store.get(request_id)
        if rec is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Trip request '{request_id}' was not found.",
            )
        _enforce_trip_ownership(rec, profile_id)
    try:
        preview = await modification_service.preview_modification(request_id, payload)
    except TripNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=exc.safe_message) from exc
    except TripModificationConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=exc.safe_message,
        ) from exc
    except IntentExtractionError as exc:
        return _llm_error_response(exc, error_key="modification")
    except Exception as exc:
        safe_log = sanitize_sensitive_text(str(exc)) or type(exc).__name__
        logger.error("Unexpected error previewing trip modification %s (%s): %s", request_id, type(exc).__name__, safe_log)
        safe_msg = "An internal error prevented trip modification preview."
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"status": "failed", "message": safe_msg, "errors": {"modification": safe_msg}},
        )

    if preview.status == TripModificationStatus.CONFLICT:
        summary = (
            next(iter(preview.validation_errors.values()), None)
            or "Requested trip modification conflicts with travel constraints."
        )
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={
                **jsonable_encoder(preview),
                "message": summary,
                "errors": preview.validation_errors,
            },
        )

    return preview


@router.post(
    "/{request_id}/modify",
    response_model=TripModificationResponse,
    status_code=status.HTTP_200_OK,
)
async def execute_trip_modification(
    request_id: str,
    payload: TripModificationExecuteRequest,
    profile_id: Optional[str] = Query(default=None),
    modification_service: TripModificationService = Depends(get_trip_modification_service),
    workflow_registry: Optional[AgentRegistry] = Depends(get_workflow_registry),
    trip_store: BaseTripStore = Depends(get_trip_store_dep),
):
    """Execute a validated trip modification and persist a new linked trip version."""
    if profile_id is not None:
        rec = trip_store.get(request_id)
        if rec is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Trip request '{request_id}' was not found.",
            )
        _enforce_trip_ownership(rec, profile_id)

    async def _run_graph(req: TravelPlanRequest, reg: Optional[AgentRegistry]):
        return await run_parallel_trip_graph(req, agent_registry=reg)

    try:
        result = await modification_service.execute_modification(
            request_id,
            payload,
            run_workflow_fn=_run_graph,
            build_response_fn=_build_guarded_trip_plan_record,
            workflow_registry=workflow_registry,
        )
    except TripNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=exc.safe_message) from exc
    except TripModificationConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=exc.safe_message,
        ) from exc
    except IntentExtractionError as exc:
        return _llm_error_response(exc, error_key="modification")
    except Exception as exc:
        safe_log = sanitize_sensitive_text(str(exc)) or type(exc).__name__
        logger.error("Unexpected error executing trip modification %s (%s): %s", request_id, type(exc).__name__, safe_log)
        safe_msg = "An internal error prevented executing the trip modification."
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"status": "failed", "message": safe_msg, "errors": {"modification": safe_msg}},
        )

    if result.status == TripModificationStatus.CONFLICT:
        summary = (
            next(iter(result.validation_errors.values()), None)
            or "Requested trip modification conflicts with travel constraints."
        )
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={
                **jsonable_encoder(result),
                "message": summary,
                "errors": result.validation_errors,
            },
        )

    if result.status == TripModificationStatus.FAILED:
        summary = (
            next(iter(result.validation_errors.values()), None)
            or "Modified trip workflow failed; original trip plan preserved."
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                **jsonable_encoder(result),
                "message": summary,
                "errors": result.validation_errors,
            },
        )

    return result


def _enforce_trip_ownership(
    record: StoredTripRecord,
    profile_id: Optional[str],
    *,
    require_when_owned: bool = False,
) -> None:
    if profile_id is not None:
        try:
            validated_pid = validate_profile_id(profile_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
            ) from exc
        if record.profile_id != validated_pid:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Trip request '{record.request_id}' does not belong to profile '{validated_pid}'.",
            )
    elif require_when_owned and record.profile_id is not None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Trip request '{record.request_id}' requires its owner profile_id.",
        )


@router.get(
    "/{request_id}/modifications",
    response_model=List[TripModificationHistoryEntry],
    status_code=status.HTTP_200_OK,
)
async def get_trip_modification_history(
    request_id: str,
    profile_id: Optional[str] = Query(default=None),
    trip_store: BaseTripStore = Depends(get_trip_store_dep),
) -> List[TripModificationHistoryEntry]:
    """Retrieve non-destructive modification history for a trip lineage."""
    record = trip_store.get(request_id)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Trip request '{request_id}' was not found.",
        )
    _enforce_trip_ownership(record, profile_id)
    return trip_store.get_modification_history(request_id)


@router.get(
    "/{request_id}/versions",
    response_model=TripLineageResponse,
    status_code=status.HTTP_200_OK,
)
async def get_trip_version_lineage(
    request_id: str,
    profile_id: Optional[str] = Query(default=None),
    trip_store: BaseTripStore = Depends(get_trip_store_dep),
) -> TripLineageResponse:
    """Retrieve a complete trip along with all linked versions and modification history."""
    lineage = trip_store.get_lineage(request_id)
    if lineage is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Trip request '{request_id}' was not found.",
        )
    if profile_id is not None:
        try:
            validated_pid = validate_profile_id(profile_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
            ) from exc
        if lineage.profile_id != validated_pid:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Trip request '{request_id}' does not belong to profile '{validated_pid}'.",
            )
    return lineage


@router.delete(
    "/{request_id}",
    response_model=TripDeleteResponse,
    status_code=status.HTTP_200_OK,
)
async def delete_trip_record(
    request_id: str,
    profile_id: Optional[str] = Query(default=None),
    delete_lineage: bool = Query(default=False),
    trip_store: BaseTripStore = Depends(get_trip_store_dep),
) -> TripDeleteResponse:
    """Safely delete a saved trip version or full lineage with ownership verification."""
    record = trip_store.get(request_id)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Trip request '{request_id}' was not found.",
        )
    _enforce_trip_ownership(record, profile_id, require_when_owned=True)
    deleted_ids = trip_store.delete(request_id, delete_lineage=delete_lineage)
    return TripDeleteResponse(
        deleted=bool(deleted_ids),
        request_id=request_id,
        deleted_request_ids=deleted_ids,
        profile_id=record.profile_id,
        message=(
            f"Deleted {len(deleted_ids)} saved trip record(s)."
            if deleted_ids
            else "No matching trip record found."
        ),
    )


@router.get("/{request_id}", response_model=TravelPlanResponse)
async def get_travel_plan_request(
    request_id: str,
    profile_id: Optional[str] = Query(default=None),
    trip_store: BaseTripStore = Depends(get_trip_store_dep),
) -> TravelPlanResponse:
    """Retrieve the latest stored trip workflow response by request_id."""
    record = trip_store.get(request_id)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Trip request '{request_id}' was not found.",
        )
    _enforce_trip_ownership(record, profile_id)
    return record.response


class _BuddyChatMessage(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    content: str = Field(min_length=1, max_length=2000)


class BuddyChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    history: List[_BuddyChatMessage] = Field(default_factory=list, max_length=12)
    profile_id: Optional[str] = None


class BuddyChatResponse(BaseModel):
    reply: str
    provider_id: Optional[str] = None


class _LLMBuddyReply(BaseModel):
    reply: str


def _parse_buddy_reply(raw_text: str) -> _LLMBuddyReply:
    import json

    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:].strip()
    try:
        data = json.loads(cleaned)
    except Exception:
        # If the model responded with plain conversational text, accept non-empty prose
        if cleaned and not cleaned.startswith("{"):
            return _LLMBuddyReply(reply=cleaned)
        from app.services.llm import IntentModelOutputError

        raise IntentModelOutputError("Invalid JSON from buddy chat model")
    if not isinstance(data, dict) or not isinstance(data.get("reply"), str) or not data["reply"].strip():
        from app.services.llm import IntentModelOutputError

        raise IntentModelOutputError("Missing 'reply' field in buddy chat response")
    return _LLMBuddyReply(reply=data["reply"].strip())


@router.post("/chat", response_model=BuddyChatResponse, status_code=status.HTTP_200_OK)
async def buddy_general_chat(payload: BuddyChatRequest) -> BuddyChatResponse:
    """Conversational general travel Q&A backed by LLMGateway (Gemini -> Groq -> OpenRouter)."""
    from app.services.llm import IntentExtractionError

    system_prompt = (
        "You are TripMate Buddy, a friendly, concise AI travel assistant. "
        "Answer general travel questions (how to plan, what to pack, where to visit, best seasons, "
        "and general indicative cost ranges). Never fabricate live flight/train/hotel quotes or claim "
        "to have booked tickets. Keep replies helpful, natural, and under 150 words. "
        'Return JSON with a single key "reply".'
    )
    messages = [
        {"role": "system", "content": system_prompt},
        *[{"role": m.role, "content": m.content.strip()} for m in payload.history[-6:]],
        {"role": "user", "content": payload.message.strip()},
    ]
    try:
        parsed, completion = await LLMGateway().complete_structured_json(
            messages=messages,
            parse_and_validate_fn=_parse_buddy_reply,
            temperature=0.4,
            max_tokens=450,
        )
        return BuddyChatResponse(
            reply=parsed.reply.strip(),
            provider_id=completion.provider_id,
        )
    except IntentExtractionError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="TripMate Buddy is temporarily busy. Please try again in a moment.",
        )


class FlightVerifyAvailabilityRequest(BaseModel):
    offer_id: Optional[str] = None
    origin_iata: Optional[str] = None
    destination_iata: Optional[str] = None
    departure_date: Optional[str] = None
    carrier_code: Optional[str] = None
    flight_number: Optional[str] = None
    adults: int = Field(default=1, ge=1, le=9)
    currency: str = Field(default="INR", min_length=3, max_length=3)


@router.post("/flights/verify", status_code=status.HTTP_200_OK)
async def verify_flight_availability(payload: FlightVerifyAvailabilityRequest):
    """Recheck live Duffel offer bookability without inferring availability from fares."""
    from datetime import date as date_cls

    from app.services.flights import get_flight_adapter
    from app.services.flights.models import FlightOfferAvailability, FlightOfferQuery
    from app.services.providers.exceptions import ProviderError

    try:
        duffel = get_flight_adapter("duffel")
    except ProviderError:
        return FlightOfferAvailability(
            provider_id="duffel",
            offer_id=payload.offer_id,
            availability_status="UNKNOWN",
            is_bookable=None,
        ).model_dump(mode="json")

    try:
        if payload.offer_id:
            result = await duffel.verify_offer(payload.offer_id)
            return result.model_dump(mode="json")

        if payload.origin_iata and payload.destination_iata and payload.departure_date:
            dep_date = date_cls.fromisoformat(payload.departure_date)
            offers = await duffel.search_offers(
                FlightOfferQuery(
                    origin_iata=payload.origin_iata,
                    destination_iata=payload.destination_iata,
                    departure_date=dep_date,
                    adults=payload.adults,
                    currency=payload.currency,
                )
            )
            target_carrier = (payload.carrier_code or "").strip().upper()
            target_num = (payload.flight_number or "").strip().upper()
            matched = next(
                (
                    o
                    for o in offers
                    if o.segments
                    and (not target_carrier or (o.segments[0].carrier_code or "").strip().upper() == target_carrier)
                    and (not target_num or str(o.segments[0].flight_number or "").strip().upper() == target_num)
                ),
                None,
            )
            if matched and matched.offer_id:
                result = await duffel.verify_offer(matched.offer_id)
                return result.model_dump(mode="json")
    except ProviderError:
        pass

    return FlightOfferAvailability(
        provider_id="duffel",
        offer_id=payload.offer_id,
        availability_status="UNKNOWN",
        is_bookable=None,
    ).model_dump(mode="json")
