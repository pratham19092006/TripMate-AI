from typing import Any, Dict, List, Tuple

from app.schemas.intent import (
    ExtractedField,
    FieldExtractionStatus,
    PreservedIntentContext,
    TravelIntent,
)
from app.schemas.profile import UserTravelProfile


def _is_fillable(field: ExtractedField[Any]) -> bool:
    """Return True only when the current trip request did not explicitly state or mention a value."""
    return field.status in (FieldExtractionStatus.MISSING, FieldExtractionStatus.UNSPECIFIED)


def _format_profile_accommodation_items(profile: UserTravelProfile) -> List[str]:
    acc = profile.accommodation_preferences
    items: List[str] = []
    for item in acc.preferred_types:
        items.append(item)
    for amenity in acc.preferred_amenities:
        if amenity.lower() not in {x.lower() for x in items}:
            items.append(amenity)
    if acc.notes and acc.notes.lower() not in {x.lower() for x in items}:
        items.append(acc.notes)
    return items


def apply_profile_context_to_intent(
    intent: TravelIntent,
    profile: UserTravelProfile,
) -> Tuple[TravelIntent, List[str], List[str], Dict[str, Any]]:
    """Apply saved UserTravelProfile preferences to missing/unspecified intent fields only.

    Explicit values and even ambiguous user mentions (status='extracted' or 'unresolved')
    in the current request always take priority and are never overwritten.
    """
    updates: Dict[str, Any] = {}
    applied_fields: List[str] = []
    warnings: List[str] = []

    if profile.preferred_currency is not None and _is_fillable(intent.currency):
        updates["currency"] = ExtractedField(
            status=FieldExtractionStatus.EXTRACTED,
            value=profile.preferred_currency,
            confidence=1.0,
            notes=f"Applied from saved travel profile '{profile.profile_id}'.",
        )
        applied_fields.append("currency")

    if profile.preferred_transport_modes and _is_fillable(intent.transport_preference):
        if len(profile.preferred_transport_modes) == 1:
            updates["transport_preference"] = ExtractedField(
                status=FieldExtractionStatus.EXTRACTED,
                value=profile.preferred_transport_modes[0],
                confidence=1.0,
                notes=f"Applied from saved travel profile '{profile.profile_id}'.",
            )
            applied_fields.append("transport_preference")
        else:
            mode_labels = ", ".join(m.value for m in profile.preferred_transport_modes)
            warnings.append(
                f"Saved profile lists multiple preferred transport modes ({mode_labels}); keeping request transport flexible."
            )

    if profile.preferred_travel_types and _is_fillable(intent.travel_preferences):
        updates["travel_preferences"] = ExtractedField(
            status=FieldExtractionStatus.EXTRACTED,
            value=list(profile.preferred_travel_types),
            confidence=1.0,
            notes=f"Applied from saved travel profile '{profile.profile_id}'.",
        )
        applied_fields.append("travel_preferences")

    if (
        profile.accommodation_preferences.include_hotel_recommendations is not None
        and _is_fillable(intent.include_hotel_recommendations)
    ):
        updates["include_hotel_recommendations"] = ExtractedField(
            status=FieldExtractionStatus.EXTRACTED,
            value=profile.accommodation_preferences.include_hotel_recommendations,
            confidence=1.0,
            notes=f"Applied from saved travel profile '{profile.profile_id}'.",
        )
        applied_fields.append("include_hotel_recommendations")

    if profile.interests_and_activities and _is_fillable(intent.interests_and_activities):
        updates["interests_and_activities"] = ExtractedField(
            status=FieldExtractionStatus.EXTRACTED,
            value=list(profile.interests_and_activities),
            confidence=1.0,
            notes=f"Applied from saved travel profile '{profile.profile_id}'.",
        )
        applied_fields.append("interests_and_activities")

    profile_acc_items = _format_profile_accommodation_items(profile)
    if profile_acc_items and _is_fillable(intent.accommodation_preferences):
        updates["accommodation_preferences"] = ExtractedField(
            status=FieldExtractionStatus.EXTRACTED,
            value=profile_acc_items,
            confidence=1.0,
            notes=f"Applied from saved travel profile '{profile.profile_id}'.",
        )
        applied_fields.append("accommodation_preferences")

    if (
        profile.budget_range is not None
        and (
            profile.budget_range.min_amount is not None
            or profile.budget_range.max_amount is not None
        )
        and _is_fillable(intent.total_budget)
    ):
        currency_suffix = (
            f" {profile.preferred_currency.value}"
            if profile.preferred_currency is not None
            else ""
        )
        min_v = profile.budget_range.min_amount
        max_v = profile.budget_range.max_amount
        if min_v is not None and max_v is not None:
            range_str = f"{min_v:,.0f}–{max_v:,.0f}{currency_suffix}"
        elif max_v is not None:
            range_str = f"up to {max_v:,.0f}{currency_suffix}"
        else:
            range_str = f"from {min_v:,.0f}{currency_suffix}"
        warnings.append(
            f"Saved profile budget preference is {range_str}; please specify an exact total_budget for this trip."
        )

    if applied_fields:
        warnings.append(
            f"Optional profile preferences from '{profile.profile_id}' applied to: {', '.join(applied_fields)}."
        )

    merged_intent = intent.model_copy(update=updates) if updates else intent

    profile_meta: Dict[str, Any] = {
        "profile_id": profile.profile_id,
        "profile_applied_fields": applied_fields,
        "dietary_preferences": list(profile.dietary_preferences),
        "accessibility_preferences": list(profile.accessibility_preferences),
        "preferred_trip_pace": (
            profile.preferred_trip_pace.value if profile.preferred_trip_pace is not None else None
        ),
        "travel_style": (
            profile.travel_style.value if profile.travel_style is not None else None
        ),
    }

    return merged_intent, applied_fields, warnings, profile_meta


def enrich_preserved_context_with_profile(
    context: PreservedIntentContext,
    profile_meta: Dict[str, Any],
) -> PreservedIntentContext:
    """Attach non-overwriting profile metadata onto PreservedIntentContext."""
    return context.model_copy(
        update={
            "profile_id": profile_meta.get("profile_id"),
            "profile_applied_fields": list(profile_meta.get("profile_applied_fields") or []),
            "dietary_preferences": list(profile_meta.get("dietary_preferences") or []),
            "accessibility_preferences": list(
                profile_meta.get("accessibility_preferences") or []
            ),
            "preferred_trip_pace": profile_meta.get("preferred_trip_pace"),
            "travel_style": profile_meta.get("travel_style"),
        }
    )

