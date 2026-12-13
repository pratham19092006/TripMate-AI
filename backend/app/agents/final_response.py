import re
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from app.agents.base import AgentExecutionError, BaseAgent
from app.agents.utils import sanitize_secret_message
from app.services.flights.models import resolve_airport_timezone
from app.services.guardrails import (
    guard_final_trip_response,
    sanitize_untrusted_text,
    validate_safe_external_url,
)
from app.services.transport_ranking import transport_option_rank_key
from app.graph.state import (
    AccommodationOptionSummary,
    ActivityOptionSummary,
    BudgetCategoryItem,
    BudgetSectionSummary,
    DestinationActivitiesSummary,
    ExternalLinkRecord,
    FinalTripResponse,
    HotelSectionSummary,
    ItineraryDayItem,
    ItinerarySectionSummary,
    OptimizationRecommendation,
    ProviderSourceMeta,
    TransportOptionSummary,
    TransportSectionSummary,
    TripOverviewSummary,
    UnavailableSectionInfo,
)

_EXTRA_SECRET_RE = re.compile(
    r"(client_secret|secret|password|auth_token|api_token|Bearer\s+)([^\s&\"',;]+)",
    re.IGNORECASE,
)


def _clean_text(value: Optional[str]) -> str:
    if value is None:
        return ""
    cleaned = sanitize_secret_message(str(value))
    return _EXTRA_SECRET_RE.sub(r"\1[REDACTED]", cleaned)


def _as_dict(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


_HEX_PLACE_ID_RE = re.compile(r"^[0-9a-f]{20,}$", re.IGNORECASE)
_NOISE_PLACE_TAGS = {"natural", "building", "commercial", "catering", "accommodation"}


def _clean_place_category(raw_cat: Any) -> Optional[str]:
    if not raw_cat:
        return None
    tok = str(raw_cat).strip()
    low = tok.lower()
    if not low or low in _NOISE_PLACE_TAGS:
        return None
    mapping = {
        "accommodation.hotel": "Hotel",
        "accommodation.resort": "Resort",
        "accommodation.guest_house": "Guest House",
        "accommodation.hostel": "Hostel",
        "accommodation.apartment": "Apartment",
        "tourism.attraction": "Attraction",
        "tourism.sights": "Landmark",
        "entertainment.museum": "Museum",
        "leisure.park": "Park",
        "leisure.park.nature_reserve": "Nature Reserve",
    }
    if low in mapping:
        return mapping[low]
    if "." in low:
        leaf = low.split(".")[-1].replace("_", " ").strip()
        if not leaf or leaf in _NOISE_PLACE_TAGS:
            return None
        return leaf.title()
    return tok


def _extract_address(raw_addr: Any) -> Optional[str]:
    if isinstance(raw_addr, str) and raw_addr.strip():
        return raw_addr.strip()
    if isinstance(raw_addr, Mapping):
        for key in ("formatted", "street", "city"):
            val = raw_addr.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return None


def _parse_dt(raw: Any) -> Optional[datetime]:
    if isinstance(raw, datetime):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            return datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def _resolve_workflow_status(
    state: Mapping[str, Any],
    validation_raw: Mapping[str, Any],
) -> str:
    raw_status = str(state.get("status") or "").strip().lower()
    if raw_status in ("completed", "completed_with_warnings", "failed"):
        return raw_status

    statuses = _as_dict(state.get("agent_statuses"))
    errors = state.get("errors") or []
    for err in errors:
        if isinstance(err, Mapping) and err.get("is_critical") is True:
            return "failed"
    for crit_id in ("itinerary_agent", "budget_optimization_agent", "validation_consistency_agent"):
        if _as_dict(statuses.get(crit_id)).get("status") == "failed":
            return "failed"

    any_failed = any(_as_dict(rec).get("status") == "failed" for rec in statuses.values())
    val_overall = validation_raw.get("overall_status")
    if any_failed or errors or (state.get("warnings") or []) or val_overall in (
        "valid_with_warnings",
        "invalid",
    ):
        return "completed_with_warnings"
    if raw_status == "initialized" and not statuses:
        return "initialized"
    return "completed"


_INTERNAL_AGENT_PREFIX_RE = re.compile(r"^(?:\[[a-z0-9_:-]+\]\s*)+", re.IGNORECASE)
_INTERNAL_WARNING_RE = re.compile(
    r"(?:"
    r"Direct redBus SeatSeller integration is disabled"
    r"|Apify token is configured, but no verified bus scraper actor_id"
    r"|Destination coordinates not yet populated"
    r"|(?:Train|Bus/transit|Flight offer|Schedule|Accommodation) provider '[^']+' failed"
    r"|\((?:upstream_unavailable|invalid_response|authentication|rate_limit|timeout)\)"
    r"|Geoapify POI data"
    r"|Missing price data for categories:"
    r"|Skipped '[^']+' on \d{4}-\d{2}-\d{2} due to opening hours"
    r")",
    re.IGNORECASE,
)


def _add_unique(target: List[str], items: Iterable[str]) -> None:
    seen = set(target)
    for item in items:
        cleaned = _clean_text(item).strip()
        cleaned = _INTERNAL_AGENT_PREFIX_RE.sub("", cleaned).strip()
        if not cleaned or _INTERNAL_WARNING_RE.search(cleaned):
            continue
        if cleaned not in seen:
            seen.add(cleaned)
            target.append(cleaned)


class FinalResponseAgent(BaseAgent):
    """Deterministic Final Response Agent assembling FinalTripResponse from TripState."""

    agent_id = "final_response_agent"
    display_name = "Final Response Agent"
    description = (
        "Assembles a truthful, structured trip plan response from accumulated, "
        "validated TripState without fabricating availability, schedules, or bookings."
    )
    implemented = True
    required_state_fields = (
        "request_id",
        "source",
        "destination",
        "departure_date",
        "return_date",
        "trip_duration_days",
        "travelers",
        "currency",
    )
    output_state_fields = ("final_response",)
    provider_categories = ()

    async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
        generated_at = datetime.now(timezone.utc)
        agent_statuses = _as_dict(state.get("agent_statuses"))
        validation_raw = _as_dict(state.get("validation_report"))
        workflow_status = _resolve_workflow_status(state, validation_raw)

        external_links: List[ExternalLinkRecord] = []
        provider_sources: List[ProviderSourceMeta] = []
        unavailable_sections: List[UnavailableSectionInfo] = []
        warnings: List[str] = []

        _add_unique(warnings, state.get("warnings") or [])
        for err in state.get("errors") or []:
            if isinstance(err, Mapping) and err.get("message"):
                agent_label = str(err.get("agent_id") or "workflow")
                _add_unique(warnings, [f"[{agent_label}] {err['message']}"])

        transport = self._build_transport_section(
            state, agent_statuses, provider_sources, external_links, unavailable_sections
        )
        hotels = self._build_hotel_section(
            state, agent_statuses, provider_sources, external_links, unavailable_sections
        )
        destination = self._build_destination_section(
            state, agent_statuses, provider_sources, external_links, unavailable_sections
        )
        itinerary = self._build_itinerary_section(
            state, agent_statuses, provider_sources, unavailable_sections, warnings
        )
        budget = self._build_budget_section(
            state, agent_statuses, provider_sources, unavailable_sections, warnings
        )

        if validation_raw:
            for item in validation_raw.get("errors") or []:
                if isinstance(item, Mapping) and item.get("message"):
                    _add_unique(warnings, [f"[validation] {item['message']}"])
            for item in validation_raw.get("warnings") or []:
                if isinstance(item, Mapping) and item.get("message"):
                    _add_unique(warnings, [f"[validation] {item['message']}"])

        itinerary_raw = _as_dict(state.get("itinerary_plan"))
        highlights = [
            str(h)
            for h in (itinerary_raw.get("highlights") or [])
            if isinstance(h, str) and h.strip()
        ]
        trip_summary = TripOverviewSummary(
            request_id=str(state["request_id"]),
            source=str(state["source"]),
            destination=str(state["destination"]),
            departure_date=str(state["departure_date"]),
            return_date=str(state["return_date"]),
            trip_duration_days=int(state["trip_duration_days"]),
            travelers=int(state["travelers"]),
            total_budget=float(state["total_budget"])
            if state.get("total_budget") is not None
            else None,
            currency=str(state["currency"]),
            travel_preferences=[str(p) for p in (state.get("travel_preferences") or [])],
            transport_preference=str(state.get("transport_preference") or "any"),
            include_hotel_recommendations=bool(state.get("include_hotel_recommendations", True)),
            must_visit_places=[str(p) for p in (state.get("must_visit_places") or [])],
            highlights=highlights,
        )

        val_overall = validation_raw.get("overall_status")
        if val_overall not in ("valid", "valid_with_warnings", "invalid"):
            val_overall = None

        summary_text = self._compose_summary_text(
            trip_summary=trip_summary,
            workflow_status=workflow_status,
            transport=transport,
            hotels=hotels,
            itinerary=itinerary,
            budget=budget,
            unavailable_sections=unavailable_sections,
        )

        response = FinalTripResponse(
            request_id=trip_summary.request_id,
            generated_at=generated_at,
            workflow_status=workflow_status,  # type: ignore[arg-type]
            validation_status=val_overall,  # type: ignore[arg-type]
            is_consistent=validation_raw.get("is_consistent")
            if isinstance(validation_raw.get("is_consistent"), bool)
            else None,
            booking_completed=False,
            summary_text=summary_text,
            trip_summary=trip_summary,
            transport=transport,
            hotels=hotels,
            destination_activities=destination,
            itinerary=itinerary,
            budget=budget,
            warnings=warnings,
            unavailable_sections=unavailable_sections,
            provider_sources=provider_sources,
            external_links=external_links,
        )
        try:
            guarded_resp, _g_warnings, g_errors = guard_final_trip_response(
                response.model_dump(mode="json"),
                state,
            )
        except Exception as exc:
            safe_msg = sanitize_untrusted_text(str(exc)) or "Final response validation error."
            fallback = response.model_copy(
                update={
                    "workflow_status": "failed",
                    "summary_text": (
                        f"Trip plan for {trip_summary.source} to {trip_summary.destination} "
                        "failed final output guardrail validation."
                    ),
                    "warnings": [*warnings, f"[guardrail] {safe_msg}"],
                }
            )
            raise AgentExecutionError(
                f"Final response failed schema/guardrail validation: {safe_msg}",
                state_updates={"final_response": fallback.model_dump(mode="json")},
            ) from exc

        if g_errors:
            merged_warnings = list(guarded_resp.warnings)
            for gerr in g_errors:
                cleaned = sanitize_untrusted_text(f"[guardrail] {gerr}")
                if cleaned and cleaned not in merged_warnings:
                    merged_warnings.append(cleaned)
            guarded_resp = guarded_resp.model_copy(update={"warnings": merged_warnings})

        return {"final_response": guarded_resp.model_dump(mode="json")}

    def _mode_status(
        self,
        agent_id: str,
        domain_state: Mapping[str, Any],
        agent_statuses: Mapping[str, Any],
        has_items: bool,
    ) -> str:
        rec_status = str(_as_dict(agent_statuses.get(agent_id)).get("status") or "")
        if rec_status == "skipped":
            return "skipped"
        if rec_status == "failed":
            return "failed"
        if not domain_state:
            return "unavailable"
        if has_items:
            return "available"
        search_status = str(domain_state.get("search_status") or "")
        return "no_results" if search_status == "no_results" else "unavailable"

    def _build_transport_section(
        self,
        state: Mapping[str, Any],
        agent_statuses: Mapping[str, Any],
        provider_sources: List[ProviderSourceMeta],
        external_links: List[ExternalLinkRecord],
        unavailable_sections: List[UnavailableSectionInfo],
    ) -> TransportSectionSummary:
        options: List[TransportOptionSummary] = []
        notes: List[str] = []

        # Flights (outbound + return)
        fr = _as_dict(state.get("flight_research"))
        flight_offers = [o for o in (fr.get("offers") or []) if isinstance(o, Mapping)]
        return_flight_offers = [o for o in (fr.get("return_offers") or []) if isinstance(o, Mapping)]
        flight_schedules = [s for s in (fr.get("schedules") or []) if isinstance(s, Mapping)]
        return_flight_schedules = [s for s in (fr.get("return_schedules") or []) if isinstance(s, Mapping)]
        flights_status = self._mode_status(
            "flight_research_agent",
            fr,
            agent_statuses,
            bool(flight_offers or return_flight_offers or flight_schedules or return_flight_schedules),
        )
        tagged_offers: List[Tuple[str, Optional[str], Optional[str], Optional[str], Mapping[str, Any]]] = [
            *(
                ("outbound", state.get("departure_date"), fr.get("origin_iata"), fr.get("destination_iata"), o)
                for o in flight_offers
            ),
            *(
                ("return", fr.get("return_date") or state.get("return_date"), fr.get("destination_iata"), fr.get("origin_iata"), o)
                for o in return_flight_offers
            ),
        ]
        for leg_dir, leg_date, def_orig, def_dest, offer in tagged_offers:
            segs = [s for s in (offer.get("segments") or []) if isinstance(s, Mapping)]
            first_seg = segs[0] if segs else {}
            last_seg = segs[-1] if segs else {}
            orig = first_seg.get("origin_iata") or def_orig
            dest = last_seg.get("destination_iata") or def_dest
            route = f"{orig} -> {dest}" if orig and dest else None
            safe_url = validate_safe_external_url(offer.get("booking_url") or offer.get("deep_link"))
            prov = str(offer.get("provider_id") or fr.get("primary_provider") or "unknown")
            carrier = (
                first_seg.get("carrier_name")
                or first_seg.get("carrier_code")
                or first_seg.get("carrier")
                or offer.get("validating_carrier")
            )
            stops_count: Optional[int] = (
                max(0, len(segs) - 1) if len(segs) >= 1 else offer.get("stops")
            )
            flight_num = first_seg.get("flight_number")
            offer_price = offer.get("total_price")
            has_valid_price = offer_price is not None and float(offer_price) > 0
            raw_flight_avail = str(offer.get("availability_status") or "").strip().upper()
            flight_avail_status = (
                raw_flight_avail
                if raw_flight_avail in ("AVAILABLE", "UNAVAILABLE", "UNKNOWN")
                else "UNKNOWN"
            )
            flight_avail_provider = (
                str(offer["availability_provider"])
                if flight_avail_status != "UNKNOWN" and offer.get("availability_provider")
                else None
            )
            flight_avail_seats = (
                offer["available_seats"]
                if isinstance(offer.get("available_seats"), int)
                and not isinstance(offer.get("available_seats"), bool)
                else (
                    offer["seats_remaining"]
                    if isinstance(offer.get("seats_remaining"), int)
                    and not isinstance(offer.get("seats_remaining"), bool)
                    else None
                )
            )
            flight_avail_total_seats = (
                offer["total_seats"]
                if isinstance(offer.get("total_seats"), int)
                and not isinstance(offer.get("total_seats"), bool)
                else None
            )
            flight_avail_checked = (
                _parse_dt(offer.get("availability_checked_at"))
                if flight_avail_status != "UNKNOWN"
                else None
            )
            options.append(
                TransportOptionSummary(
                    mode="flight",
                    direction=leg_dir,  # type: ignore[arg-type]
                    journey_date=str(leg_date) if leg_date else None,
                    title=f"Flight {flight_num or route or prov}",
                    provider_id=prov,
                    data_kind="live_provider" if has_valid_price else "static_reference",
                    carrier_or_operator=sanitize_untrusted_text(str(carrier)) if carrier else None,
                    service_number=str(flight_num) if flight_num else None,
                    route=route,
                    origin_name=sanitize_untrusted_text(str(first_seg.get("origin_name")))
                    if first_seg.get("origin_name")
                    else None,
                    destination_name=sanitize_untrusted_text(str(last_seg.get("destination_name")))
                    if last_seg.get("destination_name")
                    else None,
                    departure_time=first_seg.get("departure_time"),
                    arrival_time=last_seg.get("arrival_time"),
                    departure_timezone=first_seg.get("departure_timezone") or resolve_airport_timezone(orig),
                    arrival_timezone=last_seg.get("arrival_timezone") or resolve_airport_timezone(dest),
                    duration_minutes=offer.get("total_duration_minutes"),
                    stops=stops_count if isinstance(stops_count, int) and stops_count >= 0 else None,
                    travel_class=offer.get("cabin_class"),
                    price=float(offer["total_price"])
                    if offer.get("total_price") is not None
                    else None,
                    currency=offer.get("currency"),
                    offer_id=str(offer["offer_id"]) if offer.get("offer_id") else None,
                    availability_status=flight_avail_status,
                    availability_provider=flight_avail_provider,
                    available_seats=flight_avail_seats,
                    total_seats=flight_avail_total_seats,
                    availability_checked_at=flight_avail_checked,
                    external_url=safe_url,
                )
            )
            if safe_url:
                external_links.append(
                    ExternalLinkRecord(
                        label=f"Flight option ({prov})",
                        url=safe_url,
                        category="flight",
                        provider_id=prov,
                    )
                )
        tagged_flight_schedules: List[Tuple[str, Optional[str], Optional[str], Optional[str], Mapping[str, Any]]] = [
            *(
                ("outbound", state.get("departure_date"), fr.get("origin_iata"), fr.get("destination_iata"), s)
                for s in flight_schedules
            ),
            *(
                ("return", fr.get("return_date") or state.get("return_date"), fr.get("destination_iata"), fr.get("origin_iata"), s)
                for s in return_flight_schedules
            ),
        ]
        for leg_dir, leg_date, def_orig, def_dest, sched in tagged_flight_schedules:
            orig = sched.get("origin_iata") or def_orig
            dest = sched.get("destination_iata") or def_dest
            prov = str(sched.get("provider_id") or fr.get("primary_provider") or "unknown")
            sched_carrier = (
                sched.get("carrier_name")
                or sched.get("carrier_code")
                or sched.get("airline_name")
                or sched.get("carrier")
            )
            options.append(
                TransportOptionSummary(
                    mode="flight",
                    direction=leg_dir,  # type: ignore[arg-type]
                    journey_date=str(leg_date) if leg_date else None,
                    title=f"Schedule {sched.get('flight_number') or prov}",
                    provider_id=prov,
                    data_kind="static_reference",
                    carrier_or_operator=sanitize_untrusted_text(str(sched_carrier))
                    if sched_carrier
                    else None,
                    service_number=str(sched.get("flight_number")) if sched.get("flight_number") else None,
                    route=f"{orig} -> {dest}" if orig and dest else None,
                    departure_time=sched.get("scheduled_departure") or sched.get("departure_time"),
                    arrival_time=sched.get("scheduled_arrival") or sched.get("arrival_time"),
                    departure_timezone=sched.get("departure_timezone"),
                    arrival_timezone=sched.get("arrival_timezone"),
                    availability_status="UNKNOWN",
                )
            )
        if fr or flights_status in ("skipped", "failed"):
            provider_sources.append(
                ProviderSourceMeta(
                    domain="flights",
                    provider_id=fr.get("primary_provider"),
                    data_kind="live_provider" if flight_offers else "unavailable",
                    retrieved_at=_parse_dt(fr.get("searched_at")),
                    status=flights_status,
                )
            )
        if flights_status in ("skipped", "failed", "unavailable"):
            unavailable_sections.append(
                UnavailableSectionInfo(
                    section="flights",
                    status=flights_status,  # type: ignore[arg-type]
                    reason=self._agent_reason(
                        "flight_research_agent", agent_statuses, f"Flight research is {flights_status}."
                    ),
                )
            )

        # Trains (outbound + return)
        tr = _as_dict(state.get("train_research"))
        train_fares = [f for f in (tr.get("fares") or []) if isinstance(f, Mapping)]
        return_train_fares = [f for f in (tr.get("return_fares") or []) if isinstance(f, Mapping)]
        train_scheds = [s for s in (tr.get("schedules") or []) if isinstance(s, Mapping)]
        return_train_scheds = [s for s in (tr.get("return_schedules") or []) if isinstance(s, Mapping)]
        train_avail = [a for a in (tr.get("availability") or []) if isinstance(a, Mapping)]
        return_train_avail = [a for a in (tr.get("return_availability") or []) if isinstance(a, Mapping)]
        trains_status = self._mode_status(
            "train_research_agent",
            tr,
            agent_statuses,
            bool(
                train_fares
                or return_train_fares
                or train_scheds
                or return_train_scheds
                or train_avail
                or return_train_avail
            ),
        )

        def _norm_train_avail_status(raw_status: Any, raw_text: Any) -> str:
            combined = f"{raw_status or ''} {raw_text or ''}".strip().upper()
            if not combined:
                return "UNKNOWN"
            if any(tok in combined for tok in ("NOT_AVAILABLE", "NOT AVAILABLE", "UNAVAILABLE", "REGRET", "SOLD_OUT", "CANCEL")):
                return "UNAVAILABLE"
            if "RAC" in combined:
                return "RAC"
            if any(tok in combined for tok in ("WAITLIST", "GNWL", "RLWL", "PQWL", "TQWL", "CKWL", "WL")):
                return "WAITLIST"
            if any(tok in combined for tok in ("AVAILABLE", "CURR_AVBL", "CNF", "AVL")):
                return "AVAILABLE"
            return "UNKNOWN"

        def _build_avail_lookup(
            records: List[Mapping[str, Any]],
        ) -> Tuple[Dict[Tuple[str, str], Dict[str, Any]], Dict[str, Dict[str, Any]]]:
            by_class: Dict[Tuple[str, str], Dict[str, Any]] = {}
            by_train: Dict[str, Dict[str, Any]] = {}
            for rec in records:
                tnum_k = str(rec.get("train_number") or "").strip()
                raw_status = rec.get("status")
                raw_text = rec.get("availability_text")
                if not tnum_k or (not raw_status and not raw_text):
                    continue
                norm_status = _norm_train_avail_status(raw_status, raw_text)
                seats_val = rec.get("available_count")
                if not isinstance(seats_val, int) or isinstance(seats_val, bool):
                    seats_val = None
                entry = {
                    "status": norm_status,
                    "detail": str(raw_text).strip() if raw_text else None,
                    "seats": seats_val,
                    "provider": str(rec["provider_id"]) if rec.get("provider_id") and norm_status != "UNKNOWN" else None,
                    "checked_at": _parse_dt(rec.get("last_updated_at") or rec.get("retrieved_at"))
                    if norm_status != "UNKNOWN"
                    else None,
                }
                tcls_k = str(rec.get("travel_class") or "").strip().upper()
                if tcls_k and (tnum_k, tcls_k) not in by_class:
                    by_class[(tnum_k, tcls_k)] = entry
                if tnum_k not in by_train:
                    by_train[tnum_k] = entry
            return by_class, by_train

        out_avail_cls, out_avail_any = _build_avail_lookup(train_avail)
        ret_avail_cls, ret_avail_any = _build_avail_lookup(return_train_avail)
        train_legs = [
            ("outbound", train_scheds, train_fares, out_avail_cls, out_avail_any, tr.get("journey_date") or state.get("departure_date"), tr.get("origin_station"), tr.get("destination_station")),
            ("return", return_train_scheds, return_train_fares, ret_avail_cls, ret_avail_any, tr.get("return_journey_date") or state.get("return_date"), tr.get("destination_station"), tr.get("origin_station")),
        ]
        for leg_dir, leg_scheds, leg_fares, avail_by_cls, avail_by_train, leg_date, def_orig, def_dest in train_legs:
            fares_by_train: Dict[str, List[Mapping[str, Any]]] = {}
            for fare_row in leg_fares:
                ftnum = str(fare_row.get("train_number") or "").strip()
                if ftnum:
                    fares_by_train.setdefault(ftnum, []).append(fare_row)
            seen_trains = set()
            for sched in leg_scheds:
                tnum = str(sched.get("train_number") or "")
                seen_trains.add(tnum)
                matched_fares = fares_by_train.get(tnum) or [{}]
                prov = str(sched.get("provider_id") or tr.get("primary_provider") or "unknown")
                sched_orig = sched.get("origin_station") or def_orig
                sched_dest = sched.get("destination_station") or def_dest
                route = f"{sched_orig} -> {sched_dest}" if sched_orig and sched_dest else None
                for fare in matched_fares:
                    tcls = str(fare.get("travel_class") or "").strip().upper()
                    matched_entry = (
                        avail_by_cls.get((tnum, tcls)) if tcls else None
                    ) or avail_by_train.get(tnum) or {}
                    options.append(
                        TransportOptionSummary(
                            mode="train",
                            direction=leg_dir,  # type: ignore[arg-type]
                            journey_date=str(leg_date) if leg_date else None,
                            title=f"Train {tnum} {sched.get('train_name') or ''}".strip(),
                            provider_id=prov,
                            data_kind="live_provider",
                            carrier_or_operator="Rail"
                            if not sched.get("train_name")
                            else sanitize_untrusted_text(str(sched.get("train_name"))),
                            service_number=tnum or None,
                            route=route,
                            departure_time=sched.get("departure_time"),
                            arrival_time=sched.get("arrival_time"),
                            duration_minutes=sched.get("duration_minutes") or sched.get("travel_time_minutes"),
                            travel_class=fare.get("travel_class"),
                            price=float(fare["total_fare"]) if fare.get("total_fare") is not None else None,
                            fare_basis="per_person",
                            currency=fare.get("currency"),
                            availability_status=matched_entry.get("status") or "UNKNOWN",
                            availability_provider=matched_entry.get("provider"),
                            available_seats=matched_entry.get("seats"),
                            availability_detail=matched_entry.get("detail"),
                            availability_checked_at=matched_entry.get("checked_at"),
                        )
                    )
            for fare in leg_fares:
                tnum = str(fare.get("train_number") or "")
                if tnum and tnum in seen_trains:
                    continue
                prov = str(fare.get("provider_id") or tr.get("primary_provider") or "unknown")
                tcls = str(fare.get("travel_class") or "").strip().upper()
                matched_entry = (
                    avail_by_cls.get((tnum, tcls)) if tcls else None
                ) or avail_by_train.get(tnum) or {}
                options.append(
                    TransportOptionSummary(
                        mode="train",
                        direction=leg_dir,  # type: ignore[arg-type]
                        journey_date=str(leg_date) if leg_date else None,
                        title=f"Train {tnum or prov} ({fare.get('travel_class') or 'fare'})",
                        provider_id=prov,
                        data_kind="live_provider",
                        service_number=tnum or None,
                        route=f"{def_orig} -> {def_dest}" if def_orig and def_dest else None,
                        travel_class=fare.get("travel_class"),
                        price=float(fare["total_fare"]) if fare.get("total_fare") is not None else None,
                        fare_basis="per_person",
                        currency=fare.get("currency"),
                        availability_status=matched_entry.get("status") or "UNKNOWN",
                        availability_provider=matched_entry.get("provider"),
                        available_seats=matched_entry.get("seats"),
                        availability_detail=matched_entry.get("detail"),
                        availability_checked_at=matched_entry.get("checked_at"),
                    )
                )
        if tr or trains_status in ("skipped", "failed"):
            provider_sources.append(
                ProviderSourceMeta(
                    domain="trains",
                    provider_id=tr.get("primary_provider"),
                    data_kind="live_provider" if (train_fares or train_scheds) else "unavailable",
                    retrieved_at=_parse_dt(tr.get("searched_at")),
                    status=trains_status,
                )
            )
        if trains_status in ("skipped", "failed", "unavailable"):
            unavailable_sections.append(
                UnavailableSectionInfo(
                    section="trains",
                    status=trains_status,  # type: ignore[arg-type]
                    reason=self._agent_reason(
                        "train_research_agent", agent_statuses, f"Train research is {trains_status}."
                    ),
                )
            )

        # Buses & Public Transit (outbound + return)
        br = _as_dict(state.get("bus_research"))
        intercity = [b for b in (br.get("intercity_trips") or []) if isinstance(b, Mapping)]
        return_intercity = [b for b in (br.get("return_intercity_trips") or []) if isinstance(b, Mapping)]
        transit_routes = [r for r in (br.get("transit_routes") or []) if isinstance(r, Mapping)]
        buses_status = self._mode_status(
            "bus_research_agent",
            br,
            agent_statuses,
            bool(intercity or return_intercity or transit_routes),
        )
        tagged_buses: List[Tuple[str, Optional[str], Optional[str], Optional[str], Mapping[str, Any]]] = [
            *(("outbound", br.get("travel_date") or state.get("departure_date"), br.get("origin"), br.get("destination"), b) for b in intercity),
            *(("return", br.get("return_travel_date") or state.get("return_date"), br.get("destination"), br.get("origin"), b) for b in return_intercity),
        ]
        for leg_dir, leg_date, def_orig, def_dest, trip in tagged_buses:
            sched = _as_dict(trip.get("schedule"))
            fare = _as_dict(trip.get("fare"))
            op = _as_dict(trip.get("operator"))
            prov = str(trip.get("provider_id") or br.get("primary_provider") or "unknown")
            orig = sched.get("origin") or def_orig
            dest = sched.get("destination") or def_dest
            safe_url = validate_safe_external_url(trip.get("booking_url"))
            avail_obj = _as_dict(trip.get("availability"))
            bus_is_live = avail_obj.get("is_live_confirmed") is True
            raw_bus_status = str(avail_obj.get("availability_status") or "").strip().upper()
            if bus_is_live and raw_bus_status in ("AVAILABLE", "UNAVAILABLE", "UNKNOWN"):
                bus_avail = raw_bus_status
            elif bus_is_live and raw_bus_status == "SOLD_OUT":
                bus_avail = "UNAVAILABLE"
            else:
                bus_avail = "UNKNOWN"
            bus_seats = (
                avail_obj["seats_available"]
                if bus_is_live
                and isinstance(avail_obj.get("seats_available"), int)
                and not isinstance(avail_obj.get("seats_available"), bool)
                else None
            )
            bus_avail_provider = (
                str(avail_obj.get("provider_id") or prov)
                if bus_is_live and bus_avail != "UNKNOWN"
                else None
            )
            bus_avail_checked = (
                _parse_dt(avail_obj.get("checked_at") or trip.get("retrieved_at"))
                if bus_is_live and bus_avail != "UNKNOWN"
                else None
            )
            options.append(
                TransportOptionSummary(
                    mode="bus",
                    direction=leg_dir,  # type: ignore[arg-type]
                    journey_date=str(leg_date) if leg_date else None,
                    title=f"Bus ({op.get('operator_name') or prov})",
                    provider_id=prov,
                    data_kind="live_provider",
                    carrier_or_operator=sanitize_untrusted_text(op.get("operator_name"))
                    if op.get("operator_name")
                    else None,
                    service_number=str(sched.get("trip_id")) if sched.get("trip_id") else None,
                    travel_class=sanitize_untrusted_text(str(sched.get("bus_type")))
                    if sched.get("bus_type")
                    else None,
                    route=f"{orig} -> {dest}" if orig and dest else None,
                    departure_time=sched.get("departure_time"),
                    arrival_time=sched.get("arrival_time"),
                    price=float(fare["fare_amount"])
                    if fare.get("fare_amount") is not None
                    else None,
                    fare_basis="per_person",
                    currency=fare.get("currency"),
                    availability_status=bus_avail,
                    availability_provider=bus_avail_provider,
                    available_seats=bus_seats,
                    availability_checked_at=bus_avail_checked,
                    external_url=safe_url,
                )
            )
            if safe_url:
                external_links.append(
                    ExternalLinkRecord(
                        label=f"Bus operator ({op.get('operator_name') or prov})",
                        url=safe_url,
                        category="bus",
                        provider_id=prov,
                    )
                )
        for troute in transit_routes:
            prov = str(troute.get("provider_id") or "transitland")
            route_title = (
                troute.get("route_long_name")
                or troute.get("route_short_name")
                or troute.get("long_name")
                or troute.get("short_name")
                or "Transit route"
            )
            options.append(
                TransportOptionSummary(
                    mode="public_transit",
                    title=sanitize_untrusted_text(str(route_title)) or "Transit route",
                    provider_id=prov,
                    data_kind="static_reference",
                    carrier_or_operator=sanitize_untrusted_text(troute.get("operator_name"))
                    if troute.get("operator_name")
                    else None,
                )
            )
        if transit_routes:
            notes.append(
                "Transitland GTFS routes reflect local/public transit schedules only, not commercial intercity tickets."
            )
        if br or buses_status in ("skipped", "failed"):
            provider_sources.append(
                ProviderSourceMeta(
                    domain="buses",
                    provider_id=br.get("primary_provider"),
                    data_kind="live_provider"
                    if intercity
                    else ("static_reference" if transit_routes else "unavailable"),
                    retrieved_at=_parse_dt(br.get("searched_at")),
                    status=buses_status,
                )
            )
        if buses_status in ("skipped", "failed", "unavailable"):
            unavailable_sections.append(
                UnavailableSectionInfo(
                    section="buses",
                    status=buses_status,  # type: ignore[arg-type]
                    reason=self._agent_reason(
                        "bus_research_agent", agent_statuses, f"Bus research is {buses_status}."
                    ),
                )
            )

        mode_statuses = (flights_status, trains_status, buses_status)
        if options and any(s in ("failed", "unavailable") for s in mode_statuses):
            overall_transport = "partial"
        elif options:
            overall_transport = "available"
        elif all(s == "skipped" for s in mode_statuses):
            overall_transport = "skipped"
        elif any(s == "failed" for s in mode_statuses):
            overall_transport = "failed"
        else:
            overall_transport = "unavailable"

        if options:
            # Rank genuinely available & priced options first; push NOT AVAILABLE / unpriced last
            options = [
                pair[1]
                for pair in sorted(
                    enumerate(options),
                    key=lambda pair: transport_option_rank_key(
                        pair[1].mode, pair[1].price, pair[1].availability_status, pair[0]
                    ),
                )
            ]
            notes.append(
                "Transport fares and schedules preserve original provider values; no tickets have been booked."
            )

        return TransportSectionSummary(
            status=overall_transport,  # type: ignore[arg-type]
            flights_status=flights_status,
            trains_status=trains_status,
            buses_status=buses_status,
            options=options,
            alternatives_count=len(options),
            notes=notes,
        )

    def _build_hotel_section(
        self,
        state: Mapping[str, Any],
        agent_statuses: Mapping[str, Any],
        provider_sources: List[ProviderSourceMeta],
        external_links: List[ExternalLinkRecord],
        unavailable_sections: List[UnavailableSectionInfo],
    ) -> HotelSectionSummary:
        hr = _as_dict(state.get("hotel_research"))
        accoms = [a for a in (hr.get("accommodations") or []) if isinstance(a, Mapping)]
        status = self._mode_status("hotel_research_agent", hr, agent_statuses, bool(accoms))
        normalized_status = "unavailable" if status == "no_results" else status

        items: List[AccommodationOptionSummary] = []
        for acc in accoms:
            hotel_label = sanitize_untrusted_text(acc.get("name"))
            if not hotel_label or _HEX_PLACE_ID_RE.match(hotel_label):
                continue

            prov = str(acc.get("provider_id") or hr.get("primary_provider") or "geoapify")
            contact = _as_dict(acc.get("contact"))
            fac = _as_dict(acc.get("facilities"))
            amenities: List[str] = [
                str(a).strip()
                for a in (acc.get("amenities") or [])
                if isinstance(a, str) and a.strip()
            ]
            if fac.get("internet_access") is True and "Wi-Fi" not in amenities:
                amenities.append("Wi-Fi")
            if (fac.get("wheelchair") is True or str(fac.get("wheelchair") or "").lower() == "yes") and "Wheelchair Accessible" not in amenities:
                amenities.append("Wheelchair Accessible")

            raw_coords = acc.get("coordinates")
            coords_obj = (
                raw_coords
                if raw_coords is None
                else (
                    raw_coords
                    if hasattr(raw_coords, "latitude")
                    else {
                        "latitude": float(raw_coords["latitude"]),
                        "longitude": float(raw_coords["longitude"]),
                    }
                    if isinstance(raw_coords, Mapping)
                    and raw_coords.get("latitude") is not None
                    and raw_coords.get("longitude") is not None
                    else None
                )
            )

            safe_website = validate_safe_external_url(
                acc.get("link") or acc.get("website") or contact.get("website")
            )
            safe_img = validate_safe_external_url(acc.get("image_url"))
            raw_ppn = acc.get("price_per_night")
            ppn = (
                round(float(raw_ppn), 2)
                if isinstance(raw_ppn, (int, float)) and not isinstance(raw_ppn, bool) and raw_ppn > 0
                else None
            )
            raw_tot = acc.get("total_price")
            tot = (
                round(float(raw_tot), 2)
                if isinstance(raw_tot, (int, float)) and not isinstance(raw_tot, bool) and raw_tot > 0
                else None
            )
            has_price = ppn is not None or tot is not None
            raw_cat = acc.get("category") or next(
                (c for c in (acc.get("categories") or []) if _clean_place_category(c)),
                None,
            )
            rating_val = acc.get("rating")
            reviews_val = acc.get("reviews")
            items.append(
                AccommodationOptionSummary(
                    name=hotel_label,
                    category=_clean_place_category(raw_cat),
                    address=_extract_address(acc.get("address")),
                    coordinates=coords_obj,  # type: ignore[arg-type]
                    distance_meters=acc.get("distance_meters"),
                    amenities=amenities[:8],
                    stars=acc.get("stars") if isinstance(acc.get("stars"), int) else None,
                    rating=round(float(rating_val), 2)
                    if isinstance(rating_val, (int, float)) and not isinstance(rating_val, bool)
                    else None,
                    reviews=int(reviews_val)
                    if isinstance(reviews_val, (int, float)) and not isinstance(reviews_val, bool)
                    else None,
                    price_per_night=ppn,
                    total_price=tot,
                    currency=str(acc.get("currency")).upper() if (has_price and acc.get("currency")) else None,
                    phone=sanitize_untrusted_text(contact.get("phone")) if contact.get("phone") else None,
                    website=safe_website,
                    image_url=safe_img,
                    provider_id=prov,
                    data_kind="static_reference" if prov == "geoapify" else "live_provider",
                    is_bookable=bool(acc.get("is_bookable", False)) and prov != "geoapify",
                    price_available=has_price,
                )
            )
            if safe_website:
                external_links.append(
                    ExternalLinkRecord(
                        label=hotel_label,
                        url=safe_website,
                        category="hotel",
                        provider_id=prov,
                    )
                )

        notes: List[str] = []
        if not items:
            for w in hr.get("warnings") or []:
                clean_w = sanitize_untrusted_text(str(w))
                if clean_w and clean_w not in notes:
                    notes.append(clean_w)
            for err in hr.get("provider_errors") or []:
                if isinstance(err, Mapping) and err.get("message"):
                    msg = f"{err.get('provider_id', 'provider')}: {sanitize_untrusted_text(str(err['message']))}"
                    if msg not in notes:
                        notes.append(msg)
        elif hr.get("primary_provider") == "geoapify" or any(i.provider_id == "geoapify" for i in items):
            notes.append(
                "Accommodation listings come from Geoapify/OpenStreetMap place discovery; live pricing, live room availability, and bookings are not supported."
            )

        has_live_pricing = any(i.price_available for i in items)
        has_live_avail = bool(hr.get("supports_live_availability", False)) and has_live_pricing
        if hr or normalized_status in ("skipped", "failed"):
            provider_sources.append(
                ProviderSourceMeta(
                    domain="hotels",
                    provider_id=hr.get("primary_provider"),
                    data_kind="live_provider" if has_live_pricing else ("static_reference" if items else "unavailable"),
                    retrieved_at=_parse_dt(hr.get("searched_at")),
                    attribution=hr.get("attribution"),
                    status=normalized_status,
                )
            )
        if normalized_status in ("skipped", "failed", "unavailable"):
            unavailable_sections.append(
                UnavailableSectionInfo(
                    section="hotels",
                    status=normalized_status,  # type: ignore[arg-type]
                    reason=self._agent_reason(
                        "hotel_research_agent",
                        agent_statuses,
                        notes[0] if notes else f"Hotel discovery is {normalized_status}.",
                    ),
                )
            )

        return HotelSectionSummary(
            status=normalized_status,  # type: ignore[arg-type]
            supports_live_pricing=has_live_pricing,
            supports_live_availability=has_live_avail,
            accommodations=items,
            total_found=len(items),
            attribution=hr.get("attribution"),
            notes=notes,
        )

    def _build_destination_section(
        self,
        state: Mapping[str, Any],
        agent_statuses: Mapping[str, Any],
        provider_sources: List[ProviderSourceMeta],
        external_links: List[ExternalLinkRecord],
        unavailable_sections: List[UnavailableSectionInfo],
    ) -> DestinationActivitiesSummary:
        dr = _as_dict(state.get("destination_research"))
        attrs = [a for a in (dr.get("attractions") or []) if isinstance(a, Mapping)]
        status = self._mode_status(
            "destination_activities_agent", dr, agent_statuses, bool(attrs)
        )
        normalized_status = "unavailable" if status == "no_results" else status

        activities: List[ActivityOptionSummary] = []
        for attr in attrs:
            attr_label = sanitize_untrusted_text(attr.get("name"))
            if not attr_label or _HEX_PLACE_ID_RE.match(attr_label):
                continue
            prov = str(attr.get("provider_id") or dr.get("primary_provider") or "geoapify")
            safe_website = validate_safe_external_url(
                attr.get("website") or _as_dict(attr.get("contact")).get("website")
            )
            safe_img = validate_safe_external_url(attr.get("image_url"))
            raw_coords = attr.get("coordinates")
            coords_obj = (
                raw_coords
                if raw_coords is None
                else (
                    raw_coords
                    if hasattr(raw_coords, "latitude")
                    else {
                        "latitude": float(raw_coords["latitude"]),
                        "longitude": float(raw_coords["longitude"]),
                    }
                    if isinstance(raw_coords, Mapping)
                    and raw_coords.get("latitude") is not None
                    and raw_coords.get("longitude") is not None
                    else None
                )
            )
            cats = attr.get("categories") or []
            raw_cat = attr.get("category") or next(
                (c for c in cats if _clean_place_category(c)),
                None,
            )
            activities.append(
                ActivityOptionSummary(
                    name=attr_label,
                    category=_clean_place_category(raw_cat),
                    address=_extract_address(attr.get("address")),
                    coordinates=coords_obj,  # type: ignore[arg-type]
                    distance_meters=attr.get("distance_meters"),
                    opening_hours=attr.get("opening_hours"),
                    website=safe_website,
                    image_url=safe_img,
                    provider_id=prov,
                    data_kind="static_reference" if prov == "geoapify" else "live_provider",
                )
            )
            if safe_website:
                external_links.append(
                    ExternalLinkRecord(
                        label=attr_label,
                        url=safe_website,
                        category="activity",
                        provider_id=prov,
                    )
                )

        if dr or normalized_status in ("skipped", "failed"):
            provider_sources.append(
                ProviderSourceMeta(
                    domain="destination_activities",
                    provider_id=dr.get("primary_provider"),
                    data_kind="static_reference" if activities else "unavailable",
                    retrieved_at=_parse_dt(dr.get("searched_at")),
                    attribution=dr.get("attribution"),
                    status=normalized_status,
                )
            )
        if normalized_status in ("skipped", "failed", "unavailable"):
            unavailable_sections.append(
                UnavailableSectionInfo(
                    section="destination_activities",
                    status=normalized_status,  # type: ignore[arg-type]
                    reason=self._agent_reason(
                        "destination_activities_agent",
                        agent_statuses,
                        f"Destination activities research is {normalized_status}.",
                    ),
                )
            )

        return DestinationActivitiesSummary(
            status=normalized_status,  # type: ignore[arg-type]
            destination=dr.get("destination") or state.get("destination"),
            activities=activities,
            total_found=len(activities),
            attribution=dr.get("attribution"),
        )

    def _build_itinerary_section(
        self,
        state: Mapping[str, Any],
        agent_statuses: Mapping[str, Any],
        provider_sources: List[ProviderSourceMeta],
        unavailable_sections: List[UnavailableSectionInfo],
        warnings: List[str],
    ) -> ItinerarySectionSummary:
        ip = _as_dict(state.get("itinerary_plan"))
        itin_agent_status = str(_as_dict(agent_statuses.get("itinerary_agent")).get("status") or "")
        gen_status = str(ip.get("generation_status") or "")
        raw_days = ip.get("days") or []
        days = [
            d if isinstance(d, ItineraryDayItem) else ItineraryDayItem.model_validate(d)
            for d in raw_days
            if isinstance(d, (Mapping, ItineraryDayItem))
        ]

        if itin_agent_status == "failed" or gen_status == "failed":
            sec_status = "failed"
        elif gen_status in ("unavailable", "no_results") or not ip:
            sec_status = "unavailable"
        elif gen_status == "partial_failure":
            sec_status = "partial"
        else:
            sec_status = "available" if days else "unavailable"

        _add_unique(warnings, ip.get("warnings") or [])
        if ip or itin_agent_status == "failed":
            provider_sources.append(
                ProviderSourceMeta(
                    domain="itinerary",
                    provider_id=", ".join(ip.get("data_sources") or []) or None,
                    data_kind="estimate" if days else "unavailable",
                    retrieved_at=_parse_dt(ip.get("generated_at")),
                    status=sec_status,
                )
            )
        if sec_status in ("unavailable", "failed"):
            unavailable_sections.append(
                UnavailableSectionInfo(
                    section="itinerary",
                    status=sec_status,  # type: ignore[arg-type]
                    reason=self._agent_reason(
                        "itinerary_agent",
                        agent_statuses,
                        (ip.get("warnings") or ["Day-wise itinerary could not be generated."])[0],
                    ),
                )
            )

        return ItinerarySectionSummary(
            status=sec_status,  # type: ignore[arg-type]
            trip_duration_days=int(ip.get("trip_duration_days") or state.get("trip_duration_days") or 0),
            days=days,
            notes=[str(n) for n in (ip.get("notes") or []) if isinstance(n, str)],
        )

    def _build_budget_section(
        self,
        state: Mapping[str, Any],
        agent_statuses: Mapping[str, Any],
        provider_sources: List[ProviderSourceMeta],
        unavailable_sections: List[UnavailableSectionInfo],
        warnings: List[str],
    ) -> BudgetSectionSummary:
        be = _as_dict(state.get("budget_estimate"))
        budget_agent_status = str(
            _as_dict(agent_statuses.get("budget_optimization_agent")).get("status") or ""
        )
        base_currency = str(be.get("currency") or state.get("currency") or "INR")
        _add_unique(warnings, be.get("warnings") or [])

        if budget_agent_status == "failed":
            sec_status = "failed"
        elif not be:
            sec_status = "unavailable"
        elif be.get("missing_cost_categories") or be.get("budget_fit_status") == "incomplete_pricing":
            sec_status = "incomplete_pricing"
        else:
            sec_status = "available"

        categories = [
            c if isinstance(c, BudgetCategoryItem) else BudgetCategoryItem.model_validate(c)
            for c in (be.get("categories") or [])
            if isinstance(c, (Mapping, BudgetCategoryItem))
        ]
        recommendations = [
            r
            if isinstance(r, OptimizationRecommendation)
            else OptimizationRecommendation.model_validate(r)
            for r in (be.get("recommendations") or [])
            if isinstance(r, (Mapping, OptimizationRecommendation))
        ]
        missing_cats = [str(m) for m in (be.get("missing_cost_categories") or [])]

        if be or budget_agent_status == "failed":
            provider_sources.append(
                ProviderSourceMeta(
                    domain="budget",
                    provider_id=", ".join(be.get("source_references") or []) or None,
                    data_kind="estimate" if be else "unavailable",
                    retrieved_at=_parse_dt(be.get("calculated_at")),
                    status=sec_status,
                )
            )
        if sec_status in ("unavailable", "failed", "incomplete_pricing"):
            reason = (
                f"Missing provider prices for: {', '.join(missing_cats)}."
                if sec_status == "incomplete_pricing" and missing_cats
                else self._agent_reason(
                    "budget_optimization_agent",
                    agent_statuses,
                    f"Budget breakdown is {sec_status}.",
                )
            )
            unavailable_sections.append(
                UnavailableSectionInfo(
                    section="budget",
                    status="incomplete" if sec_status == "incomplete_pricing" else sec_status,  # type: ignore[arg-type]
                    reason=reason,
                )
            )

        return BudgetSectionSummary(
            status=sec_status,  # type: ignore[arg-type]
            currency=base_currency,
            user_budget=be.get("user_budget")
            if be.get("user_budget") is not None
            else state.get("total_budget"),
            total_estimated=be.get("total_estimated"),
            quoted_total=float(be.get("quoted_total") or 0.0),
            estimated_guidance_total=float(be.get("estimated_guidance_total") or 0.0),
            per_person_estimated=be.get("per_person_estimated"),
            budget_delta=be.get("budget_delta"),
            within_budget=be.get("within_budget"),
            budget_fit_status=be.get("budget_fit_status"),
            llm_guidance=be.get("llm_guidance"),
            unconverted_totals=dict(be.get("unconverted_totals") or {}),
            categories=categories,
            missing_cost_categories=missing_cats,
            recommendations=recommendations,
            notes=[str(n) for n in (be.get("notes") or []) if isinstance(n, str)],
        )

    def _agent_reason(
        self, agent_id: str, agent_statuses: Mapping[str, Any], default: str
    ) -> str:
        rec = _as_dict(agent_statuses.get(agent_id))
        raw = rec.get("error") or rec.get("message") or default
        return _clean_text(str(raw))

    def _compose_summary_text(
        self,
        *,
        trip_summary: TripOverviewSummary,
        workflow_status: str,
        transport: TransportSectionSummary,
        hotels: HotelSectionSummary,
        itinerary: ItinerarySectionSummary,
        budget: BudgetSectionSummary,
        unavailable_sections: List[UnavailableSectionInfo],
    ) -> str:
        header = (
            f"Trip plan from {trip_summary.source} to {trip_summary.destination} "
            f"({trip_summary.departure_date} to {trip_summary.return_date}, "
            f"{trip_summary.trip_duration_days} day(s), {trip_summary.travelers} traveler(s))."
        )
        details: List[str] = [header]
        details.append(f"Transport options found: {transport.alternatives_count}.")
        details.append(f"Stays discovered: {hotels.total_found}.")
        details.append(f"Itinerary days planned: {len(itinerary.days)}.")
        if budget.total_estimated is not None:
            details.append(
                f"Estimated trip total: {budget.total_estimated} {budget.currency}."
            )
        elif budget.user_budget is None:
            details.append("No budget cap set; live provider price quotes may appear where available.")
        else:
            details.append("Provider pricing is currently unavailable for a full budget total.")
        if unavailable_sections:
            names = ", ".join(u.section.replace("_", " ") for u in unavailable_sections)
            details.append(f"Some details are limited or unavailable for: {names}.")
        details.append("No bookings or payments have been executed.")
        return " ".join(details)

