from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional

from app.agents.base import BaseAgent
from app.agents.bus_research import normalize_city_name
from app.agents.flight_research import resolve_iata_code
from app.agents.itinerary import _hhmm_to_minutes, is_slot_within_opening_hours
from app.agents.train_research import resolve_station_code
from app.agents.utils import normalize_destination_name
from app.graph.state import (
    ConsistencyValidationState,
    ValidationCheckResult,
    ValidationFinding,
    ValidationSeverity,
)


def _parse_iso_datetime(raw: Any) -> Optional[datetime]:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _extract_iso_date(raw: Any) -> Optional[date]:
    if isinstance(raw, date) and not isinstance(raw, datetime):
        return raw
    if not isinstance(raw, str) or len(raw.strip()) < 10:
        return None
    try:
        return date.fromisoformat(raw.strip()[:10])
    except ValueError:
        return None


class ValidationConsistencyAgent(BaseAgent):
    """Operational Validation & Consistency Agent verifying all TripState domains."""

    agent_id = "validation_consistency_agent"
    display_name = "Validation & Consistency Agent"
    description = (
        "Validates cross-domain consistency across trip request, transport, stays, "
        "destinations, itinerary, budget, freshness, and agent execution without altering data."
    )
    implemented = True
    required_state_fields = ("request_id", "departure_date", "return_date", "trip_duration_days")
    output_state_fields = ("validation_report",)
    provider_categories = ()

    def __init__(self, max_data_age_hours: float = 24.0) -> None:
        self._max_data_age_hours = max(0.1, max_data_age_hours)

    async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
        validated_at = datetime.now(timezone.utc)
        max_age_hours = float(state.get("max_data_age_hours") or self._max_data_age_hours)

        findings: List[ValidationFinding] = []
        checks: List[ValidationCheckResult] = []
        checks_passed: List[str] = []

        def add_finding(
            check_id: str,
            domain: str,
            severity: ValidationSeverity,
            message: str,
            affected_agent: Optional[str] = None,
            affected_fields: Optional[List[str]] = None,
        ) -> None:
            findings.append(
                ValidationFinding(
                    check_id=check_id,
                    domain=domain,
                    severity=severity,
                    message=message,
                    affected_agent=affected_agent,
                    affected_fields=affected_fields or [],
                )
            )

        def record_check(
            check_id: str,
            domain: str,
            passed: bool,
            summary: str,
            severity: Optional[ValidationSeverity] = None,
        ) -> None:
            checks.append(
                ValidationCheckResult(
                    check_id=check_id,
                    domain=domain,
                    passed=passed,
                    severity=severity,
                    summary=summary,
                )
            )
            if passed:
                checks_passed.append(check_id)

        # ------------------------------------------------------------------
        # 1. Trip Request Validation
        # ------------------------------------------------------------------
        dep_date = _extract_iso_date(state.get("departure_date"))
        ret_date = _extract_iso_date(state.get("return_date"))
        duration_days = state.get("trip_duration_days")
        travelers = state.get("travelers")
        source_raw = str(state.get("source") or "").strip()
        dest_raw = str(state.get("destination") or "").strip()
        currency = str(state.get("currency") or "").strip().upper()

        req_ok = True
        if not source_raw or not dest_raw:
            req_ok = False
            add_finding(
                "trip_request_locations",
                "trip_request",
                "critical",
                "Source and destination are required.",
                affected_fields=["source", "destination"],
            )
        elif source_raw.lower() == dest_raw.lower():
            req_ok = False
            add_finding(
                "trip_request_locations",
                "trip_request",
                "critical",
                "Source and destination must not be identical.",
                affected_fields=["source", "destination"],
            )

        if dep_date is None or ret_date is None:
            req_ok = False
            add_finding(
                "trip_request_dates",
                "trip_request",
                "critical",
                "Departure and return dates must be valid ISO dates.",
                affected_fields=["departure_date", "return_date"],
            )
        elif ret_date < dep_date:
            req_ok = False
            add_finding(
                "trip_request_dates",
                "trip_request",
                "critical",
                "Return date precedes departure date.",
                affected_fields=["departure_date", "return_date"],
            )
        elif not isinstance(duration_days, int) or duration_days != (ret_date - dep_date).days + 1:
            req_ok = False
            add_finding(
                "trip_request_duration",
                "trip_request",
                "error",
                "trip_duration_days does not match the departure/return date range.",
                affected_fields=["trip_duration_days", "departure_date", "return_date"],
            )

        if not isinstance(travelers, int) or travelers < 1:
            req_ok = False
            add_finding(
                "trip_request_travelers",
                "trip_request",
                "critical",
                "Traveler count must be a positive integer.",
                affected_fields=["travelers"],
            )

        if len(currency) != 3 or not currency.isalpha():
            req_ok = False
            add_finding(
                "trip_request_currency",
                "trip_request",
                "critical",
                f"Invalid currency code '{currency}'.",
                affected_fields=["currency"],
            )

        record_check(
            "trip_request_integrity",
            "trip_request",
            req_ok,
            "Trip request parameters are valid." if req_ok else "Trip request has invalid parameters.",
            severity=None if req_ok else "critical",
        )

        # ------------------------------------------------------------------
        # 2. Transport Consistency (Flights, Trains, Buses)
        # ------------------------------------------------------------------
        transport_ok = True
        flight_raw = state.get("flight_research")
        if isinstance(flight_raw, Mapping):
            try:
                expected_orig_iata = resolve_iata_code(source_raw) if source_raw else None
                expected_dest_iata = resolve_iata_code(dest_raw) if dest_raw else None
            except ValueError:
                expected_orig_iata = expected_dest_iata = None

            fr_orig = flight_raw.get("origin_iata")
            fr_dest = flight_raw.get("destination_iata")
            if expected_orig_iata and fr_orig and fr_orig != expected_orig_iata:
                transport_ok = False
                add_finding(
                    "flight_route_mismatch",
                    "transport",
                    "error",
                    f"Flight origin '{fr_orig}' does not match requested origin '{expected_orig_iata}'.",
                    affected_agent="flight_research_agent",
                    affected_fields=["flight_research.origin_iata"],
                )
            if expected_dest_iata and fr_dest and fr_dest != expected_dest_iata:
                transport_ok = False
                add_finding(
                    "flight_route_mismatch",
                    "transport",
                    "error",
                    f"Flight destination '{fr_dest}' does not match requested destination '{expected_dest_iata}'.",
                    affected_agent="flight_research_agent",
                    affected_fields=["flight_research.destination_iata"],
                )

            if dep_date and ret_date:
                for offer in flight_raw.get("offers") or []:
                    if not isinstance(offer, Mapping):
                        continue
                    for seg in offer.get("segments") or []:
                        if not isinstance(seg, Mapping):
                            continue
                        seg_dt = _extract_iso_date(seg.get("departure_time"))
                        if seg_dt and (seg_dt < dep_date or seg_dt > ret_date):
                            transport_ok = False
                            add_finding(
                                "flight_date_mismatch",
                                "transport",
                                "error",
                                f"Flight segment date {seg_dt.isoformat()} falls outside requested trip dates {dep_date.isoformat()}..{ret_date.isoformat()}.",
                                affected_agent="flight_research_agent",
                                affected_fields=["flight_research.offers"],
                            )
                            break

        train_raw = state.get("train_research")
        if isinstance(train_raw, Mapping):
            try:
                expected_orig_st = resolve_station_code(source_raw) if source_raw else None
                expected_dest_st = resolve_station_code(dest_raw) if dest_raw else None
            except ValueError:
                expected_orig_st = expected_dest_st = None

            tr_orig = train_raw.get("origin_station")
            tr_dest = train_raw.get("destination_station")
            if expected_orig_st and tr_orig and tr_orig != expected_orig_st:
                transport_ok = False
                add_finding(
                    "train_route_mismatch",
                    "transport",
                    "error",
                    f"Train origin station '{tr_orig}' does not match '{expected_orig_st}'.",
                    affected_agent="train_research_agent",
                    affected_fields=["train_research.origin_station"],
                )
            if expected_dest_st and tr_dest and tr_dest != expected_dest_st:
                transport_ok = False
                add_finding(
                    "train_route_mismatch",
                    "transport",
                    "error",
                    f"Train destination station '{tr_dest}' does not match '{expected_dest_st}'.",
                    affected_agent="train_research_agent",
                    affected_fields=["train_research.destination_station"],
                )
            tr_date = _extract_iso_date(train_raw.get("journey_date"))
            if tr_date and dep_date and ret_date and (tr_date < dep_date or tr_date > ret_date):
                transport_ok = False
                add_finding(
                    "train_date_mismatch",
                    "transport",
                    "error",
                    f"Train journey date {tr_date.isoformat()} falls outside trip period.",
                    affected_agent="train_research_agent",
                    affected_fields=["train_research.journey_date"],
                )

        bus_raw = state.get("bus_research")
        if isinstance(bus_raw, Mapping):
            try:
                expected_orig_city = normalize_city_name(source_raw).lower() if source_raw else None
                expected_dest_city = normalize_city_name(dest_raw).lower() if dest_raw else None
            except ValueError:
                expected_orig_city = expected_dest_city = None

            br_orig = str(bus_raw.get("origin") or "").strip().lower()
            br_dest = str(bus_raw.get("destination") or "").strip().lower()
            if expected_orig_city and br_orig and br_orig != expected_orig_city:
                transport_ok = False
                add_finding(
                    "bus_route_mismatch",
                    "transport",
                    "error",
                    f"Bus origin '{bus_raw.get('origin')}' does not match '{source_raw}'.",
                    affected_agent="bus_research_agent",
                    affected_fields=["bus_research.origin"],
                )
            if expected_dest_city and br_dest and br_dest != expected_dest_city:
                transport_ok = False
                add_finding(
                    "bus_route_mismatch",
                    "transport",
                    "error",
                    f"Bus destination '{bus_raw.get('destination')}' does not match '{dest_raw}'.",
                    affected_agent="bus_research_agent",
                    affected_fields=["bus_research.destination"],
                )
            br_date = _extract_iso_date(bus_raw.get("travel_date"))
            if br_date and dep_date and ret_date and (br_date < dep_date or br_date > ret_date):
                transport_ok = False
                add_finding(
                    "bus_date_mismatch",
                    "transport",
                    "error",
                    f"Bus travel date {br_date.isoformat()} falls outside trip period.",
                    affected_agent="bus_research_agent",
                    affected_fields=["bus_research.travel_date"],
                )
            for trip in bus_raw.get("intercity_trips") or []:
                if isinstance(trip, Mapping) and trip.get("provider_id") == "transitland":
                    transport_ok = False
                    add_finding(
                        "bus_capability_violation",
                        "transport",
                        "error",
                        "Transitland GTFS data was misclassified as commercial intercity bus inventory.",
                        affected_agent="bus_research_agent",
                        affected_fields=["bus_research.intercity_trips"],
                    )

        record_check(
            "transport_consistency",
            "transport",
            transport_ok,
            "Transport results match requested route and dates."
            if transport_ok
            else "Transport route or date inconsistencies detected.",
            severity=None if transport_ok else "error",
        )

        # ------------------------------------------------------------------
        # 3. Accommodation Check & Truthful Booking/Pricing Representation
        # ------------------------------------------------------------------
        accom_ok = True
        hotel_raw = state.get("hotel_research")
        if isinstance(hotel_raw, Mapping):
            try:
                expected_dest_name = normalize_destination_name(dest_raw).lower() if dest_raw else None
            except ValueError:
                expected_dest_name = None

            hr_dest = str(hotel_raw.get("destination") or "").strip().lower()
            if expected_dest_name and hr_dest and hr_dest != expected_dest_name:
                accom_ok = False
                add_finding(
                    "accommodation_destination_mismatch",
                    "accommodation",
                    "error",
                    f"Hotel search destination '{hotel_raw.get('destination')}' does not match '{dest_raw}'.",
                    affected_agent="hotel_research_agent",
                    affected_fields=["hotel_research.destination"],
                )

            if hotel_raw.get("primary_provider") == "geoapify" and (
                hotel_raw.get("supports_live_pricing") is True
                or hotel_raw.get("supports_live_availability") is True
            ):
                accom_ok = False
                add_finding(
                    "unsupported_hotel_booking_claim",
                    "accommodation",
                    "critical",
                    "Geoapify hotel discovery incorrectly claims live pricing or live room availability.",
                    affected_agent="hotel_research_agent",
                    affected_fields=[
                        "hotel_research.supports_live_pricing",
                        "hotel_research.supports_live_availability",
                    ],
                )

            for accom in hotel_raw.get("accommodations") or []:
                if not isinstance(accom, Mapping):
                    continue
                if accom.get("provider_id") == "geoapify" and (
                    accom.get("supports_live_pricing") is True
                    or accom.get("supports_live_availability") is True
                    or accom.get("is_bookable") is True
                ):
                    accom_ok = False
                    add_finding(
                        "unsupported_property_booking_claim",
                        "accommodation",
                        "critical",
                        f"Geoapify property '{accom.get('name') or accom.get('place_id')}' incorrectly claims bookable inventory or live pricing.",
                        affected_agent="hotel_research_agent",
                        affected_fields=["hotel_research.accommodations"],
                    )
                    break

            if (hotel_raw.get("accommodations") or []) and not hotel_raw.get("attribution"):
                add_finding(
                    "accommodation_missing_attribution",
                    "accommodation",
                    "warning",
                    "Accommodation results are missing data-source attribution.",
                    affected_agent="hotel_research_agent",
                    affected_fields=["hotel_research.attribution"],
                )

        record_check(
            "accommodation_integrity",
            "accommodation",
            accom_ok,
            "Accommodation data is consistent and avoids unsupported booking claims."
            if accom_ok
            else "Accommodation consistency or booking-claim violation found.",
            severity=None if accom_ok else "critical",
        )

        # ------------------------------------------------------------------
        # 4. Destination Research Validation
        # ------------------------------------------------------------------
        dest_ok = True
        valid_place_ids: set[str] = set()
        dest_research_raw = state.get("destination_research")
        if isinstance(dest_research_raw, Mapping):
            try:
                expected_dest_name = normalize_destination_name(dest_raw).lower() if dest_raw else None
            except ValueError:
                expected_dest_name = None
            dr_dest = str(dest_research_raw.get("destination") or "").strip().lower()
            if expected_dest_name and dr_dest and dr_dest != expected_dest_name:
                dest_ok = False
                add_finding(
                    "destination_mismatch",
                    "destination",
                    "error",
                    f"Destination research target '{dest_research_raw.get('destination')}' does not match '{dest_raw}'.",
                    affected_agent="destination_activities_agent",
                    affected_fields=["destination_research.destination"],
                )

            for attr in dest_research_raw.get("attractions") or []:
                if not isinstance(attr, Mapping):
                    continue
                pid = attr.get("place_id")
                if pid:
                    valid_place_ids.add(str(pid))
                if not pid and not attr.get("name"):
                    dest_ok = False
                    add_finding(
                        "destination_invalid_place",
                        "destination",
                        "error",
                        "Attraction record is missing both place_id and name.",
                        affected_agent="destination_activities_agent",
                        affected_fields=["destination_research.attractions"],
                    )
                coords = attr.get("coordinates")
                if isinstance(coords, Mapping):
                    lat = coords.get("latitude")
                    lon = coords.get("longitude")
                    if (
                        isinstance(lat, (int, float))
                        and isinstance(lon, (int, float))
                        and not (-90 <= lat <= 90 and -180 <= lon <= 180)
                    ):
                        dest_ok = False
                        add_finding(
                            "destination_invalid_coordinates",
                            "destination",
                            "error",
                            f"Invalid coordinates ({lat}, {lon}) on attraction '{attr.get('name')}'.",
                            affected_agent="destination_activities_agent",
                            affected_fields=["destination_research.attractions"],
                        )

            if (dest_research_raw.get("attractions") or []) and not dest_research_raw.get("attribution"):
                add_finding(
                    "destination_missing_attribution",
                    "destination",
                    "warning",
                    "Destination attractions are missing source attribution.",
                    affected_agent="destination_activities_agent",
                    affected_fields=["destination_research.attribution"],
                )

        record_check(
            "destination_research_integrity",
            "destination",
            dest_ok,
            "Destination places and coordinates are valid."
            if dest_ok
            else "Destination research contains invalid place references or coordinates.",
            severity=None if dest_ok else "error",
        )

        # ------------------------------------------------------------------
        # 5. Itinerary Validation
        # ------------------------------------------------------------------
        itinerary_ok = True
        itinerary_raw = state.get("itinerary_plan")
        if isinstance(itinerary_raw, Mapping) and (itinerary_raw.get("days") or []):
            days = itinerary_raw["days"]
            if isinstance(duration_days, int) and len(days) > duration_days:
                itinerary_ok = False
                add_finding(
                    "itinerary_duration_exceeded",
                    "itinerary",
                    "error",
                    f"Itinerary contains {len(days)} days, exceeding trip duration of {duration_days} day(s).",
                    affected_agent="itinerary_agent",
                    affected_fields=["itinerary_plan.days"],
                )

            seen_itinerary_places: set[str] = set()
            place_hours_map: Dict[str, Optional[str]] = {}
            if isinstance(dest_research_raw, Mapping):
                for attr in dest_research_raw.get("attractions") or []:
                    if isinstance(attr, Mapping) and attr.get("place_id"):
                        place_hours_map[str(attr["place_id"])] = attr.get("opening_hours")

            prev_day_num = 0
            prev_day_date: Optional[date] = None
            for day in days:
                if not isinstance(day, Mapping):
                    continue
                d_num = day.get("day_number")
                if isinstance(d_num, int):
                    if d_num <= prev_day_num:
                        itinerary_ok = False
                        add_finding(
                            "itinerary_day_order_invalid",
                            "itinerary",
                            "error",
                            f"Itinerary day_number {d_num} is out of sequence after day {prev_day_num}.",
                            affected_agent="itinerary_agent",
                            affected_fields=["itinerary_plan.days"],
                        )
                    prev_day_num = d_num

                d_date = _extract_iso_date(day.get("date"))
                if d_date:
                    if prev_day_date is not None and d_date <= prev_day_date:
                        itinerary_ok = False
                        add_finding(
                            "itinerary_day_order_invalid",
                            "itinerary",
                            "error",
                            f"Itinerary day {d_num} date {d_date.isoformat()} is not strictly increasing.",
                            affected_agent="itinerary_agent",
                            affected_fields=["itinerary_plan.days"],
                        )
                    prev_day_date = d_date
                if d_date and dep_date and ret_date and (d_date < dep_date or d_date > ret_date):
                    itinerary_ok = False
                    add_finding(
                        "itinerary_date_out_of_range",
                        "itinerary",
                        "error",
                        f"Itinerary day {day.get('day_number')} date {d_date.isoformat()} is outside trip dates.",
                        affected_agent="itinerary_agent",
                        affected_fields=["itinerary_plan.days"],
                    )

                prev_end = -1
                for item in day.get("items") or []:
                    if not isinstance(item, Mapping):
                        continue
                    st = item.get("start_time")
                    et = item.get("end_time")
                    if isinstance(st, str) and isinstance(et, str):
                        try:
                            sm = _hhmm_to_minutes(st)
                            em = _hhmm_to_minutes(et)
                        except ValueError:
                            sm, em = 0, -1
                        if em <= sm or sm < prev_end:
                            itinerary_ok = False
                            add_finding(
                                "itinerary_time_overlap",
                                "itinerary",
                                "error",
                                f"Overlapping or invalid time range {st}-{et} on Day {day.get('day_number')}.",
                                affected_agent="itinerary_agent",
                                affected_fields=["itinerary_plan.days"],
                            )
                        prev_end = max(prev_end, em)

                    spid = item.get("source_place_id")
                    if spid:
                        spid_s = str(spid)
                        if spid_s in seen_itinerary_places:
                            itinerary_ok = False
                            add_finding(
                                "itinerary_duplicate_activity",
                                "itinerary",
                                "error",
                                f"Duplicate attraction '{spid_s}' scheduled in itinerary.",
                                affected_agent="itinerary_agent",
                                affected_fields=["itinerary_plan.days"],
                            )
                        seen_itinerary_places.add(spid_s)

                        if isinstance(dest_research_raw, Mapping) and spid_s not in valid_place_ids:
                            itinerary_ok = False
                            add_finding(
                                "itinerary_invalid_reference",
                                "itinerary",
                                "error",
                                f"Itinerary references unknown attraction '{spid_s}' not present in destination_research.",
                                affected_agent="itinerary_agent",
                                affected_fields=["itinerary_plan.days"],
                            )

                        if d_date and spid_s in place_hours_map and isinstance(st, str) and isinstance(et, str):
                            oh_ok = is_slot_within_opening_hours(place_hours_map[spid_s], d_date, st, et)
                            if oh_ok is False:
                                itinerary_ok = False
                                add_finding(
                                    "itinerary_outside_opening_hours",
                                    "itinerary",
                                    "error",
                                    f"Activity '{item.get('title')}' scheduled ({st}-{et}) outside verified opening hours ({place_hours_map[spid_s]}).",
                                    affected_agent="itinerary_agent",
                                    affected_fields=["itinerary_plan.days"],
                                )

        record_check(
            "itinerary_consistency",
            "itinerary",
            itinerary_ok,
            "Itinerary dates, references, time slots, and opening hours are consistent."
            if itinerary_ok
            else "Itinerary validation errors detected.",
            severity=None if itinerary_ok else "error",
        )

        # ------------------------------------------------------------------
        # 6. Budget Validation
        # ------------------------------------------------------------------
        budget_ok = True
        budget_raw = state.get("budget_estimate")
        if isinstance(budget_raw, Mapping):
            b_curr = str(budget_raw.get("currency") or "").strip().upper()
            if b_curr != currency:
                budget_ok = False
                add_finding(
                    "budget_currency_mismatch",
                    "budget",
                    "error",
                    f"Budget currency '{b_curr}' does not match requested trip currency '{currency}'.",
                    affected_agent="budget_optimization_agent",
                    affected_fields=["budget_estimate.currency"],
                )

            raw_total_est = budget_raw.get("total_estimated")
            cats = budget_raw.get("categories") or []
            cat_sum = round(
                sum(float(c.get("estimated_amount", 0.0)) for c in cats if isinstance(c, Mapping)),
                2,
            )
            if isinstance(raw_total_est, (int, float)):
                total_est: Optional[float] = float(raw_total_est)
                if cats and abs(cat_sum - total_est) > 0.05:
                    budget_ok = False
                    add_finding(
                        "budget_arithmetic_mismatch",
                        "budget",
                        "error",
                        f"Budget total_estimated ({total_est}) does not equal sum of category amounts ({cat_sum}).",
                        affected_agent="budget_optimization_agent",
                        affected_fields=["budget_estimate.total_estimated", "budget_estimate.categories"],
                    )
            else:
                total_est = None

            if cats:
                for c in cats:
                    if isinstance(c, Mapping) and c.get("currency") and str(c["currency"]).upper() != b_curr:
                        budget_ok = False
                        add_finding(
                            "budget_category_currency_mismatch",
                            "budget",
                            "error",
                            f"Category '{c.get('category')}' uses currency '{c.get('currency')}' instead of '{b_curr}'.",
                            affected_agent="budget_optimization_agent",
                            affected_fields=["budget_estimate.categories"],
                        )

            req_budget = state.get("total_budget")
            if isinstance(req_budget, (int, float)) and total_est is not None:
                expected_delta = round(float(req_budget) - total_est, 2)
                actual_delta = budget_raw.get("budget_delta")
                if isinstance(actual_delta, (int, float)) and abs(float(actual_delta) - expected_delta) > 0.05:
                    budget_ok = False
                    add_finding(
                        "budget_delta_mismatch",
                        "budget",
                        "error",
                        f"budget_delta ({actual_delta}) does not match total_budget - total_estimated ({expected_delta}).",
                        affected_agent="budget_optimization_agent",
                        affected_fields=["budget_estimate.budget_delta"],
                    )

            if isinstance(travelers, int) and travelers >= 1 and total_est is not None:
                per_pax = budget_raw.get("per_person_estimated")
                expected_per_pax = round(total_est / travelers, 2)
                if isinstance(per_pax, (int, float)) and abs(float(per_pax) - expected_per_pax) > 0.05:
                    budget_ok = False
                    add_finding(
                        "budget_per_person_mismatch",
                        "budget",
                        "error",
                        f"per_person_estimated ({per_pax}) does not match total_estimated / travelers ({expected_per_pax}).",
                        affected_agent="budget_optimization_agent",
                        affected_fields=["budget_estimate.per_person_estimated"],
                    )

            if (
                budget_raw.get("within_budget") is True
                and (budget_raw.get("missing_cost_categories") or budget_raw.get("unconverted_totals"))
            ):
                budget_ok = False
                add_finding(
                    "budget_unverified_within_budget_claim",
                    "budget",
                    "error",
                    "within_budget cannot be True when pricing categories or conversions are missing.",
                    affected_agent="budget_optimization_agent",
                    affected_fields=["budget_estimate.within_budget"],
                )

            if budget_raw.get("missing_cost_categories"):
                add_finding(
                    "budget_incomplete_categories",
                    "budget",
                    "warning",
                    f"Missing price data for categories: {', '.join(budget_raw['missing_cost_categories'])}.",
                    affected_agent="budget_optimization_agent",
                    affected_fields=["budget_estimate.missing_cost_categories"],
                )
            if budget_raw.get("unconverted_totals"):
                add_finding(
                    "budget_unconverted_currencies",
                    "budget",
                    "warning",
                    f"Unconverted foreign currency amounts remain: {list(budget_raw['unconverted_totals'].keys())}.",
                    affected_agent="budget_optimization_agent",
                    affected_fields=["budget_estimate.unconverted_totals"],
                )

        record_check(
            "budget_consistency",
            "budget",
            budget_ok,
            "Budget arithmetic and currency rules are consistent."
            if budget_ok
            else "Budget arithmetic or currency errors detected.",
            severity=None if budget_ok else "error",
        )

        # ------------------------------------------------------------------
        # 7. Data Freshness & Source Timestamps
        # ------------------------------------------------------------------
        freshness_ok = True
        timestamp_fields = (
            ("flight_research", "searched_at", "flight_research_agent"),
            ("train_research", "searched_at", "train_research_agent"),
            ("bus_research", "searched_at", "bus_research_agent"),
            ("hotel_research", "searched_at", "hotel_research_agent"),
            ("destination_research", "searched_at", "destination_activities_agent"),
            ("itinerary_plan", "generated_at", "itinerary_agent"),
            ("budget_estimate", "calculated_at", "budget_optimization_agent"),
        )
        for state_key, ts_field, agent_name in timestamp_fields:
            section = state.get(state_key)
            if not isinstance(section, Mapping):
                continue
            ts = _parse_iso_datetime(section.get(ts_field))
            if ts is None:
                freshness_ok = False
                add_finding(
                    f"missing_timestamp_{state_key}",
                    "freshness",
                    "warning",
                    f"Section '{state_key}' is missing retrieval/generation timestamp '{ts_field}'.",
                    affected_agent=agent_name,
                    affected_fields=[f"{state_key}.{ts_field}"],
                )
            elif validated_at - ts > timedelta(hours=max_age_hours):
                freshness_ok = False
                add_finding(
                    f"stale_data_{state_key}",
                    "freshness",
                    "warning",
                    f"Data in '{state_key}' is older than {max_age_hours} hours and may be stale.",
                    affected_agent=agent_name,
                    affected_fields=[f"{state_key}.{ts_field}"],
                )

        record_check(
            "data_freshness",
            "freshness",
            freshness_ok,
            "All populated research and synthesis timestamps are fresh."
            if freshness_ok
            else "Missing or stale timestamps found in populated state sections.",
            severity=None if freshness_ok else "warning",
        )

        # ------------------------------------------------------------------
        # 8. Agent Execution Status Audit
        # ------------------------------------------------------------------
        exec_ok = True
        agent_statuses = state.get("agent_statuses") or {}
        if isinstance(agent_statuses, Mapping):
            transport_modes_succeeded = any(
                isinstance(state.get(k), Mapping)
                and state[k].get("search_status") in ("completed", "partial_failure")
                for k in ("flight_research", "train_research", "bus_research")
            )
            for aid, rec in agent_statuses.items():
                if not isinstance(rec, Mapping):
                    continue
                status_val = rec.get("status")
                if status_val == "skipped":
                    # Optional/preference-based skip never invalidates the trip
                    add_finding(
                        f"agent_skipped_{aid}",
                        "agent_execution",
                        "info",
                        f"Agent '{aid}' was skipped ({rec.get('message') or 'by user preference'}).",
                        affected_agent=aid,
                    )
                elif status_val == "failed":
                    is_transport = aid in (
                        "flight_research_agent",
                        "train_research_agent",
                        "bus_research_agent",
                    )
                    if is_transport and transport_modes_succeeded:
                        add_finding(
                            f"agent_partial_failure_{aid}",
                            "agent_execution",
                            "warning",
                            f"Transport agent '{aid}' failed, but alternative transport research succeeded.",
                            affected_agent=aid,
                        )
                    elif aid in ("itinerary_agent", "budget_optimization_agent"):
                        exec_ok = False
                        add_finding(
                            f"agent_failed_{aid}",
                            "agent_execution",
                            "critical",
                            f"Core synthesis agent '{aid}' failed: {rec.get('error') or 'unknown error'}.",
                            affected_agent=aid,
                        )
                    else:
                        exec_ok = False
                        add_finding(
                            f"agent_failed_{aid}",
                            "agent_execution",
                            "error",
                            f"Research agent '{aid}' failed: {rec.get('error') or 'unknown error'}.",
                            affected_agent=aid,
                        )
                elif status_val == "pending" and aid not in (
                    "validation_consistency_agent",
                    "final_response_agent",
                ):
                    add_finding(
                        f"agent_pending_{aid}",
                        "agent_execution",
                        "warning",
                        f"Agent '{aid}' has not completed execution yet.",
                        affected_agent=aid,
                    )

        record_check(
            "agent_execution_health",
            "agent_execution",
            exec_ok,
            "No blocking agent failures detected."
            if exec_ok
            else "One or more required agents failed execution.",
            severity=None if exec_ok else "error",
        )

        # ------------------------------------------------------------------
        # Final Classification
        # ------------------------------------------------------------------
        error_findings = [f for f in findings if f.severity in ("critical", "error")]
        warning_findings = [f for f in findings if f.severity == "warning"]
        info_findings = [f for f in findings if f.severity == "info"]

        is_consistent = len(error_findings) == 0
        has_minimum_trip_substance = any(
            isinstance(state.get(k), Mapping)
            for k in (
                "itinerary_plan",
                "destination_research",
                "flight_research",
                "train_research",
                "bus_research",
            )
        )
        ready_for_final_response = is_consistent and has_minimum_trip_substance

        if not is_consistent:
            overall_status = "invalid"
        elif warning_findings:
            overall_status = "valid_with_warnings"
        else:
            overall_status = "valid"

        affected_agents: List[str] = []
        for f in findings:
            if f.affected_agent and f.affected_agent not in affected_agents:
                affected_agents.append(f.affected_agent)

        validation_state = ConsistencyValidationState(
            overall_status=overall_status,
            is_consistent=is_consistent,
            ready_for_final_response=ready_for_final_response,
            validated_at=validated_at,
            checks_passed=checks_passed,
            issues=[f.message for f in error_findings],
            checks=checks,
            findings=findings,
            errors=error_findings,
            warnings=warning_findings,
            info=info_findings,
            affected_agents=affected_agents,
        )
        return {"validation_report": validation_state.model_dump(mode="json")}

