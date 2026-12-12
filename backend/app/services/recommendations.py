import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple, Union
from uuid import uuid4

import httpx

from app.agents.destination_activities import (
    _deduplicate_places,
    map_preferences_to_geoapify_categories,
)
from app.agents.utils import normalize_destination_name, sanitize_secret_message
from app.graph.state import ProviderSourceMeta
from app.schemas.history import SavedTripSummary
from app.schemas.profile import UserTravelProfile, has_saved_profile_preferences
from app.schemas.recommendations import (
    AccommodationRecommendation,
    ActivityRecommendation,
    DestinationRecommendation,
    EffectiveRecommendationContext,
    RecommendationRequest,
    RecommendationResponse,
    RecommendationSufficiency,
    ScoreFactor,
    StyleBudgetSuitability,
)
from app.services.places import get_places_adapter
from app.services.places.base import BasePlacesAdapter
from app.services.places.models import (
    AccommodationPlaceRecord,
    AccommodationSearchQuery,
    PlaceCoordinates,
    PlaceRecord,
    PlacesCapability,
    PlaceSearchQuery,
)
from app.services.profile_store import (
    BaseTravelProfileStore,
    ProfileNotFoundError,
    get_travel_profile_store,
)
from app.services.providers import (
    ProviderCategory,
    ProviderError,
    ProviderRegistry,
    get_provider_registry,
)
from app.services.trip_store import BaseTripStore, StoredTripRecord, get_trip_store


class ReferencedTripNotFoundError(Exception):
    """Raised when an optional referenced request_id is not found in the trip store."""


class RecommendationOwnershipError(Exception):
    """Raised when referenced trip request_id does not belong to the requested profile_id."""


@dataclass(frozen=True)
class _DestinationCatalogEntry:
    destination: str
    region: str
    preferences: Tuple[str, ...]
    styles: Tuple[str, ...]
    paces: Tuple[str, ...]
    transports: Tuple[str, ...]
    keywords: Tuple[str, ...]


# Metadata-only catalog without fabricated prices, ratings, or booking claims.
_DESTINATION_CATALOG: Tuple[_DestinationCatalogEntry, ...] = (
    _DestinationCatalogEntry(
        destination="Goa",
        region="India · West Coast",
        preferences=("Beaches", "Relaxation", "Local Food", "Nightlife", "Adventure"),
        styles=("budget", "mid_range", "luxury", "backpacking", "solo"),
        paces=("relaxed", "balanced"),
        transports=("any", "flight", "train", "bus"),
        keywords=("coast", "seafood", "water sports", "sunset", "beach"),
    ),
    _DestinationCatalogEntry(
        destination="Jaipur",
        region="India · Rajasthan",
        preferences=("Heritage & Culture", "Sightseeing", "Local Food", "Shopping", "Family Friendly"),
        styles=("budget", "mid_range", "luxury", "family", "solo"),
        paces=("balanced", "packed"),
        transports=("any", "flight", "train", "bus"),
        keywords=("forts", "palaces", "museums", "bazaars", "architecture"),
    ),
    _DestinationCatalogEntry(
        destination="Udaipur",
        region="India · Rajasthan",
        preferences=("Heritage & Culture", "Relaxation", "Sightseeing", "Local Food"),
        styles=("mid_range", "luxury", "family"),
        paces=("relaxed", "balanced"),
        transports=("any", "flight", "train", "bus"),
        keywords=("lakes", "palaces", "boat", "quiet", "sunset"),
    ),
    _DestinationCatalogEntry(
        destination="Kochi",
        region="India · Kerala",
        preferences=("Heritage & Culture", "Relaxation", "Local Food", "Nature & Wildlife", "Beaches"),
        styles=("budget", "mid_range", "family", "solo"),
        paces=("relaxed", "balanced"),
        transports=("any", "flight", "train", "bus"),
        keywords=("backwaters", "seafood", "spice markets", "cafes", "coast"),
    ),
    _DestinationCatalogEntry(
        destination="Rishikesh",
        region="India · Uttarakhand",
        preferences=("Adventure", "Nature & Wildlife", "Relaxation"),
        styles=("budget", "backpacking", "solo", "mid_range"),
        paces=("balanced", "relaxed"),
        transports=("any", "train", "bus"),
        keywords=("rafting", "trekking", "yoga", "river", "mountains"),
    ),
    _DestinationCatalogEntry(
        destination="Manali",
        region="India · Himachal Pradesh",
        preferences=("Adventure", "Nature & Wildlife", "Relaxation", "Family Friendly"),
        styles=("budget", "backpacking", "mid_range", "family"),
        paces=("relaxed", "balanced"),
        transports=("any", "bus", "flight"),
        keywords=("mountains", "hiking", "snow", "valleys", "trekking"),
    ),
    _DestinationCatalogEntry(
        destination="Leh",
        region="India · Ladakh",
        preferences=("Adventure", "Nature & Wildlife", "Sightseeing"),
        styles=("backpacking", "budget", "mid_range", "solo"),
        paces=("balanced", "packed"),
        transports=("any", "flight", "bus"),
        keywords=("high altitude", "monasteries", "trekking", "lakes", "scenic"),
    ),
    _DestinationCatalogEntry(
        destination="Kyoto",
        region="Japan",
        preferences=("Heritage & Culture", "Sightseeing", "Local Food", "Nature & Wildlife", "Relaxation"),
        styles=("mid_range", "luxury", "solo", "family"),
        paces=("balanced", "packed"),
        transports=("any", "flight", "train"),
        keywords=("temples", "museums", "gardens", "tea", "traditional"),
    ),
    _DestinationCatalogEntry(
        destination="Lisbon",
        region="Portugal",
        preferences=("Sightseeing", "Heritage & Culture", "Local Food", "Nightlife", "Beaches"),
        styles=("budget", "mid_range", "solo", "backpacking"),
        paces=("balanced", "relaxed"),
        transports=("any", "flight", "train"),
        keywords=("trams", "cafes", "coast", "historic", "walkable"),
    ),
    _DestinationCatalogEntry(
        destination="Bali",
        region="Indonesia",
        preferences=("Beaches", "Relaxation", "Adventure", "Nature & Wildlife", "Local Food"),
        styles=("budget", "mid_range", "luxury", "backpacking", "solo"),
        paces=("relaxed", "balanced"),
        transports=("any", "flight"),
        keywords=("surfing", "temples", "resorts", "wellness", "nature"),
    ),
    _DestinationCatalogEntry(
        destination="Bangkok",
        region="Thailand",
        preferences=("Local Food", "Shopping", "Nightlife", "Sightseeing", "Heritage & Culture"),
        styles=("budget", "backpacking", "mid_range", "luxury"),
        paces=("packed", "balanced"),
        transports=("any", "flight", "train", "bus"),
        keywords=("street food", "markets", "temples", "nightlife", "urban"),
    ),
    _DestinationCatalogEntry(
        destination="Singapore",
        region="Southeast Asia",
        preferences=("Family Friendly", "Local Food", "Sightseeing", "Shopping", "Nature & Wildlife"),
        styles=("mid_range", "luxury", "family", "solo"),
        paces=("packed", "balanced"),
        transports=("any", "flight", "train"),
        keywords=("gardens", "accessible", "urban", "theme parks", "clean"),
    ),
    _DestinationCatalogEntry(
        destination="Dubai",
        region="UAE",
        preferences=("Shopping", "Family Friendly", "Sightseeing", "Beaches", "Nightlife"),
        styles=("mid_range", "luxury", "family"),
        paces=("packed", "balanced"),
        transports=("any", "flight"),
        keywords=("skyscrapers", "desert", "malls", "resorts", "beaches"),
    ),
    _DestinationCatalogEntry(
        destination="London",
        region="United Kingdom",
        preferences=("Sightseeing", "Heritage & Culture", "Shopping", "Local Food", "Nightlife", "Family Friendly"),
        styles=("mid_range", "luxury", "family", "solo"),
        paces=("packed", "balanced"),
        transports=("any", "flight", "train", "bus"),
        keywords=("museums", "theater", "history", "parks", "transit"),
    ),
)

_ACCOMMODATION_TYPE_TO_CATEGORY: Tuple[Tuple[str, str], ...] = (
    ("resort", "accommodation.resort"),
    ("hostel", "accommodation.hostel"),
    ("homestay", "accommodation.guest_house"),
    ("guest", "accommodation.guest_house"),
    ("apartment", "accommodation.apartment"),
    ("villa", "accommodation.chalet"),
    ("boutique", "accommodation.hotel"),
    ("hotel", "accommodation.hotel"),
)


def _normalize_dest_key(name: str) -> str:
    try:
        return normalize_destination_name(name).lower()
    except ValueError:
        return " ".join(name.strip().lower().split())


def _display_dest_name(name: str) -> str:
    try:
        return normalize_destination_name(name)
    except ValueError:
        return " ".join(name.strip().split())


_CATALOG_BY_KEY: Dict[str, _DestinationCatalogEntry] = {
    _normalize_dest_key(entry.destination): entry for entry in _DESTINATION_CATALOG
}


def _map_accommodation_categories(
    accommodation_types: Sequence[str],
    travel_style: Optional[str],
) -> List[str]:
    categories: List[str] = []
    for raw_type in accommodation_types:
        lowered = raw_type.strip().lower()
        for keyword, geo_cat in _ACCOMMODATION_TYPE_TO_CATEGORY:
            if keyword in lowered and geo_cat not in categories:
                categories.append(geo_cat)

    if travel_style == "backpacking" and "accommodation.hostel" not in categories:
        categories.append("accommodation.hostel")
    elif travel_style == "luxury" and "accommodation.resort" not in categories:
        categories.append("accommodation.resort")

    for default_cat in (
        "accommodation.hotel",
        "accommodation.resort",
        "accommodation.guest_house",
        "accommodation.hostel",
    ):
        if default_cat not in categories:
            categories.append(default_cat)

    return categories


def _resolve_effective_context(
    request: RecommendationRequest,
    profile: Optional[UserTravelProfile],
    referenced_trip: Optional[StoredTripRecord],
    history_records: Sequence[Union[SavedTripSummary, StoredTripRecord]],
) -> Tuple[EffectiveRecommendationContext, RecommendationSufficiency, List[str]]:
    """Resolve recommendation inputs prioritizing current trip instructions over saved profile."""
    overrides: List[str] = []
    ref_req = referenced_trip.response.normalized_request if referenced_trip else None

    visited_ordered: List[str] = []
    visited_seen = set()
    for rec in history_records:
        if rec.status == "failed":
            continue
        raw_dest = (
            rec.destination
            if isinstance(rec, SavedTripSummary)
            else rec.response.normalized_request.destination
        )
        dest = _display_dest_name(raw_dest)
        key = dest.lower()
        if key not in visited_seen:
            visited_seen.add(key)
            visited_ordered.append(dest)

    # 1. Travel preferences (Request > Referenced Trip > Saved Profile)
    if request.travel_preferences is not None:
        resolved_prefs = [p.value for p in request.travel_preferences]
        if profile and profile.preferred_travel_types:
            prof_vals = [p.value for p in profile.preferred_travel_types]
            if set(resolved_prefs) != set(prof_vals):
                pref_label = ", ".join(resolved_prefs) if resolved_prefs else "none"
                overrides.append(
                    f"Explicit request travel_preferences ({pref_label}) took priority over saved profile."
                )
    elif ref_req is not None and ref_req.travel_preferences:
        resolved_prefs = [p.value for p in ref_req.travel_preferences]
    elif profile is not None:
        resolved_prefs = [p.value for p in profile.preferred_travel_types]
    else:
        resolved_prefs = []

    # 2. Interests
    if request.interests is not None:
        resolved_interests = list(request.interests)
        if profile and profile.interests_and_activities and resolved_interests != profile.interests_and_activities:
            overrides.append("Explicit request interests took priority over saved profile interests.")
    elif profile is not None:
        resolved_interests = list(profile.interests_and_activities)
    else:
        resolved_interests = []

    # 3. Active Destination (explicit request > referenced trip; otherwise resolved after destination scoring)
    if request.destination is not None:
        active_dest = _display_dest_name(request.destination)
        if profile and profile.preferred_destinations:
            if active_dest.lower() not in {d.lower() for d in profile.preferred_destinations}:
                overrides.append(
                    f"Explicit destination '{active_dest}' took priority over saved preferred destinations."
                )
    elif ref_req is not None:
        active_dest = _display_dest_name(ref_req.destination)
    else:
        active_dest = None

    # 4. Budget & Currency
    if request.budget_amount is not None:
        budget_amount: Optional[float] = float(request.budget_amount)
    elif ref_req is not None:
        budget_amount = float(ref_req.total_budget) if ref_req.total_budget is not None else None
    else:
        budget_amount = None

    budget_min = profile.budget_range.min_amount if (profile and profile.budget_range) else None
    budget_max = profile.budget_range.max_amount if (profile and profile.budget_range) else None

    if request.currency is not None:
        resolved_currency: Optional[str] = request.currency.value
        if profile and profile.preferred_currency and resolved_currency != profile.preferred_currency.value:
            overrides.append(
                f"Explicit currency '{resolved_currency}' took priority over saved currency '{profile.preferred_currency.value}'."
            )
    elif ref_req is not None:
        resolved_currency = ref_req.currency.value
    elif profile and profile.preferred_currency is not None:
        resolved_currency = profile.preferred_currency.value
    else:
        resolved_currency = None

    # 5. Transport Modes
    if request.transport_preference is not None:
        transport_modes = [request.transport_preference.value]
        if profile and profile.preferred_transport_modes:
            prof_modes = [m.value for m in profile.preferred_transport_modes]
            if transport_modes != prof_modes:
                overrides.append(
                    f"Explicit transport_preference '{transport_modes[0]}' took priority over saved profile transport."
                )
    elif ref_req is not None:
        transport_modes = [ref_req.transport_preference.value]
    elif profile is not None:
        transport_modes = [m.value for m in profile.preferred_transport_modes]
    else:
        transport_modes = []

    # 6. Travel Style & Pace
    if request.travel_style is not None:
        travel_style = request.travel_style.value
        if profile and profile.travel_style and travel_style != profile.travel_style.value:
            overrides.append(
                f"Explicit travel_style '{travel_style}' took priority over saved profile '{profile.travel_style.value}'."
            )
    elif profile and profile.travel_style is not None:
        travel_style = profile.travel_style.value
    else:
        travel_style = None

    if request.preferred_trip_pace is not None:
        trip_pace = request.preferred_trip_pace.value
        if profile and profile.preferred_trip_pace and trip_pace != profile.preferred_trip_pace.value:
            overrides.append(
                f"Explicit preferred_trip_pace '{trip_pace}' took priority over saved profile '{profile.preferred_trip_pace.value}'."
            )
    elif profile and profile.preferred_trip_pace is not None:
        trip_pace = profile.preferred_trip_pace.value
    else:
        trip_pace = None

    # 7. Accommodation Types & Accessibility / Dietary
    if request.accommodation_types is not None:
        acc_types = list(request.accommodation_types)
    elif profile is not None:
        acc_types = list(profile.accommodation_preferences.preferred_types)
    else:
        acc_types = []

    if request.accessibility_requirements is not None:
        accessibility = list(request.accessibility_requirements)
    elif profile is not None:
        accessibility = list(profile.accessibility_preferences)
    else:
        accessibility = []

    dietary = list(profile.dietary_preferences) if profile is not None else []

    has_req_signals = bool(
        request.destination
        or request.travel_preferences
        or request.interests
        or request.budget_amount is not None
        or request.travel_style is not None
        or request.preferred_trip_pace is not None
        or request.accommodation_types
        or ref_req is not None
    )
    has_prof_signals = bool(profile is not None and has_saved_profile_preferences(profile))
    has_history = len(visited_ordered) > 0

    missing_signals: List[str] = []
    if not resolved_prefs and not resolved_interests:
        missing_signals.append("travel_preferences or interests")
    if not active_dest and not (profile and profile.preferred_destinations) and not resolved_prefs:
        missing_signals.append("destination or preferred_destinations")
    if travel_style is None and budget_amount is None and budget_min is None and budget_max is None:
        missing_signals.append("travel_style or budget_range")

    sufficient = bool(
        active_dest
        or resolved_prefs
        or resolved_interests
        or (profile and profile.preferred_destinations)
        or has_history
    )

    sufficiency = RecommendationSufficiency(
        has_profile=profile is not None,
        has_trip_history=has_history,
        has_request_preferences=has_req_signals,
        sufficient_for_personalization=sufficient,
        missing_signals=missing_signals if not sufficient else [],
    )

    effective = EffectiveRecommendationContext(
        profile_id=profile.profile_id if profile else None,
        active_destination=active_dest,
        travel_preferences=resolved_prefs,
        interests=resolved_interests,
        budget_amount=budget_amount,
        budget_range_min=budget_min,
        budget_range_max=budget_max,
        currency=resolved_currency,
        transport_modes=transport_modes,
        travel_style=travel_style,
        preferred_trip_pace=trip_pace,
        accommodation_types=acc_types,
        dietary_preferences=dietary,
        accessibility_preferences=accessibility,
        visited_destinations=visited_ordered,
        applied_overrides=overrides,
    )
    return effective, sufficiency, overrides


def score_destinations(
    context: EffectiveRecommendationContext,
    profile: Optional[UserTravelProfile],
    *,
    limit: int = 6,
) -> List[DestinationRecommendation]:
    """Deterministically rank destinations from preferences, style, transport, wishlist, and history."""
    catalog_by_key: Dict[str, _DestinationCatalogEntry] = dict(_CATALOG_BY_KEY)

    preferred_dest_list = list(profile.preferred_destinations) if profile else []
    preferred_keys = {_normalize_dest_key(d) for d in preferred_dest_list}
    visited_keys = {_normalize_dest_key(d) for d in context.visited_destinations}

    extra_names: List[str] = []
    if context.active_destination:
        extra_names.append(context.active_destination)
    extra_names.extend(preferred_dest_list)
    extra_names.extend(context.visited_destinations)

    candidates: List[_DestinationCatalogEntry] = list(_DESTINATION_CATALOG)
    for raw_name in extra_names:
        key = _normalize_dest_key(raw_name)
        if key and key not in catalog_by_key:
            display = _display_dest_name(raw_name)
            custom_entry = _DestinationCatalogEntry(
                destination=display,
                region="Saved / Requested Destination",
                preferences=tuple(context.travel_preferences),
                styles=(context.travel_style,) if context.travel_style else (),
                paces=(context.preferred_trip_pace,) if context.preferred_trip_pace else (),
                transports=tuple(context.transport_modes) if context.transport_modes else ("any",),
                keywords=(),
            )
            catalog_by_key[key] = custom_entry
            candidates.append(custom_entry)

    req_prefs = list(context.travel_preferences)
    req_pref_set = set(req_prefs)
    interest_tokens = [tok.lower() for tok in context.interests if tok.strip()]

    scored: List[DestinationRecommendation] = []
    for entry in candidates:
        key = _normalize_dest_key(entry.destination)
        breakdown: List[ScoreFactor] = []
        tags: List[str] = []
        points = 0

        # 1. Preference overlap (up to 40 pts)
        matched_prefs = [p for p in req_prefs if p in entry.preferences]
        if req_pref_set:
            ratio = len(matched_prefs) / len(req_pref_set)
            pref_pts = round(40 * ratio)
            if pref_pts > 0:
                points += pref_pts
                breakdown.append(
                    ScoreFactor(
                        factor="travel_preferences",
                        points=pref_pts,
                        reason=f"Matches {len(matched_prefs)}/{len(req_pref_set)} travel types ({', '.join(matched_prefs)}).",
                    )
                )
        elif key in preferred_keys:
            points += 20
            breakdown.append(
                ScoreFactor(
                    factor="saved_destination",
                    points=20,
                    reason="Present in your saved preferred destinations.",
                )
            )

        # 2. Travel style & pace alignment (up to 25 pts)
        if context.travel_style and context.travel_style in entry.styles:
            points += 15
            tags.append(f"Style: {context.travel_style}")
            breakdown.append(
                ScoreFactor(
                    factor="travel_style",
                    points=15,
                    reason=f"Well suited for '{context.travel_style}' travel style.",
                )
            )

        if context.preferred_trip_pace and context.preferred_trip_pace in entry.paces:
            points += 10
            tags.append(f"Pace: {context.preferred_trip_pace}")
            breakdown.append(
                ScoreFactor(
                    factor="trip_pace",
                    points=10,
                    reason=f"Fits your '{context.preferred_trip_pace}' trip pace.",
                )
            )

        # 3. Transport alignment (up to 15 pts)
        effective_modes = [m for m in context.transport_modes if m != "any"]
        if effective_modes:
            matched_modes = [m for m in effective_modes if m in entry.transports]
            if matched_modes:
                points += 15
                tags.append(f"Transport: {', '.join(matched_modes)}")
                breakdown.append(
                    ScoreFactor(
                        factor="transport",
                        points=15,
                        reason=f"Accessible via preferred transport ({', '.join(matched_modes)}).",
                    )
                )
        elif "any" in context.transport_modes:
            points += 5
            breakdown.append(
                ScoreFactor(
                    factor="transport",
                    points=5,
                    reason="Compatible with flexible transport preferences.",
                )
            )

        # 4. Saved wish-list boost (+15 pts)
        if key in preferred_keys:
            points += 15
            tags.append("Saved Wishlist")
            breakdown.append(
                ScoreFactor(
                    factor="preferred_destination",
                    points=15,
                    reason="Explicitly listed in your saved preferred destinations.",
                )
            )

        # 5. Active destination focus boost (+10 pts, or +25 pts when destination-only without preference filters)
        if context.active_destination and _normalize_dest_key(context.active_destination) == key:
            dest_pts = 25 if not req_pref_set else 10
            points += dest_pts
            tags.append("Current Selection")
            breakdown.append(
                ScoreFactor(
                    factor="current_destination",
                    points=dest_pts,
                    reason="Matches your requested destination.",
                )
            )

        # 6. Interest keyword match (up to 10 pts)
        if interest_tokens and entry.keywords:
            kw_matches = [
                tok
                for tok in interest_tokens
                if any(tok in kw or kw in tok for kw in entry.keywords)
            ]
            if kw_matches:
                kw_pts = min(10, 5 * len(kw_matches))
                points += kw_pts
                breakdown.append(
                    ScoreFactor(
                        factor="interests",
                        points=kw_pts,
                        reason=f"Aligns with saved interests ({', '.join(kw_matches[:3])}).",
                    )
                )

        # 7. Visit history novelty / familiarity signal
        is_visited = key in visited_keys
        if is_visited:
            tags.append("Previously Visited")
            if key not in preferred_keys and not (
                context.active_destination and _normalize_dest_key(context.active_destination) == key
            ):
                points = max(0, points - 5)
                breakdown.append(
                    ScoreFactor(
                        factor="trip_history_novelty",
                        points=-5,
                        reason="Previously planned/visited in trip history; unvisited destinations ranked slightly higher.",
                    )
                )
            else:
                breakdown.append(
                    ScoreFactor(
                        factor="trip_history",
                        points=0,
                        reason="Previously planned in your trip history.",
                    )
                )

        clamped_score = max(0, min(100, points))
        if clamped_score == 0 and not (
            context.active_destination and _normalize_dest_key(context.active_destination) == key
        ):
            continue

        reason_parts = [f.reason for f in breakdown if f.points >= 0]
        explanation = (
            " ".join(reason_parts)
            if reason_parts
            else "Matched against your active travel preferences."
        )

        scored.append(
            DestinationRecommendation(
                destination=entry.destination,
                country_or_region=entry.region,
                match_score=clamped_score,
                score_breakdown=breakdown,
                matched_preferences=matched_prefs,
                previously_visited=is_visited,
                explanation=explanation,
                suitability_tags=tags,
                source_attribution="TripMate Preference & Trip History Matcher",
            )
        )

    scored.sort(key=lambda d: (-d.match_score, d.previously_visited, d.destination.lower()))
    return scored[:limit]


def score_activity_place(
    place: PlaceRecord,
    *,
    requested_geoapify_categories: Sequence[str],
    context: EffectiveRecommendationContext,
) -> ActivityRecommendation:
    """Deterministically score a real Geoapify PlaceRecord using user preferences and context."""
    breakdown: List[ScoreFactor] = []
    matched_prefs: List[str] = []
    points = 20  # Base score for verified destination place returned for requested categories

    breakdown.append(
        ScoreFactor(
            factor="verified_place",
            points=20,
            reason=f"Verified destination place via {place.provider_id}.",
        )
    )

    place_cats = set(place.categories)
    req_set = set(requested_geoapify_categories)
    cat_hits = [
        req
        for req in req_set
        if req in place_cats or any(pc.startswith(f"{req}.") for pc in place_cats)
    ]
    if cat_hits:
        cat_pts = min(40, 20 * len(cat_hits))
        points += cat_pts
        breakdown.append(
            ScoreFactor(
                factor="category_match",
                points=cat_pts,
                reason=f"Matches preference categories ({', '.join(cat_hits[:2])}).",
            )
        )

    for pref in context.travel_preferences:
        pref_cats = set(map_preferences_to_geoapify_categories([pref]))
        if any(
            pc in place_cats or any(c.startswith(f"{pc}.") for c in place_cats)
            for pc in pref_cats
        ):
            matched_prefs.append(pref)

    searchable = f"{place.name or ''} {' '.join(place.categories)}".lower()
    text_signals = [*context.interests, *context.dietary_preferences]
    text_hits = [sig for sig in text_signals if sig.strip().lower() in searchable]
    if text_hits:
        hit_pts = min(20, 10 * len(text_hits))
        points += hit_pts
        breakdown.append(
            ScoreFactor(
                factor="interest_keyword",
                points=hit_pts,
                reason=f"Matches keyword(s): {', '.join(text_hits[:2])}.",
            )
        )

    if context.accessibility_preferences and place.facilities and place.facilities.wheelchair:
        points += 10
        breakdown.append(
            ScoreFactor(
                factor="accessibility",
                points=10,
                reason="Provider metadata reports wheelchair accessibility support.",
            )
        )

    if place.distance_meters is not None:
        max_easy_dist = 3500.0 if context.preferred_trip_pace == "relaxed" else 6000.0
        if place.distance_meters <= max_easy_dist:
            points += 10
            breakdown.append(
                ScoreFactor(
                    factor="proximity",
                    points=10,
                    reason=f"Convenient distance (~{round(place.distance_meters / 1000.0, 1)} km) for {context.preferred_trip_pace or 'balanced'} pace.",
                )
            )

    if place.opening_hours or (place.contact and place.contact.website):
        points += 10
        breakdown.append(
            ScoreFactor(
                factor="place_details",
                points=10,
                reason="Includes verified address, hours, or website details.",
            )
        )

    final_score = max(0, min(100, points))
    explanation = " ".join(f.reason for f in breakdown)
    primary_cat = place.categories[0] if place.categories else None

    return ActivityRecommendation(
        name=place.name or "Unnamed destination place",
        place_id=place.place_id,
        category=primary_cat,
        address=place.address.formatted if place.address else None,
        opening_hours=place.opening_hours,
        website=place.contact.website if place.contact else None,
        distance_meters=place.distance_meters,
        match_score=final_score,
        score_breakdown=breakdown,
        matched_preferences=matched_prefs,
        explanation=explanation,
        provider_id=place.provider_id,
        data_kind="static_reference",
        retrieved_at=place.retrieved_at,
    )


def score_accommodation_place(
    place: AccommodationPlaceRecord,
    *,
    context: EffectiveRecommendationContext,
    profile: Optional[UserTravelProfile],
) -> AccommodationRecommendation:
    """Deterministically score a real Geoapify accommodation place without synthetic pricing."""
    breakdown: List[ScoreFactor] = []
    matched_prefs: List[str] = []
    points = 25

    breakdown.append(
        ScoreFactor(
            factor="verified_lodging",
            points=25,
            reason=f"Verified lodging location via {place.provider_id} (no live rates claimed).",
        )
    )

    cats_joined = " ".join(place.categories).lower()
    searchable = f"{place.name or ''} {cats_joined}".lower()

    type_matches = [
        t for t in context.accommodation_types if t.strip().lower() in searchable or any(
            kw in searchable and cat_token in cats_joined
            for kw, cat_token in _ACCOMMODATION_TYPE_TO_CATEGORY
            if kw in t.strip().lower()
        )
    ]
    if type_matches:
        points += 30
        matched_prefs.extend(type_matches)
        breakdown.append(
            ScoreFactor(
                factor="accommodation_type",
                points=30,
                reason=f"Matches saved accommodation type ({', '.join(type_matches[:2])}).",
            )
        )

    if context.travel_style == "backpacking" and "hostel" in searchable:
        points += 15
        matched_prefs.append("backpacking")
        breakdown.append(
            ScoreFactor(
                factor="travel_style",
                points=15,
                reason="Hostel category suits backpacking travel style.",
            )
        )
    elif context.travel_style == "luxury" and ("resort" in searchable or "hotel" in searchable):
        points += 15
        matched_prefs.append("luxury")
        breakdown.append(
            ScoreFactor(
                factor="travel_style",
                points=15,
                reason="Hotel/resort category aligns with luxury stay preferences.",
            )
        )

    amenities = (
        [a.lower() for a in profile.accommodation_preferences.preferred_amenities]
        if profile
        else []
    )
    if (
        any("wi-fi" in a or "wifi" in a or "internet" in a for a in amenities)
        and place.facilities
        and place.facilities.internet_access
    ):
        points += 10
        breakdown.append(
            ScoreFactor(
                factor="amenities",
                points=10,
                reason="Provider metadata confirms internet/Wi-Fi availability.",
            )
        )

    if context.accessibility_preferences and place.facilities and place.facilities.wheelchair:
        points += 10
        breakdown.append(
            ScoreFactor(
                factor="accessibility",
                points=10,
                reason="Provider metadata indicates wheelchair accessibility.",
            )
        )

    if place.distance_meters is not None and place.distance_meters <= 3000.0:
        points += 10
        breakdown.append(
            ScoreFactor(
                factor="location",
                points=10,
                reason=f"Central proximity (~{round(place.distance_meters / 1000.0, 1)} km from city center).",
            )
        )

    if (place.address and place.address.formatted) or (place.contact and place.contact.website):
        points += 10
        breakdown.append(
            ScoreFactor(
                factor="completeness",
                points=10,
                reason="Includes verified address or official website.",
            )
        )

    final_score = max(0, min(100, points))
    explanation = " ".join(f.reason for f in breakdown)
    primary_cat = place.categories[0] if place.categories else "accommodation"

    return AccommodationRecommendation(
        name=place.name or "Unnamed accommodation",
        place_id=place.place_id,
        category=primary_cat,
        address=place.address.formatted if place.address else None,
        website=place.contact.website if place.contact else None,
        distance_meters=place.distance_meters,
        match_score=final_score,
        score_breakdown=breakdown,
        matched_preferences=matched_prefs,
        explanation=explanation,
        provider_id=place.provider_id,
        data_kind="static_reference",
        is_bookable=False,
        price_available=False,
        supports_live_pricing=False,
        retrieved_at=place.retrieved_at,
    )


def evaluate_style_and_budget_suitability(
    context: EffectiveRecommendationContext,
    sufficiency: RecommendationSufficiency,
    *,
    profile: Optional[UserTravelProfile],
) -> StyleBudgetSuitability:
    """Deterministically evaluate compatibility across budget, travel style, pace, and transport."""
    if not sufficiency.sufficient_for_personalization:
        return StyleBudgetSuitability(
            status="insufficient_data",
            compatibility_score=None,
            budget_suitability="No budget or preference signals were provided yet.",
            travel_style_summary="Travel style not specified.",
            pace_summary="Trip pace not specified.",
            transport_summary="Transport preferences not specified.",
            dietary_and_accessibility_notes=[],
            recommendations=[
                "Create a Travel Profile or supply preferences/destination to generate personalized suitability insights."
            ],
        )

    notes: List[str] = []
    recs: List[str] = []
    score = 80
    status_val: str = "aligned"

    currency = context.currency or (
        profile.preferred_currency.value if (profile and profile.preferred_currency) else None
    )
    curr_label = f" {currency}" if currency else ""

    # Budget evaluation (strictly without fabricating destination cost benchmarks)
    if context.budget_amount is not None:
        if (
            context.budget_range_min is not None
            and context.budget_range_max is not None
        ):
            if context.budget_amount < context.budget_range_min:
                status_val = "caution"
                score -= 20
                budget_text = (
                    f"Request budget ({context.budget_amount:,.0f}{curr_label}) is below your saved "
                    f"typical minimum ({context.budget_range_min:,.0f}{curr_label})."
                )
                recs.append(
                    "Consider shortening trip duration or choosing budget-friendly transport/stays."
                )
            elif context.budget_amount > context.budget_range_max:
                budget_text = (
                    f"Request budget ({context.budget_amount:,.0f}{curr_label}) exceeds your typical "
                    f"profile range ({context.budget_range_min:,.0f}–{context.budget_range_max:,.0f}{curr_label}), giving extra flexibility."
                )
            else:
                budget_text = (
                    f"Request budget ({context.budget_amount:,.0f}{curr_label}) fits cleanly inside your saved "
                    f"range ({context.budget_range_min:,.0f}–{context.budget_range_max:,.0f}{curr_label})."
                )
        else:
            budget_text = f"Target trip budget set to {context.budget_amount:,.0f}{curr_label}."
    elif context.budget_range_min is not None or context.budget_range_max is not None:
        lo = f"{context.budget_range_min:,.0f}" if context.budget_range_min is not None else "0"
        hi = f"{context.budget_range_max:,.0f}" if context.budget_range_max is not None else "flexible"
        budget_text = f"Using saved profile budget range ({lo}–{hi}{curr_label}) without inventing exact trip pricing."
    else:
        budget_text = "No budget range configured; add a budget to check affordability limits."

    # Style vs transport / accommodation checks
    style = context.travel_style
    if style:
        style_summary = f"Active travel style: {style.replace('_', ' ')}."
        if style == "luxury" and context.transport_modes == ["bus"]:
            status_val = "caution"
            score -= 15
            recs.append("Luxury travel style pairs better with flight or rail options than bus-only transit.")
        elif style in ("budget", "backpacking") and any("resort" in t.lower() for t in context.accommodation_types):
            status_val = "caution"
            score -= 10
            recs.append("Your saved accommodation types include resorts, which may stretch a budget/backpacking style.")
    else:
        style_summary = "Travel style not specified (recommendations weighted by your activity preferences)."

    if context.preferred_trip_pace:
        pace_summary = f"Preferred pace is '{context.preferred_trip_pace}'."
        if context.preferred_trip_pace == "relaxed" and len(context.travel_preferences) >= 5:
            status_val = "caution"
            score -= 10
            recs.append(
                f"You selected {len(context.travel_preferences)} activity themes with a relaxed pace; prioritize top 2–3 themes per trip."
            )
    else:
        pace_summary = "Trip pace not specified; balanced pacing assumed when ordering distances."

    if context.transport_modes:
        transport_summary = f"Transport preference(s): {', '.join(context.transport_modes)}."
    else:
        transport_summary = "Transport preference open (any mode considered)."

    if context.dietary_preferences:
        notes.append(f"Dietary preferences preserved: {', '.join(context.dietary_preferences)}.")
    if context.accessibility_preferences:
        notes.append(
            f"Accessibility preferences checked against available place metadata: {', '.join(context.accessibility_preferences)}."
        )

    score = max(0, min(100, score))
    return StyleBudgetSuitability(
        status=status_val,  # type: ignore[arg-type]
        compatibility_score=score,
        budget_suitability=budget_text,
        travel_style_summary=style_summary,
        pace_summary=pace_summary,
        transport_summary=transport_summary,
        dietary_and_accessibility_notes=notes,
        recommendations=recs,
    )


class PersonalizedRecommendationService:
    """Deterministic personalized recommendation engine using saved profiles, history, and Places providers."""

    def __init__(
        self,
        *,
        profile_store: Optional[BaseTravelProfileStore] = None,
        trip_store: Optional[BaseTripStore] = None,
        provider_registry: Optional[ProviderRegistry] = None,
        adapter_factory: Optional[Callable[..., BasePlacesAdapter]] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self._profile_store = profile_store
        self._trip_store = trip_store
        self._provider_registry = provider_registry
        self._adapter_factory = adapter_factory or get_places_adapter
        self._transport = transport

    def _get_profile_store(self) -> BaseTravelProfileStore:
        return self._profile_store or get_travel_profile_store()

    def _get_trip_store(self) -> BaseTripStore:
        return self._trip_store or get_trip_store()

    async def recommend(self, request: RecommendationRequest) -> RecommendationResponse:
        now = datetime.now(timezone.utc)
        rec_id = f"rec_{uuid4().hex[:12]}"

        profile: Optional[UserTravelProfile] = None
        if request.profile_id:
            profile = self._get_profile_store().get(request.profile_id)
            if profile is None:
                raise ProfileNotFoundError(
                    f"Travel profile '{request.profile_id}' was not found."
                )

        referenced_trip: Optional[StoredTripRecord] = None
        if request.request_id:
            referenced_trip = self._get_trip_store().get(request.request_id)
            if referenced_trip is None:
                raise ReferencedTripNotFoundError(
                    f"Trip request '{request.request_id}' was not found."
                )
            if (
                request.profile_id is not None
                and referenced_trip.profile_id != request.profile_id
            ):
                raise RecommendationOwnershipError(
                    f"Trip request '{request.request_id}' does not belong to profile '{request.profile_id}'."
                )

        history_records = (
            self._get_trip_store().list_summaries_by_profile(profile.profile_id)
            if profile is not None
            else []
        )

        context, sufficiency, override_notes = _resolve_effective_context(
            request,
            profile,
            referenced_trip,
            history_records,
        )
        warnings: List[str] = [*override_notes]
        provider_sources: List[ProviderSourceMeta] = [
            ProviderSourceMeta(
                domain="destinations",
                provider_id="tripmate_preference_matcher",
                data_kind="static_reference",
                retrieved_at=now,
                attribution="TripMate AI deterministic preference & history catalog (no live pricing/ratings).",
                status="available" if sufficiency.sufficient_for_personalization else "unavailable",
            )
        ]

        if not sufficiency.sufficient_for_personalization:
            suitability = evaluate_style_and_budget_suitability(
                context,
                sufficiency,
                profile=profile,
            )
            return RecommendationResponse(
                recommendation_id=rec_id,
                status="insufficient_data",
                generated_at=now,
                profile_id=context.profile_id,
                active_destination=context.active_destination,
                sufficiency=sufficiency,
                effective_context=context,
                destinations=[],
                activities=[],
                accommodations=[],
                suitability_assessment=suitability,
                provider_sources=provider_sources,
                warnings=warnings,
                insufficient_data_reasons=[
                    "Insufficient personalization signals: save preferences in your Travel Profile or provide a destination, travel preferences, or interests."
                ],
            )

        # 1. Deterministic Destination Recommendations
        destinations = score_destinations(
            context,
            profile,
            limit=request.max_results_per_category,
        )

        # Resolve active_destination for real-world place discovery if none explicitly requested
        discovery_destination = context.active_destination
        if not discovery_destination:
            if destinations:
                discovery_destination = destinations[0].destination
                warnings.append(
                    f"No specific destination was supplied; discovering places for top recommended destination '{discovery_destination}'."
                )
            elif profile and profile.preferred_destinations:
                discovery_destination = _display_dest_name(profile.preferred_destinations[0])

        context = context.model_copy(update={"active_destination": discovery_destination})

        suitability = evaluate_style_and_budget_suitability(
            context,
            sufficiency,
            profile=profile,
        )

        # Determine whether hotel recommendations should run
        should_discover_hotels = request.include_accommodations
        if (
            profile is not None
            and request.include_accommodations is True
            and profile.accommodation_preferences.include_hotel_recommendations is False
            and not request.accommodation_types
        ):
            should_discover_hotels = False
            warnings.append(
                "Accommodation recommendations skipped per saved Travel Profile hotel preference."
            )

        activities: List[ActivityRecommendation] = []
        accommodations: List[AccommodationRecommendation] = []

        if discovery_destination and (request.include_activities or should_discover_hotels):
            act_recs, acc_recs, place_sources, place_warnings = await self._discover_places(
                discovery_destination=discovery_destination,
                context=context,
                profile=profile,
                include_activities=request.include_activities,
                include_accommodations=should_discover_hotels,
                limit=request.max_results_per_category,
                now=now,
            )
            activities = act_recs
            accommodations = acc_recs
            provider_sources.extend(place_sources)
            warnings.extend(place_warnings)

        has_place_failure = any(src.status in ("failed", "unavailable") for src in provider_sources if src.domain != "destinations")
        overall_status: str = "completed"
        if has_place_failure or (
            discovery_destination
            and request.include_activities
            and not activities
            and not destinations
        ):
            overall_status = "partial" if destinations else "failed"
        elif has_place_failure:
            overall_status = "partial"

        return RecommendationResponse(
            recommendation_id=rec_id,
            status=overall_status,  # type: ignore[arg-type]
            generated_at=now,
            profile_id=context.profile_id,
            active_destination=discovery_destination,
            sufficiency=sufficiency,
            effective_context=context,
            destinations=destinations,
            activities=activities,
            accommodations=accommodations,
            suitability_assessment=suitability,
            provider_sources=provider_sources,
            warnings=list(dict.fromkeys(warnings)),
            insufficient_data_reasons=[],
        )

    async def _discover_places(
        self,
        *,
        discovery_destination: str,
        context: EffectiveRecommendationContext,
        profile: Optional[UserTravelProfile],
        include_activities: bool,
        include_accommodations: bool,
        limit: int,
        now: datetime,
    ) -> Tuple[
        List[ActivityRecommendation],
        List[AccommodationRecommendation],
        List[ProviderSourceMeta],
        List[str],
    ]:
        registry = self._provider_registry or get_provider_registry()
        candidates = registry.get_fallback_candidates(ProviderCategory.HOTELS_AND_PLACES)

        adapters: List[BasePlacesAdapter] = []
        for provider in candidates:
            try:
                adapter = self._adapter_factory(
                    provider.provider_id,
                    registry=registry,
                    transport=self._transport,
                )
                adapters.append(adapter)
            except ProviderError:
                continue

        sources: List[ProviderSourceMeta] = []
        warnings: List[str] = []

        if not adapters:
            if include_activities:
                sources.append(
                    ProviderSourceMeta(
                        domain="destination_activities",
                        provider_id="geoapify",
                        data_kind="unavailable",
                        retrieved_at=now,
                        attribution=None,
                        status="unavailable",
                    )
                )
            if include_accommodations:
                sources.append(
                    ProviderSourceMeta(
                        domain="accommodations",
                        provider_id="geoapify",
                        data_kind="unavailable",
                        retrieved_at=now,
                        attribution=None,
                        status="unavailable",
                    )
                )
            warnings.append(
                "No real-world places/accommodation provider (e.g., Geoapify) is currently configured; returning preference-based destination and suitability insights only."
            )
            return [], [], sources, warnings

        coords: Optional[PlaceCoordinates] = None
        place_id_filter: Optional[str] = None
        used_adapter: Optional[BasePlacesAdapter] = None
        geo_attribution: Optional[str] = None

        for adapter in adapters:
            try:
                geocoded = await adapter.geocode_location(discovery_destination)
            except ProviderError as exc:
                if exc.category.value != "not_implemented":
                    warnings.append(
                        f"Destination geocoding failed on '{adapter.provider.provider_id}' ({exc.category.value}): {sanitize_secret_message(str(exc))}"
                    )
                continue
            if geocoded is not None and (geocoded.coordinates is not None or geocoded.place_id):
                coords = geocoded.coordinates
                place_id_filter = geocoded.place_id
                geo_attribution = geocoded.attribution
                used_adapter = adapter
                break

        if used_adapter is None:
            warnings.append(
                f"Could not resolve location coordinates for '{discovery_destination}' via external places providers."
            )
            if include_activities:
                sources.append(
                    ProviderSourceMeta(
                        domain="destination_activities",
                        provider_id=adapters[0].provider.provider_id,
                        data_kind="unavailable",
                        retrieved_at=now,
                        status="failed",
                    )
                )
            if include_accommodations:
                sources.append(
                    ProviderSourceMeta(
                        domain="accommodations",
                        provider_id=adapters[0].provider.provider_id,
                        data_kind="unavailable",
                        retrieved_at=now,
                        status="failed",
                    )
                )
            return [], [], sources, warnings

        activities: List[ActivityRecommendation] = []
        accommodations: List[AccommodationRecommendation] = []
        pid = used_adapter.provider.provider_id

        run_activities = include_activities and used_adapter.supports(
            PlacesCapability.ATTRACTION_DISCOVERY
        )
        run_accommodations = include_accommodations and used_adapter.supports(
            PlacesCapability.ACCOMMODATION_DISCOVERY
        )

        geo_categories: List[str] = []
        pending_tasks: List[Tuple[str, Any]] = []

        if run_activities:
            geo_categories = map_preferences_to_geoapify_categories(context.travel_preferences)
            if context.dietary_preferences:
                for cat in ("catering.restaurant", "catering.cafe"):
                    if cat not in geo_categories:
                        geo_categories.append(cat)
            pending_tasks.append(
                (
                    "activities",
                    used_adapter.search_places(
                        PlaceSearchQuery(
                            categories=geo_categories,
                            latitude=coords.latitude if coords else None,
                            longitude=coords.longitude if coords else None,
                            place_id_filter=place_id_filter if not coords else None,
                            radius_meters=10000,
                            limit=min(limit * 3, 30),
                        )
                    ),
                )
            )

        if run_accommodations:
            acc_categories = _map_accommodation_categories(
                context.accommodation_types,
                context.travel_style,
            )
            pending_tasks.append(
                (
                    "accommodations",
                    used_adapter.search_accommodations(
                        AccommodationSearchQuery(
                            categories=acc_categories,
                            latitude=coords.latitude if coords else None,
                            longitude=coords.longitude if coords else None,
                            place_id_filter=place_id_filter if not coords else None,
                            radius_meters=8000,
                            limit=min(limit * 3, 25),
                        )
                    ),
                )
            )

        gathered_results: Dict[str, Any] = {}
        if len(pending_tasks) == 1:
            kind, coro = pending_tasks[0]
            try:
                gathered_results[kind] = await coro
            except Exception as exc:
                gathered_results[kind] = exc
        elif len(pending_tasks) > 1:
            outcomes = await asyncio.gather(
                *(coro for _, coro in pending_tasks),
                return_exceptions=True,
            )
            for (kind, _), outcome in zip(pending_tasks, outcomes):
                gathered_results[kind] = outcome

        if run_activities:
            act_outcome = gathered_results["activities"]
            if isinstance(act_outcome, ProviderError):
                warnings.append(
                    f"Activity discovery failed on '{pid}' ({act_outcome.category.value}): {sanitize_secret_message(str(act_outcome))}"
                )
                sources.append(
                    ProviderSourceMeta(
                        domain="destination_activities",
                        provider_id=pid,
                        data_kind="unavailable",
                        retrieved_at=now,
                        status="failed",
                    )
                )
            elif isinstance(act_outcome, BaseException):
                raise act_outcome
            else:
                deduped = _deduplicate_places(act_outcome)
                scored_acts = [
                    score_activity_place(
                        place,
                        requested_geoapify_categories=geo_categories,
                        context=context,
                    )
                    for place in deduped
                ]
                scored_acts.sort(
                    key=lambda a: (
                        -a.match_score,
                        a.distance_meters if a.distance_meters is not None else float("inf"),
                        a.name.lower(),
                    )
                )
                activities = scored_acts[:limit]
                sources.append(
                    ProviderSourceMeta(
                        domain="destination_activities",
                        provider_id=pid,
                        data_kind="static_reference",
                        retrieved_at=now,
                        attribution=geo_attribution or (deduped[0].attribution if deduped else None),
                        status="available" if activities else "unavailable",
                    )
                )

        if run_accommodations:
            hotel_outcome = gathered_results["accommodations"]
            if isinstance(hotel_outcome, ProviderError):
                warnings.append(
                    f"Accommodation discovery failed on '{pid}' ({hotel_outcome.category.value}): {sanitize_secret_message(str(hotel_outcome))}"
                )
                sources.append(
                    ProviderSourceMeta(
                        domain="accommodations",
                        provider_id=pid,
                        data_kind="unavailable",
                        retrieved_at=now,
                        status="failed",
                    )
                )
            elif isinstance(hotel_outcome, BaseException):
                raise hotel_outcome
            else:
                scored_hotels = [
                    score_accommodation_place(
                        hotel,
                        context=context,
                        profile=profile,
                    )
                    for hotel in hotel_outcome
                ]
                scored_hotels.sort(
                    key=lambda h: (
                        -h.match_score,
                        h.distance_meters if h.distance_meters is not None else float("inf"),
                        h.name.lower(),
                    )
                )
                accommodations = scored_hotels[:limit]
                sources.append(
                    ProviderSourceMeta(
                        domain="accommodations",
                        provider_id=pid,
                        data_kind="static_reference",
                        retrieved_at=now,
                        attribution=geo_attribution
                        or (hotel_outcome[0].attribution if hotel_outcome else None)
                        or "Place discovery only; live room pricing and booking availability are not provided.",
                        status="available" if accommodations else "unavailable",
                    )
                )

        return activities, accommodations, sources, warnings
