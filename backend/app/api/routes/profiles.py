from typing import Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from app.schemas.intent import FieldExtractionStatus
from app.schemas.history import (
    ClarificationSessionSummary,
    ProfileClarificationListResponse,
    ProfileTripHistoryResponse,
    SavedTripSummary,
    TripDeleteResponse,
    TripLineageResponse,
)
from app.schemas.profile import (
    TravelProfileCreateRequest,
    TravelProfileDeleteResponse,
    TravelProfileOptionsResponse,
    TravelProfileResponse,
    TravelProfileUpdateRequest,
    TravelStyle,
    TripPace,
    has_saved_profile_preferences,
    validate_profile_id,
)
from app.schemas.trip import CurrencyCode, TransportPreference, TravelPreference
from app.services.clarification_store import (
    BaseClarificationSessionStore,
    get_clarification_session_store,
)
from app.services.profile_store import (
    BaseTravelProfileStore,
    ProfileAlreadyExistsError,
    ProfileNotFoundError,
    get_travel_profile_store,
)
from app.services.trip_store import (
    BaseTripStore,
    StoredTripRecord,
    get_trip_store,
)

router = APIRouter(prefix="/api/profiles", tags=["profiles"])

_PACE_LABELS = {
    TripPace.RELAXED: "Relaxed (fewer stops, slower mornings)",
    TripPace.BALANCED: "Balanced (mix of sightseeing and downtime)",
    TripPace.PACKED: "Packed (maximize sights and activities)",
}

_STYLE_LABELS = {
    TravelStyle.BUDGET: "Budget-conscious",
    TravelStyle.MID_RANGE: "Mid-range comfort",
    TravelStyle.LUXURY: "Luxury",
    TravelStyle.BACKPACKING: "Backpacking",
    TravelStyle.FAMILY: "Family",
    TravelStyle.SOLO: "Solo",
}


def get_profile_store_dep() -> BaseTravelProfileStore:
    """Dependency returning configured user travel profile repository."""
    return get_travel_profile_store()


def get_profile_trip_store_dep() -> BaseTripStore:
    """Dependency returning configured trip repository for profile history endpoints."""
    return get_trip_store()


def get_profile_clarification_store_dep() -> BaseClarificationSessionStore:
    """Dependency returning configured clarification store for profile session continuity."""
    return get_clarification_session_store()


def _validate_path_profile_id(profile_id: str) -> str | JSONResponse:
    try:
        return validate_profile_id(profile_id)
    except ValueError as exc:
        msg = str(exc)
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={
                "message": msg,
                "errors": {"profile_id": msg},
                "detail": msg,
            },
        )


def _format_validation_error_response(exc: ValidationError) -> JSONResponse:
    field_errors: dict[str, str] = {}
    for err in exc.errors():
        loc = [str(part) for part in err.get("loc", [])]
        field = ".".join(loc) if loc else "_profile"
        msg = str(err.get("msg") or "Invalid profile value.")
        if msg.startswith("Value error, "):
            msg = msg[len("Value error, "):]
        if field not in field_errors:
            field_errors[field] = msg

    summary = next(iter(field_errors.values()), None) or "Invalid travel profile update."
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={
            "message": summary,
            "errors": field_errors,
            "detail": jsonable_encoder(exc.errors()),
        },
    )


@router.get(
    "/metadata/options",
    response_model=TravelProfileOptionsResponse,
    status_code=status.HTTP_200_OK,
)
async def get_profile_options() -> TravelProfileOptionsResponse:
    """Return canonical preference options for travel profile editing."""
    return TravelProfileOptionsResponse(
        currencies=[c.value for c in CurrencyCode],
        travel_preferences=[p.value for p in TravelPreference],
        transport_preferences=[
            {"value": TransportPreference.ANY.value, "label": "Any (Flight / Train / Bus)"},
            {"value": TransportPreference.FLIGHT.value, "label": "Flight"},
            {"value": TransportPreference.TRAIN.value, "label": "Train"},
            {"value": TransportPreference.BUS.value, "label": "Bus"},
        ],
        trip_paces=[
            {"value": pace.value, "label": _PACE_LABELS[pace]} for pace in TripPace
        ],
        travel_styles=[
            {"value": style.value, "label": _STYLE_LABELS[style]} for style in TravelStyle
        ],
    )


@router.post(
    "",
    response_model=TravelProfileResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_travel_profile(
    payload: TravelProfileCreateRequest,
    profile_store: BaseTravelProfileStore = Depends(get_profile_store_dep),
):
    """Create or initialize a structured user travel profile."""
    try:
        profile = profile_store.create(payload)
    except ProfileAlreadyExistsError as exc:
        msg = str(exc)
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "message": msg,
                "errors": {"profile_id": msg},
                "detail": msg,
            },
        )
    except ValidationError as exc:
        return _format_validation_error_response(exc)

    return TravelProfileResponse(
        profile=profile,
        has_saved_preferences=has_saved_profile_preferences(profile),
        message="Travel profile created.",
    )


@router.get(
    "/{profile_id}",
    response_model=TravelProfileResponse,
    status_code=status.HTTP_200_OK,
)
async def get_travel_profile(
    profile_id: str,
    profile_store: BaseTravelProfileStore = Depends(get_profile_store_dep),
):
    """Retrieve a stored user travel profile by profile_id."""
    validated_or_error = _validate_path_profile_id(profile_id)
    if isinstance(validated_or_error, JSONResponse):
        return validated_or_error

    profile = profile_store.get(validated_or_error)
    if profile is None:
        msg = f"Travel profile '{validated_or_error}' was not found."
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={
                "message": msg,
                "errors": {"profile_id": msg},
                "detail": msg,
            },
        )

    return TravelProfileResponse(
        profile=profile,
        has_saved_preferences=has_saved_profile_preferences(profile),
        message="Travel profile retrieved.",
    )


@router.patch(
    "/{profile_id}",
    response_model=TravelProfileResponse,
    status_code=status.HTTP_200_OK,
)
async def update_travel_profile(
    profile_id: str,
    payload: TravelProfileUpdateRequest,
    profile_store: BaseTravelProfileStore = Depends(get_profile_store_dep),
):
    """Update selected fields on a travel profile while preserving untouched fields."""
    validated_or_error = _validate_path_profile_id(profile_id)
    if isinstance(validated_or_error, JSONResponse):
        return validated_or_error

    try:
        updated = profile_store.update(validated_or_error, payload)
    except ProfileNotFoundError as exc:
        msg = str(exc)
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={
                "message": msg,
                "errors": {"profile_id": msg},
                "detail": msg,
            },
        )
    except ValidationError as exc:
        return _format_validation_error_response(exc)

    return TravelProfileResponse(
        profile=updated,
        has_saved_preferences=has_saved_profile_preferences(updated),
        message="Travel profile updated.",
    )


@router.delete(
    "/{profile_id}",
    response_model=TravelProfileDeleteResponse,
    status_code=status.HTTP_200_OK,
)
async def delete_travel_profile(
    profile_id: str,
    profile_store: BaseTravelProfileStore = Depends(get_profile_store_dep),
):
    """Delete an existing travel profile."""
    validated_or_error = _validate_path_profile_id(profile_id)
    if isinstance(validated_or_error, JSONResponse):
        return validated_or_error

    deleted = profile_store.delete(validated_or_error)
    if not deleted:
        msg = f"Travel profile '{validated_or_error}' was not found."
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={
                "message": msg,
                "errors": {"profile_id": msg},
                "detail": msg,
            },
        )

    return TravelProfileDeleteResponse(
        deleted=True,
        profile_id=validated_or_error,
        message="Travel profile deleted.",
    )


def _to_saved_trip_summary(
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


@router.get(
    "/{profile_id}/trips",
    response_model=ProfileTripHistoryResponse,
    status_code=status.HTTP_200_OK,
)
async def list_profile_trips(
    profile_id: str,
    include_all_versions: bool = Query(default=False),
    profile_store: BaseTravelProfileStore = Depends(get_profile_store_dep),
    trip_store: BaseTripStore = Depends(get_profile_trip_store_dep),
):
    """List saved trips belonging exclusively to the validated profile_id."""
    validated_or_error = _validate_path_profile_id(profile_id)
    if isinstance(validated_or_error, JSONResponse):
        return validated_or_error

    if profile_store.get(validated_or_error) is None:
        msg = f"Travel profile '{validated_or_error}' was not found."
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"message": msg, "errors": {"profile_id": msg}, "detail": msg},
        )

    summaries = trip_store.list_summaries_by_profile(
        validated_or_error,
        include_all_versions=include_all_versions,
    )

    return ProfileTripHistoryResponse(
        profile_id=validated_or_error,
        trips=summaries,
        total_count=len(summaries),
    )


@router.get(
    "/{profile_id}/trips/{request_id}",
    response_model=TripLineageResponse,
    status_code=status.HTTP_200_OK,
)
async def get_profile_trip_lineage(
    profile_id: str,
    request_id: str,
    profile_store: BaseTravelProfileStore = Depends(get_profile_store_dep),
    trip_store: BaseTripStore = Depends(get_profile_trip_store_dep),
):
    """Retrieve a complete saved trip and its version lineage for the verified owner profile."""
    validated_or_error = _validate_path_profile_id(profile_id)
    if isinstance(validated_or_error, JSONResponse):
        return validated_or_error

    if profile_store.get(validated_or_error) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Travel profile '{validated_or_error}' was not found.",
        )

    lineage = trip_store.get_lineage(request_id)
    if lineage is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Trip request '{request_id}' was not found.",
        )

    if lineage.profile_id != validated_or_error:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Trip request '{request_id}' does not belong to profile '{validated_or_error}'.",
        )

    owned_versions = [v for v in lineage.versions if v.profile_id == validated_or_error]
    return lineage.model_copy(
        update={
            "versions": owned_versions,
            "total_versions": len(owned_versions),
        }
    )


@router.delete(
    "/{profile_id}/trips/{request_id}",
    response_model=TripDeleteResponse,
    status_code=status.HTTP_200_OK,
)
async def delete_profile_trip(
    profile_id: str,
    request_id: str,
    delete_lineage: bool = Query(default=False),
    profile_store: BaseTravelProfileStore = Depends(get_profile_store_dep),
    trip_store: BaseTripStore = Depends(get_profile_trip_store_dep),
):
    """Delete a saved trip record (or full version lineage) owned by profile_id."""
    validated_or_error = _validate_path_profile_id(profile_id)
    if isinstance(validated_or_error, JSONResponse):
        return validated_or_error

    if profile_store.get(validated_or_error) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Travel profile '{validated_or_error}' was not found.",
        )

    record = trip_store.get(request_id)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Trip request '{request_id}' was not found.",
        )

    if record.profile_id != validated_or_error:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Trip request '{request_id}' does not belong to profile '{validated_or_error}'.",
        )

    deleted_ids = trip_store.delete(request_id, delete_lineage=delete_lineage)
    return TripDeleteResponse(
        deleted=bool(deleted_ids),
        request_id=request_id,
        deleted_request_ids=deleted_ids,
        profile_id=validated_or_error,
        message=f"Deleted {len(deleted_ids)} saved trip record(s).",
    )


@router.get(
    "/{profile_id}/clarifications",
    response_model=ProfileClarificationListResponse,
    status_code=status.HTTP_200_OK,
)
async def list_profile_clarifications(
    profile_id: str,
    profile_store: BaseTravelProfileStore = Depends(get_profile_store_dep),
    clarification_store: BaseClarificationSessionStore = Depends(get_profile_clarification_store_dep),
):
    """List persisted clarification sessions owned by profile_id with live expiry status."""
    validated_or_error = _validate_path_profile_id(profile_id)
    if isinstance(validated_or_error, JSONResponse):
        return validated_or_error

    if profile_store.get(validated_or_error) is None:
        msg = f"Travel profile '{validated_or_error}' was not found."
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"message": msg, "errors": {"profile_id": msg}, "detail": msg},
        )

    sessions = clarification_store.list_by_profile(validated_or_error)
    summaries = [
        ClarificationSessionSummary(
            session_id=s.session_id,
            profile_id=s.profile_id,
            original_query=s.original_query,
            status=s.status,
            ready=s.ready,
            destination=(
                s.accumulated_intent.destination.value
                if s.accumulated_intent.destination.status == FieldExtractionStatus.EXTRACTED
                else None
            ),
            created_at=s.created_at,
            updated_at=s.updated_at,
            expires_at=s.expires_at,
        )
        for s in sessions
    ]
    return ProfileClarificationListResponse(
        profile_id=validated_or_error,
        sessions=summaries,
        total_count=len(summaries),
    )

