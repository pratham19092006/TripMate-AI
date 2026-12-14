import json
import math
import re
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Dict, List, Literal, Mapping, Optional, Sequence, Tuple

from pydantic import BaseModel, Field, ValidationError

from app.agents.base import BaseAgent
from app.agents.utils import normalize_destination_name, sanitize_secret_message
from app.graph.state import (
    ItineraryActivityItem,
    ItineraryDayItem,
    ItineraryPlanState,
)
from app.services.places.models import PlaceCoordinates, PlaceRecord
from app.services.providers import ProviderCategory, ProviderError
from app.services.routing.base import BaseRoutingAdapter
from app.services.routing.models import GeoCoordinate, MatrixQuery, TravelProfile
from app.services.weather.base import BaseWeatherAdapter
from app.services.weather.models import WeatherForecastQuery

if TYPE_CHECKING:
    from app.services.llm.gateway import LLMGateway

_WEEKDAY_ORDER = ["mo", "tu", "we", "th", "fr", "sa", "su"]
_OPENING_HOURS_RULE_RE = re.compile(
    r"^(?:(?P<days>[A-Za-z]{2}(?:-[A-Za-z]{2})?(?:,[A-Za-z]{2})*)\s+)?"
    r"(?P<start>\d{1,2}:\d{2})-(?P<end>\d{1,2}:\d{2})$"
)


def _haversine_km(a: PlaceCoordinates, b: PlaceCoordinates) -> float:
    """Great-circle distance in kilometers for spatial clustering."""
    r = 6371.0
    lat1, lon1 = math.radians(a.latitude), math.radians(a.longitude)
    lat2, lon2 = math.radians(b.latitude), math.radians(b.longitude)
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def _hhmm_to_minutes(hhmm: str) -> int:
    hours, mins = map(int, hhmm.split(":"))
    return hours * 60 + mins


def _minutes_to_hhmm(total_minutes: int) -> str:
    hours = total_minutes // 60
    mins = total_minutes % 60
    return f"{hours:02d}:{mins:02d}"


def _parse_weekday_set(days_expr: Optional[str]) -> Optional[set[int]]:
    if not days_expr:
        return set(range(7))
    result: set[int] = set()
    for part in days_expr.lower().split(","):
        part = part.strip()
        if "-" in part:
            start_s, end_s = part.split("-", 1)
            if start_s not in _WEEKDAY_ORDER or end_s not in _WEEKDAY_ORDER:
                return None
            i1 = _WEEKDAY_ORDER.index(start_s)
            i2 = _WEEKDAY_ORDER.index(end_s)
            if i1 <= i2:
                result.update(range(i1, i2 + 1))
            else:
                result.update(range(i1, 7))
                result.update(range(0, i2 + 1))
        elif part in _WEEKDAY_ORDER:
            result.add(_WEEKDAY_ORDER.index(part))
        else:
            return None
    return result


def is_slot_within_opening_hours(
    opening_hours: Optional[str],
    visit_date: date,
    slot_start_hhmm: str,
    slot_end_hhmm: str,
) -> Optional[bool]:
    """Check whether a slot fits verified OSM opening hours.

    Returns True if confirmed open, False if explicitly closed/outside hours,
    or None if opening_hours is missing or uses complex unparsed syntax.
    """
    if not opening_hours or not opening_hours.strip():
        return None
    cleaned = opening_hours.strip()
    if cleaned == "24/7":
        return True

    slot_start = _hhmm_to_minutes(slot_start_hhmm)
    slot_end = _hhmm_to_minutes(slot_end_hhmm)
    weekday = visit_date.weekday()

    matched_any_rule = False
    for segment in cleaned.split(";"):
        seg = segment.strip()
        if not seg:
            continue
        m = _OPENING_HOURS_RULE_RE.match(seg)
        if not m:
            continue
        matched_any_rule = True
        allowed_days = _parse_weekday_set(m.group("days"))
        if allowed_days is None:
            return None
        if weekday not in allowed_days:
            continue
        open_m = _hhmm_to_minutes(m.group("start"))
        close_m = _hhmm_to_minutes(m.group("end"))
        if open_m <= slot_start and slot_end <= close_m:
            return True

    return False if matched_any_rule else None


def _cluster_places_by_day(
    places: List[PlaceRecord],
    num_days: int,
    anchor: Optional[PlaceCoordinates],
) -> List[List[PlaceRecord]]:
    """Group places into geographically coherent day buckets."""
    if num_days <= 1 or len(places) <= 1:
        buckets: List[List[PlaceRecord]] = [[] for _ in range(max(1, num_days))]
        buckets[0] = list(places)
        return buckets

    max_per_day = max(1, math.ceil(len(places) / num_days))
    buckets = [[] for _ in range(num_days)]

    with_coords = [p for p in places if p.coordinates is not None]
    without_coords = [p for p in places if p.coordinates is None]

    remaining = list(with_coords)
    # Seed each day with a distinct spatial anchor (starting farthest from center or evenly spaced)
    if remaining:
        if anchor is not None:
            remaining.sort(key=lambda p: _haversine_km(anchor, p.coordinates))  # type: ignore[arg-type]
        step = max(1, len(remaining) // num_days)
        for day_idx in range(num_days):
            if not remaining:
                break
            pick_idx = min(day_idx * step, len(remaining) - 1) if day_idx > 0 else 0
            # Re-check index bounds after pops
            pick_idx = min(pick_idx, len(remaining) - 1)
            buckets[day_idx].append(remaining.pop(pick_idx))

    # Assign remaining geo-located places to the nearest day cluster with capacity
    for place in remaining:
        assert place.coordinates is not None
        best_day = min(
            range(num_days),
            key=lambda d: (
                len(buckets[d]) >= max_per_day,
                (
                    _haversine_km(buckets[d][-1].coordinates, place.coordinates)  # type: ignore[arg-type]
                    if buckets[d] and buckets[d][-1].coordinates
                    else float("inf")
                ),
                len(buckets[d]),
            ),
        )
        buckets[best_day].append(place)

    # Order within each day via nearest-neighbor from anchor
    for day_idx in range(num_days):
        day_places = buckets[day_idx]
        if len(day_places) > 1:
            ordered: List[PlaceRecord] = []
            pool = list(day_places)
            curr = anchor or pool[0].coordinates
            while pool:
                if curr is None:
                    ordered.append(pool.pop(0))
                    continue
                next_idx = min(
                    range(len(pool)),
                    key=lambda i: (
                        _haversine_km(curr, pool[i].coordinates)  # type: ignore[arg-type]
                        if pool[i].coordinates
                        else float("inf")
                    ),
                )
                chosen = pool.pop(next_idx)
                ordered.append(chosen)
                if chosen.coordinates is not None:
                    curr = chosen.coordinates
            buckets[day_idx] = ordered

    # Distribute places lacking coordinates across days with fewest items
    for place in without_coords:
        target_day = min(range(num_days), key=lambda d: len(buckets[d]))
        buckets[target_day].append(place)

    return buckets


class _LLMSuggestedActivity(BaseModel):
    title: str = Field(..., min_length=2, max_length=120)
    description: str = Field(..., min_length=4, max_length=320)
    category: Literal["attraction", "free_time", "meal"] = "attraction"


class _LLMSuggestedDay(BaseModel):
    day_number: int = Field(..., ge=1)
    title: str = Field(..., min_length=2, max_length=140)
    activities: List[_LLMSuggestedActivity] = Field(default_factory=list)


class _LLMItineraryResponse(BaseModel):
    days: List[_LLMSuggestedDay] = Field(default_factory=list)


def _extract_json_payload(raw_text: str) -> str:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    first_brace = cleaned.find("{")
    last_brace = cleaned.rfind("}")
    if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
        return cleaned[first_brace : last_brace + 1]
    return cleaned


def _parse_llm_itinerary(raw_text: str) -> _LLMItineraryResponse:
    from app.services.llm.base import IntentModelOutputError

    try:
        parsed = json.loads(_extract_json_payload(raw_text))
        validated = _LLMItineraryResponse.model_validate(parsed)
    except (json.JSONDecodeError, ValidationError, TypeError, ValueError) as exc:
        raise IntentModelOutputError(
            f"Malformed itinerary JSON from LLM provider: {exc}",
            category="invalid_json",
        ) from exc
    if not validated.days:
        raise IntentModelOutputError(
            "LLM itinerary output contained zero days.",
            category="validation_error",
        )
    return validated


_GENERAL_AI_SLOTS: Tuple[Tuple[str, str, int], ...] = (
    ("09:30", "11:30", 120),
    ("14:00", "16:00", 120),
    ("16:30", "18:00", 90),
)


_PREFERENCE_ACTIVITY_THEMES: Mapping[str, Tuple[str, str]] = {
    "beaches": (
        "Morning Coastal Stroll & Beachfront Time",
        "Enjoy relaxed shoreline time and scenic sea views around the main coastal area of {dest} (verify tide & safety flags locally).",
    ),
    "heritage & culture": (
        "Historic Quarter & Heritage Walk",
        "Explore traditional streets, monuments, and cultural landmarks around {dest} (verify local entry hours).",
    ),
    "local food": (
        "Local Culinary Neighborhood Walk",
        "Sample regional dishes and market snacks in popular dining streets of {dest}.",
    ),
    "nature & wildlife": (
        "Scenic Park & Nature Overlook",
        "Visit scenic viewpoints, botanical gardens, or green trails in {dest}.",
    ),
    "adventure": (
        "Outdoor Excursion & Scenic Trail",
        "Spend active morning hours on outdoor excursions suitable for {dest} (confirm licensed local operators on arrival).",
    ),
    "sightseeing": (
        "Signature Neighborhood & Landmark Tour",
        "Discover iconic districts, public squares, and waterfront or cityscape viewpoints in {dest}.",
    ),
    "relaxation": (
        "Slow-Paced Neighborhood Lounge & Promenade",
        "Unwind at quiet cafes, scenic boardwalks, or wellness spots in {dest}.",
    ),
    "shopping": (
        "Local Artisans & Craft Bazaars",
        "Browse local craft shops, textiles, and souvenirs around {dest} market streets.",
    ),
    "nightlife": (
        "Sunset Promenade & Evening District",
        "Take an evening walk along vibrant waterfronts or social dining avenues in {dest}.",
    ),
    "family friendly": (
        "Family Park & Interactive Discovery",
        "Enjoy open parks, promenades, or cultural centers suited for all ages in {dest}.",
    ),
}


class ItineraryAgent(BaseAgent):
    """Operational Day-Wise Itinerary Agent using verified TripState research + LLM guidance."""

    agent_id = "itinerary_agent"
    display_name = "Itinerary Agent"
    description = (
        "Synthesizes structured, non-overlapping day-wise itineraries from verified "
        "attractions, accommodation location, routing data, weather forecasts, and "
        "clearly labeled general AI suggestions when verified places are unavailable."
    )
    implemented = True
    required_state_fields = (
        "destination",
        "departure_date",
        "return_date",
        "trip_duration_days",
        "travelers",
    )
    output_state_fields = ("itinerary_plan",)
    provider_categories = (
        ProviderCategory.MAPS_AND_ROUTING,
        ProviderCategory.WEATHER,
        ProviderCategory.LLM,
    )

    def __init__(
        self,
        routing_adapter: Optional[BaseRoutingAdapter] = None,
        weather_adapter: Optional[BaseWeatherAdapter] = None,
        llm_gateway: Optional["LLMGateway"] = None,
    ) -> None:
        self._routing_adapter = routing_adapter
        self._weather_adapter = weather_adapter
        self._llm_gateway = llm_gateway

    def _build_general_day_suggestions(
        self,
        *,
        destination_name: str,
        day_num: int,
        duration_days: int,
        preferences: Sequence[str],
        llm_day: Optional[_LLMSuggestedDay] = None,
        slots_to_fill: Sequence[Tuple[str, str, int]] = _GENERAL_AI_SLOTS[:2],
    ) -> List[ItineraryActivityItem]:
        """Build clearly labeled non-overlapping general AI suggestions (never verified claims)."""
        items: List[ItineraryActivityItem] = []
        if llm_day is not None and llm_day.activities:
            for idx, (slot_start, slot_end, slot_dur) in enumerate(slots_to_fill):
                if idx >= len(llm_day.activities):
                    break
                act = llm_day.activities[idx]
                cat = act.category if act.category in ("attraction", "free_time", "meal") else "attraction"
                items.append(
                    ItineraryActivityItem(
                        title=act.title.strip(),
                        category=cat,
                        description=act.description.strip(),
                        start_time=slot_start,
                        end_time=slot_end,
                        duration_minutes=slot_dur,
                        location_name=None,
                        address=None,
                        coordinates=None,
                        travel_distance_meters=None,
                        travel_duration_seconds=None,
                        source_place_id=None,
                        source_provider=None,
                        is_confirmed=False,
                        data_source_note="General AI travel suggestion (unverified venue details; confirm locally).",
                    )
                )
            if items:
                return items

        pref_keys = [str(p).strip().lower() for p in preferences if str(p).strip()]
        if not pref_keys:
            pref_keys = ["sightseeing", "local food"]

        for idx, (slot_start, slot_end, slot_dur) in enumerate(slots_to_fill):
            if day_num == 1 and idx == 0:
                title = f"{destination_name} Arrival Orientation & Old Quarter Walk"
                desc = (
                    f"Settle in after arrival and take an introductory stroll through the central "
                    f"district of {destination_name} (general AI suggestion; no live schedule lookup)."
                )
            elif day_num == duration_days and idx == len(slots_to_fill) - 1:
                title = f"{destination_name} Final Stroll & Departure Preparation"
                desc = (
                    f"Flexible wrap-up exploration and souvenir pickup near your transit hub in "
                    f"{destination_name} before departure."
                )
            else:
                pref_key = pref_keys[(day_num + idx - 1) % len(pref_keys)]
                theme_pair = _PREFERENCE_ACTIVITY_THEMES.get(
                    pref_key,
                    (
                        f"{destination_name} Guided Area Exploration",
                        f"Flexible sightseeing tailored to {pref_key} interests in {destination_name}.",
                    ),
                )
                title = f"{theme_pair[0]} ({destination_name})"
                desc = theme_pair[1].format(dest=destination_name)

            items.append(
                ItineraryActivityItem(
                    title=title,
                    category="attraction",
                    description=desc,
                    start_time=slot_start,
                    end_time=slot_end,
                    duration_minutes=slot_dur,
                    location_name=None,
                    address=None,
                    coordinates=None,
                    travel_distance_meters=None,
                    travel_duration_seconds=None,
                    source_place_id=None,
                    source_provider=None,
                    is_confirmed=False,
                    data_source_note="General AI travel suggestion (unverified venue details; confirm locally).",
                )
            )
        return items

    async def _generate_llm_itinerary(
        self,
        *,
        destination_name: str,
        source_name: Optional[str],
        departure_iso: str,
        return_iso: str,
        duration_days: int,
        travelers: int,
        preferences: Sequence[str],
        transport_note: Optional[str],
        accommodation_name: Optional[str],
        weather_by_date: Mapping[str, str],
        must_visit_places: Sequence[str] = (),
    ) -> Tuple[Optional[_LLMItineraryResponse], Optional[str], Optional[str]]:
        """Invoke LLMGateway cleanly for day-wise general suggestions; return (plan, provider_id, warning)."""
        if self._llm_gateway is None:
            return None, None, None

        context_lines = [
            f"Destination: {destination_name}",
            f"Origin: {source_name or 'Unspecified'}",
            f"Dates: {departure_iso} to {return_iso} ({duration_days} days)",
            f"Travelers: {travelers}",
            f"Travel preferences: {', '.join(preferences) if preferences else 'General sightseeing'}",
        ]
        if transport_note:
            context_lines.append(transport_note)
        if accommodation_name:
            context_lines.append(f"Suggested accommodation base: {accommodation_name}")
        if weather_by_date:
            weather_preview = "; ".join(f"{k}: {v}" for k, v in list(weather_by_date.items())[:5])
            context_lines.append(f"Forecast summary: {weather_preview}")
        if must_visit_places:
            context_lines.append(
                "Must-visit places requested by traveler (include all across the trip days): "
                + ", ".join(must_visit_places)
            )

        messages = [
            {
                "role": "system",
                "content": (
                    "You are TripMate AI's itinerary planner. Return ONLY valid JSON matching: "
                    '{"days":[{"day_number":1,"title":"Day theme","activities":[{"title":"Activity name","description":"Brief practical description","category":"attraction"}]}]}. '
                    "Rules: Include exact day_number 1..N for every trip day. Provide 2-3 activities per day. "
                    "Do NOT invent external place IDs, ticket prices, exact street addresses, or guaranteed opening hours; keep suggestions general, helpful, and honest."
                ),
            },
            {
                "role": "user",
                "content": "\n".join(context_lines),
            },
        ]

        try:
            parsed, meta = await self._llm_gateway.complete_structured_json(
                messages,
                _parse_llm_itinerary,
                temperature=0.2,
                max_tokens=1600,
            )
            warn = (
                "Optional itinerary context was trimmed to fit AI prompt limits; core trip constraints were preserved."
                if meta.context_reduced
                else None
            )
            return parsed, f"llm:{meta.provider_id}", warn
        except Exception as exc:
            from app.services.llm.base import IntentExtractionError, LLMConfigurationError

            if isinstance(exc, LLMConfigurationError):
                return None, None, None
            if isinstance(exc, IntentExtractionError):
                safe = sanitize_secret_message(exc.safe_message) or "LLM service unavailable"
                return (
                    None,
                    None,
                    f"Cloud AI itinerary assistance unavailable ({safe}); using structured general travel template suggestions.",
                )
            safe = sanitize_secret_message(str(exc)) or type(exc).__name__
            return (
                None,
                None,
                f"Cloud AI itinerary assistance failed ({safe}); using structured general travel template suggestions.",
            )

    async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
        destination_name = normalize_destination_name(str(state["destination"]))
        source_raw = str(state.get("source") or "").strip() or None
        departure_dt = date.fromisoformat(str(state["departure_date"]))
        return_dt = date.fromisoformat(str(state["return_date"]))
        if return_dt < departure_dt:
            raise ValueError("Return date must not precede departure date.")

        duration_days = int(state["trip_duration_days"])
        expected_days = (return_dt - departure_dt).days + 1
        if duration_days < 1 or duration_days != expected_days:
            raise ValueError(
                f"trip_duration_days ({duration_days}) does not match date span ({expected_days} days)."
            )

        travelers = int(state["travelers"])
        if travelers < 1:
            raise ValueError("Traveler count must be at least 1.")

        preferences = [str(p) for p in (state.get("travel_preferences") or [])]
        generated_at = datetime.now(timezone.utc)
        dest_research_raw = state.get("destination_research")
        dest_status = (
            ((state.get("agent_statuses") or {}).get("destination_activities_agent") or {}).get("status")
        )

        warnings: List[str] = []
        provider_errors: List[Dict[str, Any]] = []
        data_sources: List[str] = []

        attractions: List[PlaceRecord] = []
        seen_place_ids = set()
        if isinstance(dest_research_raw, Mapping):
            if dest_research_raw.get("primary_provider"):
                data_sources.append(str(dest_research_raw["primary_provider"]))
            for item in dest_research_raw.get("attractions") or []:
                place = item if isinstance(item, PlaceRecord) else PlaceRecord.model_validate(item)
                if place.place_id:
                    if place.place_id in seen_place_ids:
                        continue
                    seen_place_ids.add(place.place_id)
                attractions.append(place)
        elif dest_status in ("failed", "skipped"):
            warnings.append(
                f"Destination attractions research status is '{dest_status}'; generating general AI itinerary suggestions without verified venues."
            )
        else:
            warnings.append(
                "Destination attractions research unavailable; generating general AI itinerary suggestions without verified venues."
            )

        if not attractions and isinstance(dest_research_raw, Mapping):
            warnings.append(
                "Destination attractions research returned zero verified venues; schedule uses clearly labeled general AI suggestions."
            )

        # Accommodation base & anchor coordinates
        accommodation_name: Optional[str] = None
        anchor_coords: Optional[PlaceCoordinates] = None
        hotel_raw = state.get("hotel_research")
        if isinstance(hotel_raw, Mapping):
            accoms = hotel_raw.get("accommodations") or []
            if accoms and isinstance(accoms[0], Mapping):
                accommodation_name = accoms[0].get("name")
                c = accoms[0].get("coordinates")
                if isinstance(c, Mapping) and c.get("latitude") is not None and c.get("longitude") is not None:
                    anchor_coords = PlaceCoordinates(
                        latitude=float(c["latitude"]), longitude=float(c["longitude"])
                    )

        if anchor_coords is None and isinstance(dest_research_raw, Mapping):
            sl = dest_research_raw.get("search_location")
            if isinstance(sl, Mapping) and sl.get("latitude") is not None and sl.get("longitude") is not None:
                anchor_coords = PlaceCoordinates(
                    latitude=float(sl["latitude"]), longitude=float(sl["longitude"])
                )

        # Weather lookup (reuse TripState weather_info or optional injected adapter)
        weather_by_date: Dict[str, str] = {}
        weather_raw = state.get("weather_info")
        if weather_raw is None and self._weather_adapter is not None and anchor_coords is not None:
            try:
                forecast = await self._weather_adapter.get_forecast(
                    WeatherForecastQuery(
                        latitude=anchor_coords.latitude,
                        longitude=anchor_coords.longitude,
                        forecast_days=min(duration_days, 16),
                    )
                )
                weather_raw = forecast.model_dump(mode="json")
                data_sources.append(self._weather_adapter.provider.provider_id)
            except ProviderError as exc:
                provider_errors.append(
                    {
                        "provider_id": self._weather_adapter.provider.provider_id,
                        "capability": "weather_forecast",
                        "category": exc.category.value,
                        "message": sanitize_secret_message(str(exc)),
                    }
                )
                warnings.append(
                    f"Weather enrichment failed ({exc.category.value}); omitting daily weather summaries."
                )

        if isinstance(weather_raw, Mapping):
            if weather_raw.get("provider_id") and weather_raw["provider_id"] not in data_sources:
                data_sources.append(str(weather_raw["provider_id"]))
            for day_fc in weather_raw.get("daily") or []:
                if isinstance(day_fc, Mapping) and day_fc.get("date"):
                    desc = day_fc.get("weather_description") or "Forecast available"
                    tmin = day_fc.get("temp_min_c")
                    tmax = day_fc.get("temp_max_c")
                    temp_part = (
                        f" ({tmin}°C–{tmax}°C)"
                        if tmin is not None and tmax is not None
                        else ""
                    )
                    weather_by_date[str(day_fc["date"])] = f"{desc}{temp_part}"
        else:
            if not any("Weather" in w for w in warnings):
                warnings.append("Weather forecast unavailable; daily weather summaries are omitted.")

        transport_note = self._build_transport_note(state)
        must_visit_places = [
            str(p).strip()
            for p in (state.get("must_visit_places") or [])
            if str(p).strip()
        ]

        # Check routing adapter configuration safely before requesting distance matrices
        routing_configured = True
        if self._routing_adapter is None:
            routing_configured = False
            warnings.append("Routing matrix unavailable; inter-stop travel distances and durations are omitted.")
        else:
            prov = getattr(self._routing_adapter, "provider", None)
            if prov is not None and hasattr(prov, "has_credentials") and not prov.has_credentials():
                routing_configured = False
                warnings.append(
                    f"Routing provider '{prov.provider_id}' is not configured; inter-stop travel times omitted."
                )

        # Invoke LLMGateway when attractions are missing OR some days lack verified attractions
        day_buckets = (
            _cluster_places_by_day(attractions, duration_days, anchor_coords)
            if attractions
            else [[] for _ in range(duration_days)]
        )
        needs_ai_fill = not attractions or any(len(bucket) == 0 for bucket in day_buckets)
        llm_plan: Optional[_LLMItineraryResponse] = None
        if needs_ai_fill:
            llm_plan, llm_source, llm_warn = await self._generate_llm_itinerary(
                destination_name=destination_name,
                source_name=source_raw,
                departure_iso=departure_dt.isoformat(),
                return_iso=return_dt.isoformat(),
                duration_days=duration_days,
                travelers=travelers,
                preferences=preferences,
                transport_note=transport_note,
                accommodation_name=accommodation_name,
                weather_by_date=weather_by_date,
                must_visit_places=must_visit_places,
            )
            if llm_source and llm_source not in data_sources:
                data_sources.append(llm_source)
            if llm_warn:
                warnings.append(llm_warn)

        llm_days_by_num: Dict[int, _LLMSuggestedDay] = (
            {d.day_number: d for d in llm_plan.days} if llm_plan else {}
        )

        scheduled_ids: set[str] = set()
        days: List[ItineraryDayItem] = []
        highlights: List[str] = []

        attraction_slots = [
            ("09:30", "11:30", 120),
            ("14:00", "15:45", 105),
            ("16:15", "17:45", 90),
        ]

        for day_idx in range(duration_days):
            day_num = day_idx + 1
            current_date = departure_dt + timedelta(days=day_idx)
            date_iso = current_date.isoformat()
            candidates = day_buckets[day_idx]

            pair_metrics: Dict[Tuple[int, int], Tuple[Optional[float], Optional[float]]] = {}
            if routing_configured and self._routing_adapter is not None and len(candidates) >= 2:
                geo_candidates = [c for c in candidates if c.coordinates is not None]
                if len(geo_candidates) >= 2:
                    try:
                        matrix = await self._routing_adapter.get_distance_matrix(
                            MatrixQuery(
                                locations=[
                                    GeoCoordinate(
                                        latitude=c.coordinates.latitude,  # type: ignore[union-attr]
                                        longitude=c.coordinates.longitude,  # type: ignore[union-attr]
                                    )
                                    for c in geo_candidates
                                ],
                                profile=TravelProfile.DRIVING_CAR,
                            )
                        )
                        rid = self._routing_adapter.provider.provider_id
                        if rid not in data_sources:
                            data_sources.append(rid)
                        for i in range(len(geo_candidates) - 1):
                            dist_m = (
                                matrix.distances_meters[i][i + 1]
                                if i < len(matrix.distances_meters)
                                and i + 1 < len(matrix.distances_meters[i])
                                else None
                            )
                            dur_s = (
                                matrix.durations_seconds[i][i + 1]
                                if i < len(matrix.durations_seconds)
                                and i + 1 < len(matrix.durations_seconds[i])
                                else None
                            )
                            pair_metrics[(i, i + 1)] = (dist_m, dur_s)
                    except ProviderError as exc:
                        provider_errors.append(
                            {
                                "provider_id": self._routing_adapter.provider.provider_id,
                                "capability": "distance_matrix",
                                "category": exc.category.value,
                                "message": sanitize_secret_message(str(exc)),
                            }
                        )
                        warnings.append(
                            f"Routing matrix lookup failed on Day {day_num} ({exc.category.value}); travel times omitted."
                        )

            day_items: List[ItineraryActivityItem] = []
            scheduled_today: List[PlaceRecord] = []

            for slot_start, slot_end, slot_dur in attraction_slots:
                chosen: Optional[PlaceRecord] = None
                for candidate in candidates:
                    if candidate.place_id and candidate.place_id in scheduled_ids:
                        continue
                    oh_status = is_slot_within_opening_hours(
                        candidate.opening_hours, current_date, slot_start, slot_end
                    )
                    if oh_status is False:
                        continue
                    chosen = candidate
                    break

                if chosen is None:
                    continue

                if chosen.place_id:
                    scheduled_ids.add(chosen.place_id)
                idx_in_candidates = candidates.index(chosen)
                prev_idx = (
                    candidates.index(scheduled_today[-1])
                    if scheduled_today
                    else None
                )
                travel_dist, travel_dur = (
                    pair_metrics.get((prev_idx, idx_in_candidates), (None, None))
                    if prev_idx is not None
                    else (None, None)
                )
                scheduled_today.append(chosen)

                place_title = chosen.name or f"Explore {destination_name}"
                if len(highlights) < 5 and chosen.name:
                    highlights.append(chosen.name)

                oh_note = (
                    f"Opening hours: {chosen.opening_hours}"
                    if chosen.opening_hours
                    else "Opening hours unverified; confirm locally."
                )
                day_items.append(
                    ItineraryActivityItem(
                        title=place_title,
                        category="attraction",
                        description=(
                            f"Visit {place_title} ({', '.join(chosen.categories[:2]) or 'POI'}). {oh_note}"
                        ),
                        start_time=slot_start,
                        end_time=slot_end,
                        duration_minutes=slot_dur,
                        location_name=chosen.name,
                        address=chosen.address.formatted if chosen.address else None,
                        coordinates=chosen.coordinates,
                        travel_distance_meters=travel_dist,
                        travel_duration_seconds=travel_dur,
                        source_place_id=chosen.place_id or None,
                        source_provider=chosen.provider_id,
                        is_confirmed=True,
                        data_source_note=f"Place verified via {chosen.provider_id}; time slot suggested.",
                    )
                )

            for skipped_cand in candidates:
                if skipped_cand.place_id and skipped_cand.place_id not in scheduled_ids:
                    warnings.append(
                        f"Skipped '{skipped_cand.name or skipped_cand.place_id}' on {date_iso} due to opening hours or daily slot capacity."
                    )

            # Fill day with clearly labeled general AI suggestions when no verified attractions scheduled
            llm_day = llm_days_by_num.get(day_num)
            if not day_items:
                ai_items = self._build_general_day_suggestions(
                    destination_name=destination_name,
                    day_num=day_num,
                    duration_days=duration_days,
                    preferences=preferences,
                    llm_day=llm_day,
                    slots_to_fill=_GENERAL_AI_SLOTS[:2],
                )
                day_items.extend(ai_items)
                if len(highlights) < 5 and ai_items:
                    highlights.append(ai_items[0].title)

            # Insert lunch break and evening free time, keeping strict chronological order
            day_items.append(
                ItineraryActivityItem(
                    title="Lunch Break",
                    category="meal",
                    description=f"Suggested midday meal break near {destination_name} (no reservation implied).",
                    start_time="12:30",
                    end_time="13:30",
                    duration_minutes=60,
                    is_confirmed=False,
                    data_source_note="Suggested meal break (estimated).",
                )
            )
            day_items.append(
                ItineraryActivityItem(
                    title="Evening Leisure & Dinner",
                    category="free_time",
                    description="Suggested evening free time and local dining.",
                    start_time="18:30",
                    end_time="20:00",
                    duration_minutes=90,
                    is_confirmed=False,
                    data_source_note="Suggested free time (estimated).",
                )
            )
            day_items.sort(key=lambda item: _hhmm_to_minutes(item.start_time))

            if llm_day and not scheduled_today and llm_day.title.strip():
                day_title = llm_day.title.strip()
            elif day_num == 1:
                day_title = f"Arrival & {destination_name} Highlights"
            elif day_num == duration_days:
                day_title = f"{destination_name} Exploration & Departure"
            else:
                day_title = f"{destination_name} — Day {day_num} Exploration"

            day_notes_parts: List[str] = []
            if day_num == 1 and transport_note:
                day_notes_parts.append(transport_note)
            if not scheduled_today:
                day_notes_parts.append(
                    "General AI suggestions shown because verified attractions were unavailable for this day."
                )

            days.append(
                ItineraryDayItem(
                    day_number=day_num,
                    date=date_iso,
                    title=day_title,
                    weather_summary=weather_by_date.get(date_iso),
                    accommodation_base=accommodation_name,
                    activities=[item.title for item in day_items],
                    items=day_items,
                    notes=" ".join(day_notes_parts) if day_notes_parts else None,
                )
            )

        if must_visit_places:
            self._inject_must_visit_places(
                days=days,
                must_visit_places=must_visit_places,
                destination_name=destination_name,
                highlights=highlights,
            )

        self._validate_itinerary(days, departure_dt, duration_days, seen_place_ids)

        generation_status = "partial_failure" if provider_errors else "completed"
        notes = [
            "Verified attraction locations come from destination research; unverified stops are clearly labeled as general AI suggestions.",
            "No reservations, ticket prices, or live booking confirmations are implied.",
        ]

        plan_state = ItineraryPlanState(
            generation_status=generation_status,
            destination=destination_name,
            departure_date=departure_dt.isoformat(),
            return_date=return_dt.isoformat(),
            trip_duration_days=duration_days,
            travelers=travelers,
            generated_at=generated_at,
            data_sources=data_sources,
            days=days,
            highlights=highlights,
            notes=notes,
            warnings=warnings,
            provider_errors=provider_errors,
        )
        return {"itinerary_plan": plan_state.model_dump(mode="json")}

    def _inject_must_visit_places(
        self,
        *,
        days: List[ItineraryDayItem],
        must_visit_places: Sequence[str],
        destination_name: str,
        highlights: List[str],
    ) -> None:
        """Guarantee every traveler-requested must-visit place appears in the day-wise schedule."""
        if not days or not must_visit_places:
            return

        candidate_slots = [
            ("14:00", "15:15", 75),
            ("15:30", "16:45", 75),
            ("17:00", "18:15", 75),
            ("11:30", "12:30", 60),
            ("08:00", "09:00", 60),
            ("20:15", "21:15", 60),
        ]

        def _find_free_slot(items: Sequence[ItineraryActivityItem]) -> Tuple[str, str, int]:
            intervals = sorted(
                (_hhmm_to_minutes(it.start_time), _hhmm_to_minutes(it.end_time))
                for it in items
            )
            for s_str, e_str, dur in candidate_slots:
                s_min = _hhmm_to_minutes(s_str)
                e_min = _hhmm_to_minutes(e_str)
                if all(e_min <= i_start or s_min >= i_end for i_start, i_end in intervals):
                    return s_str, e_str, dur
            # Fallback: scan 15-min increments between 07:00 and 22:00 for any 45-min gap
            for start_m in range(7 * 60, 21 * 60 + 16, 15):
                end_m = start_m + 45
                if all(end_m <= i_start or start_m >= i_end for i_start, i_end in intervals):
                    return f"{start_m // 60:02d}:{start_m % 60:02d}", f"{end_m // 60:02d}:{end_m % 60:02d}", 45
            return "20:15", "21:00", 45

        existing_titles = [
            item.title.strip().lower()
            for day in days
            for item in day.items
            if item.title.strip()
        ]

        insert_cursor = 0
        for place in must_visit_places:
            place_lower = place.lower()
            already_covered = any(
                place_lower in title or (len(title) >= 3 and title in place_lower)
                for title in existing_titles
            )
            if already_covered:
                if place not in highlights and len(highlights) < 5:
                    highlights.append(place)
                continue

            # Balance across days: pick the day with fewest attractions, breaking ties round-robin.
            day_indices = list(range(len(days)))
            rotated = day_indices[insert_cursor % len(days) :] + day_indices[: insert_cursor % len(days)]
            target_idx = min(
                rotated,
                key=lambda i: sum(1 for it in days[i].items if it.category == "attraction"),
            )
            insert_cursor += 1
            target_day = days[target_idx]

            slot_start, slot_end, slot_dur = _find_free_slot(target_day.items)

            target_day.items.append(
                ItineraryActivityItem(
                    title=place,
                    category="attraction",
                    description=f"Traveler-requested must-visit stop in {destination_name}: {place}.",
                    start_time=slot_start,
                    end_time=slot_end,
                    duration_minutes=slot_dur,
                    location_name=place,
                    source_provider="user_custom",
                    is_confirmed=False,
                    data_source_note="Traveler-requested must-visit place.",
                )
            )
            target_day.items.sort(key=lambda item: _hhmm_to_minutes(item.start_time))
            target_day.activities = [item.title for item in target_day.items]
            existing_titles.append(place_lower)
            if place not in highlights and len(highlights) < 5:
                highlights.append(place)

    def _build_transport_note(self, state: Mapping[str, Any]) -> Optional[str]:
        parts: List[str] = []
        fr = state.get("flight_research")
        if isinstance(fr, Mapping) and fr.get("offers"):
            parts.append(f"{len(fr['offers'])} flight offer option(s) researched")
        tr = state.get("train_research")
        if isinstance(tr, Mapping) and tr.get("schedules"):
            parts.append(f"{len(tr['schedules'])} train option(s) researched")
        br = state.get("bus_research")
        if isinstance(br, Mapping) and br.get("intercity_trips"):
            parts.append(f"{len(br['intercity_trips'])} bus option(s) researched")
        if not parts:
            return None
        return "Transport context: " + ", ".join(parts) + " (booking not performed)."

    def _validate_itinerary(
        self,
        days: Sequence[ItineraryDayItem],
        departure_dt: date,
        duration_days: int,
        valid_place_ids: set[str],
    ) -> None:
        if len(days) != duration_days:
            raise ValueError("Generated itinerary day count does not match trip_duration_days.")

        seen_scheduled_ids = set()
        for idx, day in enumerate(days):
            expected_date = (departure_dt + timedelta(days=idx)).isoformat()
            if day.date != expected_date:
                raise ValueError(f"Day {day.day_number} date mismatch: expected {expected_date}.")

            prev_end = -1
            for item in day.items:
                start_m = _hhmm_to_minutes(item.start_time)
                end_m = _hhmm_to_minutes(item.end_time)
                if end_m <= start_m or start_m < prev_end:
                    raise ValueError(
                        f"Overlapping or invalid time range on Day {day.day_number}: {item.start_time}-{item.end_time}."
                    )
                prev_end = end_m

                if item.source_place_id:
                    if valid_place_ids and item.source_place_id not in valid_place_ids:
                        raise ValueError(
                            f"Unknown attraction reference '{item.source_place_id}' in itinerary."
                        )
                    if item.source_place_id in seen_scheduled_ids:
                        raise ValueError(
                            f"Duplicate attraction '{item.source_place_id}' scheduled."
                        )
                    seen_scheduled_ids.add(item.source_place_id)

