import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from uuid import uuid4

from pydantic import ValidationError

from app.graph.agent_nodes import sanitize_sensitive_text
from app.schemas.intent import (
    DateResolutionStatus,
    DateResolutionSummary,
    ExtractedField,
    FieldExtractionStatus,
    PreservedIntentContext,
    TravelIntent,
    TravelIntentPreviewRequest,
    TravelIntentPreviewResponse,
)
from app.schemas.profile import UserTravelProfile
from app.schemas.trip import TravelPlanRequest
from app.services.profile_context import (
    apply_profile_context_to_intent,
    enrich_preserved_context_with_profile,
)

_IN_DAYS_RE = re.compile(r"^(?:in|after)\s+(\d{1,3})\s+days?$", re.IGNORECASE)
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_ALL_INTENT_FIELD_NAMES: Tuple[str, ...] = tuple(TravelIntent.model_fields.keys())


def resolve_unambiguous_date_phrase(
    field_name: str,
    raw_text: Optional[str],
    reference_date: Optional[date],
) -> Tuple[Optional[date], DateResolutionStatus, Optional[str]]:
    """Deterministically resolve unambiguous calendar or reference-relative date phrases."""
    raw = " ".join((raw_text or "").strip().split())
    lowered = raw.lower()

    if raw and _ISO_DATE_RE.match(raw):
        try:
            return date.fromisoformat(raw), "explicit", None
        except ValueError:
            return (
                None,
                "unresolved",
                f"{field_name} ('{raw}') is not a valid calendar date.",
            )

    if reference_date is not None:
        if lowered == "today":
            return reference_date, "resolved_from_reference", None
        if lowered == "tomorrow":
            return reference_date + timedelta(days=1), "resolved_from_reference", None
        if lowered == "day after tomorrow":
            return reference_date + timedelta(days=2), "resolved_from_reference", None
        in_days_match = _IN_DAYS_RE.match(lowered)
        if in_days_match:
            offset = int(in_days_match.group(1))
            if 0 <= offset <= 365:
                return (
                    reference_date + timedelta(days=offset),
                    "resolved_from_reference",
                    None,
                )

    phrase_label = f" ('{raw}')" if raw else ""
    if reference_date is None and (
        lowered in {"today", "tomorrow", "day after tomorrow"} or _IN_DAYS_RE.match(lowered)
    ):
        reason = (
            f"{field_name}{phrase_label} requires an explicit reference_date or calendar date."
        )
    else:
        reason = (
            f"{field_name}{phrase_label} is ambiguous and cannot be safely resolved without a specific calendar date."
        )
    return None, "unresolved", reason


def _resolve_single_date_field(
    field_name: str,
    field: ExtractedField[date],
    reference_date: Optional[date],
) -> Tuple[Optional[date], DateResolutionStatus, Optional[str]]:
    """Deterministically resolve an unambiguous date field without guessing vague phrases."""
    if field.status == FieldExtractionStatus.EXTRACTED and field.value is not None:
        return field.value, "explicit", None

    if field.status == FieldExtractionStatus.UNRESOLVED:
        return resolve_unambiguous_date_phrase(field_name, field.raw_text, reference_date)

    return None, "missing", None


def resolve_intent_dates(
    intent: TravelIntent,
    *,
    reference_date: Optional[date] = None,
) -> Tuple[DateResolutionSummary, Dict[str, str]]:
    """Resolve explicit/unambiguous dates and validate consistency with trip_duration_days."""
    conflicts: Dict[str, str] = {}
    clarification_reasons: List[str] = []

    dep_val, dep_status, dep_reason = _resolve_single_date_field(
        "departure_date",
        intent.departure_date,
        reference_date,
    )
    if dep_reason:
        clarification_reasons.append(dep_reason)

    ret_val, ret_status, ret_reason = _resolve_single_date_field(
        "return_date",
        intent.return_date,
        reference_date,
    )
    if ret_reason:
        clarification_reasons.append(ret_reason)

    duration_days: Optional[int] = (
        intent.trip_duration_days.value
        if intent.trip_duration_days.status == FieldExtractionStatus.EXTRACTED
        else None
    )

    if dep_val is not None and ret_val is None and ret_status == "missing" and duration_days is not None:
        ret_val = dep_val + timedelta(days=duration_days - 1)
        ret_status = "derived_from_duration"

    if dep_val is not None and ret_val is not None:
        if ret_val < dep_val:
            msg = (
                f"Resolved return_date ({ret_val.isoformat()}) precedes "
                f"departure_date ({dep_val.isoformat()})."
            )
            conflicts["return_date"] = msg
            ret_status = "conflict"
            clarification_reasons.append(msg)
        elif duration_days is not None:
            actual_days = (ret_val - dep_val).days + 1
            if actual_days != duration_days:
                msg = (
                    f"Extracted dates ({dep_val.isoformat()} to {ret_val.isoformat()}, {actual_days} days) "
                    f"conflict with stated trip_duration_days ({duration_days} days)."
                )
                conflicts["trip_duration_days"] = msg
                ret_status = "conflict"
                clarification_reasons.append(msg)

    clarification_required = bool(clarification_reasons or conflicts)
    summary = DateResolutionSummary(
        reference_date=reference_date,
        departure_date=dep_val,
        departure_status=dep_status,
        return_date=ret_val,
        return_status=ret_status,
        trip_duration_days=duration_days,
        clarification_required=clarification_required,
        clarification_reason="; ".join(clarification_reasons) if clarification_reasons else None,
    )
    return summary, conflicts


def _collect_field_states(
    intent: TravelIntent,
    date_summary: DateResolutionSummary,
) -> Tuple[List[str], List[str], List[str]]:
    """Determine missing required fields (per TravelPlanRequest), unresolved, and unspecified fields."""
    unresolved_fields: List[str] = []
    unspecified_fields: List[str] = []

    for field_name in _ALL_INTENT_FIELD_NAMES:
        field_obj = getattr(intent, field_name)
        if field_obj.status == FieldExtractionStatus.UNRESOLVED:
            if field_name == "departure_date" and date_summary.departure_date is not None:
                continue
            if field_name == "return_date" and date_summary.return_date is not None:
                continue
            unresolved_fields.append(field_name)
        elif field_obj.status == FieldExtractionStatus.UNSPECIFIED:
            unspecified_fields.append(field_name)

    missing_required: List[str] = []
    required_schema_fields = [
        name for name, info in TravelPlanRequest.model_fields.items() if info.is_required()
    ]

    for req_field in required_schema_fields:
        if req_field == "departure_date":
            if date_summary.departure_date is None:
                missing_required.append("departure_date")
        elif req_field == "return_date":
            if (
                date_summary.return_date is None
                and date_summary.trip_duration_days is None
            ):
                missing_required.append("return_date")
            elif date_summary.departure_date is not None and date_summary.return_date is None:
                missing_required.append("return_date")
        else:
            intent_field = getattr(intent, req_field, None)
            if intent_field is None or intent_field.status != FieldExtractionStatus.EXTRACTED:
                missing_required.append(req_field)

    return missing_required, unresolved_fields, unspecified_fields


def _build_clarification_requirements(
    intent: TravelIntent,
    date_summary: DateResolutionSummary,
    missing_required: List[str],
    validation_errors: Dict[str, str],
) -> List[str]:
    clarifications: List[str] = []

    if date_summary.clarification_reason:
        clarifications.append(date_summary.clarification_reason)

    for err_field, err_msg in validation_errors.items():
        if err_msg not in (date_summary.clarification_reason or ""):
            clarifications.append(f"Please resolve '{err_field}': {err_msg}")

    for field_name in missing_required:
        if field_name == "departure_date" and date_summary.departure_status == "unresolved":
            continue
        if field_name == "return_date" and date_summary.return_status == "unresolved":
            continue
        if field_name == "travel_preferences" and (
            intent.travel_preferences.status == FieldExtractionStatus.UNRESOLVED
            or (
                intent.interests_and_activities.status == FieldExtractionStatus.EXTRACTED
                and intent.interests_and_activities.value
            )
        ):
            clarifications.append(
                "Optionally confirm any travel preferences you want prioritized, or leave blank for destination highlights."
            )
            continue
        if field_name == "total_budget":
            clarifications.append(
                "Please clarify your numeric budget amount if you want a budget cap, or leave budget unset."
            )
            continue
        clarifications.append(f"Please provide '{field_name}'.")

    if (
        intent.travelers.status == FieldExtractionStatus.UNRESOLVED
        and "travelers" not in missing_required
    ):
        clarifications.append("Please specify an exact number of travelers.")
    if intent.total_budget.status == FieldExtractionStatus.UNRESOLVED:
        clarifications.append(
            "Please clarify your numeric budget amount if you want a budget cap, or leave budget unset."
        )
    if intent.travel_preferences.status == FieldExtractionStatus.UNRESOLVED:
        clarifications.append(
            "Please clarify which travel preferences you want prioritized, or leave blank for destination highlights."
        )

    return clarifications


def map_intent_to_travel_request(
    payload: TravelIntentPreviewRequest,
    *,
    profile: Optional[UserTravelProfile] = None,
) -> TravelIntentPreviewResponse:
    """Deterministically map TravelIntent -> TravelPlanRequest without fabricating defaults."""
    intent = payload.intent
    request_id = f"preview_{uuid4().hex[:12]}"
    created_at = datetime.now(timezone.utc)

    profile_warnings: List[str] = []
    profile_meta: Optional[Dict[str, Any]] = None
    if profile is not None:
        intent, _, profile_warnings, profile_meta = apply_profile_context_to_intent(
            intent,
            profile,
        )

    date_summary, conflicts = resolve_intent_dates(
        intent,
        reference_date=payload.reference_date,
    )
    missing_required, unresolved_fields, unspecified_fields = _collect_field_states(
        intent,
        date_summary,
    )

    mapped_fields: Dict[str, Any] = {}
    if intent.source.status == FieldExtractionStatus.EXTRACTED and intent.source.value is not None:
        mapped_fields["source"] = intent.source.value
    if (
        intent.destination.status == FieldExtractionStatus.EXTRACTED
        and intent.destination.value is not None
    ):
        mapped_fields["destination"] = intent.destination.value
    if date_summary.departure_date is not None and date_summary.departure_status != "conflict":
        mapped_fields["departure_date"] = date_summary.departure_date
    if date_summary.return_date is not None and date_summary.return_status != "conflict":
        mapped_fields["return_date"] = date_summary.return_date
    if (
        intent.travelers.status == FieldExtractionStatus.EXTRACTED
        and intent.travelers.value is not None
    ):
        mapped_fields["travelers"] = intent.travelers.value
    if (
        intent.total_budget.status == FieldExtractionStatus.EXTRACTED
        and intent.total_budget.value is not None
    ):
        mapped_fields["total_budget"] = intent.total_budget.value
    if (
        intent.currency.status == FieldExtractionStatus.EXTRACTED
        and intent.currency.value is not None
    ):
        mapped_fields["currency"] = intent.currency.value
    if (
        intent.travel_preferences.status == FieldExtractionStatus.EXTRACTED
        and intent.travel_preferences.value is not None
    ):
        mapped_fields["travel_preferences"] = list(intent.travel_preferences.value)
    if (
        intent.transport_preference.status == FieldExtractionStatus.EXTRACTED
        and intent.transport_preference.value is not None
    ):
        mapped_fields["transport_preference"] = intent.transport_preference.value
    if (
        intent.include_hotel_recommendations.status == FieldExtractionStatus.EXTRACTED
        and intent.include_hotel_recommendations.value is not None
    ):
        mapped_fields["include_hotel_recommendations"] = (
            intent.include_hotel_recommendations.value
        )
    if (
        intent.interests_and_activities.status == FieldExtractionStatus.EXTRACTED
        and intent.interests_and_activities.value
    ):
        mapped_fields["must_visit_places"] = list(intent.interests_and_activities.value)

    preserved_context = PreservedIntentContext(
        trip_duration_days=(
            intent.trip_duration_days.value
            if intent.trip_duration_days.status == FieldExtractionStatus.EXTRACTED
            else None
        ),
        interests_and_activities=(
            list(intent.interests_and_activities.value)
            if intent.interests_and_activities.status == FieldExtractionStatus.EXTRACTED
            and intent.interests_and_activities.value is not None
            else []
        ),
        accommodation_preferences=(
            list(intent.accommodation_preferences.value)
            if intent.accommodation_preferences.status == FieldExtractionStatus.EXTRACTED
            and intent.accommodation_preferences.value is not None
            else []
        ),
        constraints=(
            list(intent.constraints.value)
            if intent.constraints.status == FieldExtractionStatus.EXTRACTED
            and intent.constraints.value is not None
            else []
        ),
    )
    if profile_meta is not None:
        preserved_context = enrich_preserved_context_with_profile(
            preserved_context,
            profile_meta,
        )

    warnings: List[str] = [*profile_warnings]
    if (
        intent.total_budget.status == FieldExtractionStatus.EXTRACTED
        and intent.currency.status != FieldExtractionStatus.EXTRACTED
    ):
        warnings.append(
            "Budget currency was not explicitly specified; TravelPlanRequest defaults currency to INR."
        )
    if (
        intent.currency.status == FieldExtractionStatus.EXTRACTED
        and intent.total_budget.status != FieldExtractionStatus.EXTRACTED
    ):
        warnings.append(
            "Currency was extracted without a total_budget amount; currency is preserved alongside missing budget."
        )
    if preserved_context.accommodation_preferences or preserved_context.constraints:
        warnings.append(
            "Extracted accommodation preferences and travel constraints are preserved in preserved_context for downstream context."
        )

    validation_errors: Dict[str, str] = dict(conflicts)

    if validation_errors:
        clarifications = _build_clarification_requirements(
            intent, date_summary, missing_required, validation_errors
        )
        return TravelIntentPreviewResponse(
            request_id=request_id,
            status="validation_error",
            ready=False,
            created_at=created_at,
            travel_request=None,
            mapped_fields=mapped_fields,
            preserved_context=preserved_context,
            date_resolution=date_summary,
            missing_required_fields=missing_required,
            unresolved_fields=unresolved_fields,
            unspecified_fields=unspecified_fields,
            warnings=[sanitize_sensitive_text(w) or w for w in warnings],
            clarification_requirements=[
                sanitize_sensitive_text(c) or c for c in clarifications
            ],
            validation_errors={
                k: sanitize_sensitive_text(v) or v for k, v in validation_errors.items()
            },
        )

    if (
        missing_required
        or date_summary.departure_status == "unresolved"
        or date_summary.return_status == "unresolved"
        or "total_budget" in unresolved_fields
        or "travel_preferences" in unresolved_fields
    ):
        clarifications = _build_clarification_requirements(
            intent, date_summary, missing_required, validation_errors
        )
        return TravelIntentPreviewResponse(
            request_id=request_id,
            status="incomplete",
            ready=False,
            created_at=created_at,
            travel_request=None,
            mapped_fields=mapped_fields,
            preserved_context=preserved_context,
            date_resolution=date_summary,
            missing_required_fields=missing_required,
            unresolved_fields=unresolved_fields,
            unspecified_fields=unspecified_fields,
            warnings=[sanitize_sensitive_text(w) or w for w in warnings],
            clarification_requirements=[
                sanitize_sensitive_text(c) or c for c in clarifications
            ],
            validation_errors={},
        )

    try:
        validated_request = TravelPlanRequest.model_validate(mapped_fields)
    except ValidationError as exc:
        for err in exc.errors():
            loc = [str(part) for part in err.get("loc", ())]
            field_key = loc[0] if loc else "_request"
            msg = str(err.get("msg") or "Invalid travel request value.")
            if msg.startswith("Value error, "):
                msg = msg[len("Value error, ") :]
            if field_key not in validation_errors:
                validation_errors[field_key] = sanitize_sensitive_text(msg) or msg

        clarifications = _build_clarification_requirements(
            intent, date_summary, missing_required, validation_errors
        )
        return TravelIntentPreviewResponse(
            request_id=request_id,
            status="validation_error",
            ready=False,
            created_at=created_at,
            travel_request=None,
            mapped_fields=mapped_fields,
            preserved_context=preserved_context,
            date_resolution=date_summary,
            missing_required_fields=missing_required,
            unresolved_fields=unresolved_fields,
            unspecified_fields=unspecified_fields,
            warnings=[sanitize_sensitive_text(w) or w for w in warnings],
            clarification_requirements=[
                sanitize_sensitive_text(c) or c for c in clarifications
            ],
            validation_errors=validation_errors,
        )

    return TravelIntentPreviewResponse(
        request_id=request_id,
        status="ready",
        ready=True,
        created_at=created_at,
        travel_request=validated_request,
        mapped_fields=mapped_fields,
        preserved_context=preserved_context,
        date_resolution=date_summary,
        missing_required_fields=[],
        unresolved_fields=unresolved_fields,
        unspecified_fields=unspecified_fields,
        warnings=[sanitize_sensitive_text(w) or w for w in warnings],
        clarification_requirements=[],
        validation_errors={},
    )

