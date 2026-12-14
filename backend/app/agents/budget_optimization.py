import json
import math
import re
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Dict, List, Literal, Mapping, Optional, Tuple

from pydantic import BaseModel, Field, ValidationError

from app.agents.base import BaseAgent
from app.agents.utils import sanitize_secret_message
from app.graph.state import (
    BudgetCategoryItem,
    BudgetEstimateState,
    CurrencyConversionDetail,
    OptimizationRecommendation,
)
from app.services.providers import ProviderCategory
from app.services.transport_ranking import transport_option_rank_key

if TYPE_CHECKING:
    from app.services.llm.gateway import LLMGateway


def _validate_non_negative_amount(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"Monetary value for '{label}' must be numeric.")
    num = float(value)
    if not math.isfinite(num) or num < 0:
        raise ValueError(f"Monetary value for '{label}' must be finite and non-negative.")
    return round(num, 2)


def _normalize_currency(code: Any, label: str = "currency") -> str:
    if not isinstance(code, str):
        raise ValueError(f"Invalid {label}: expected 3-letter currency code.")
    cleaned = code.strip().upper()
    if len(cleaned) != 3 or not cleaned.isalpha():
        raise ValueError(f"Invalid {label} '{code}': expected 3-letter currency code.")
    return cleaned


class _LLMBudgetRecommendation(BaseModel):
    category: Literal["transport", "accommodation", "itinerary", "budget"] = "budget"
    title: str = Field(..., min_length=3, max_length=140)
    description: str = Field(..., min_length=6, max_length=360)


class _LLMBudgetGuidance(BaseModel):
    guidance_summary: str = Field(..., min_length=6, max_length=500)
    recommendations: List[_LLMBudgetRecommendation] = Field(default_factory=list)


def _extract_budget_json(raw_text: str) -> str:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    first_brace = cleaned.find("{")
    last_brace = cleaned.rfind("}")
    if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
        return cleaned[first_brace : last_brace + 1]
    return cleaned


def _parse_llm_budget_guidance(raw_text: str) -> _LLMBudgetGuidance:
    from app.services.llm.base import IntentModelOutputError

    try:
        parsed = json.loads(_extract_budget_json(raw_text))
        return _LLMBudgetGuidance.model_validate(parsed)
    except (json.JSONDecodeError, ValidationError, TypeError, ValueError) as exc:
        raise IntentModelOutputError(
            f"Malformed budget guidance JSON from LLM provider: {exc}",
            category="invalid_json",
        ) from exc


class BudgetOptimizationAgent(BaseAgent):
    """Operational Budget & Optimization Agent using verified TripState pricing + optional LLM guidance."""

    agent_id = "budget_optimization_agent"
    display_name = "Budget & Optimization Agent"
    description = (
        "Computes deterministic category expense breakdowns, per-person/daily metrics, budget fit, "
        "and verifiable cost-optimization recommendations without fabricating missing prices."
    )
    implemented = True
    required_state_fields = ("currency",)
    output_state_fields = ("budget_estimate",)
    provider_categories = (ProviderCategory.LLM,)

    def __init__(
        self,
        exchange_rates: Optional[Dict[str, float]] = None,
        llm_gateway: Optional["LLMGateway"] = None,
    ) -> None:
        self._default_exchange_rates = exchange_rates or {}
        self._llm_gateway = llm_gateway

    async def _generate_llm_guidance(
        self,
        *,
        destination: Optional[str],
        currency: str,
        travelers: int,
        duration_days: int,
        user_budget: Optional[float],
        quoted_total: float,
        estimated_guidance_total: float,
        missing_categories: List[str],
        unconverted_totals: Mapping[str, float],
    ) -> Tuple[Optional[_LLMBudgetGuidance], Optional[str], Optional[str]]:
        if self._llm_gateway is None:
            return None, None, None

        context_lines = [
            f"Destination: {destination or 'Trip destination'}",
            f"Duration: {duration_days} day(s), Travelers: {travelers}",
            f"Currency: {currency}",
            f"User target budget: {user_budget if user_budget is not None else 'Not provided'}",
            f"Verified quoted total: {quoted_total} {currency}",
            f"User-supplied estimated items: {estimated_guidance_total} {currency}",
            f"Unknown/unpriced categories: {', '.join(missing_categories) if missing_categories else 'None'}",
        ]
        if unconverted_totals:
            context_lines.append(f"Unconverted quotes in other currencies: {dict(unconverted_totals)}")

        messages = [
            {
                "role": "system",
                "content": (
                    "You are TripMate AI's financial travel advisor. Return ONLY valid JSON matching: "
                    '{"guidance_summary":"Concise budget planning note","recommendations":[{"category":"budget","title":"Tip title","description":"Actionable qualitative tip"}]}. '
                    "Rules: Provide concise qualitative cost-planning advice based ONLY on the facts supplied. "
                    "NEVER invent or guess airline fares, hotel room rates, attraction ticket prices, or numeric rupee/dollar savings."
                ),
            },
            {"role": "user", "content": "\n".join(context_lines)},
        ]

        try:
            parsed, meta = await self._llm_gateway.complete_structured_json(
                messages,
                _parse_llm_budget_guidance,
                temperature=0.2,
                max_tokens=700,
            )
            warn = (
                "Optional budget context was trimmed to fit AI prompt limits; verified totals were preserved."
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
                return None, None, f"Cloud AI budget guidance unavailable ({safe}); deterministic breakdown preserved."
            safe = sanitize_secret_message(str(exc)) or type(exc).__name__
            return None, None, f"Cloud AI budget guidance failed ({safe}); deterministic breakdown preserved."

    def _resolve_rate(
        self,
        from_currency: str,
        to_currency: str,
        rates_map: Mapping[str, Any],
    ) -> Optional[float]:
        if from_currency == to_currency:
            return 1.0

        for key in (f"{from_currency}_{to_currency}", f"{from_currency}/{to_currency}", from_currency):
            if key in rates_map:
                raw = rates_map[key]
                if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                    raise ValueError(f"Exchange rate '{key}' must be numeric.")
                rate = float(raw)
                if not math.isfinite(rate) or rate <= 0:
                    raise ValueError(f"Exchange rate '{key}' must be positive and finite.")
                return rate
        return None

    def _convert_amount(
        self,
        amount: float,
        from_currency: str,
        to_currency: str,
        rates_map: Mapping[str, Any],
        conversions_applied: List[CurrencyConversionDetail],
        seen_conversions: set[Tuple[str, str]],
    ) -> Optional[float]:
        if from_currency == to_currency:
            return round(amount, 2)
        rate = self._resolve_rate(from_currency, to_currency, rates_map)
        if rate is None:
            return None
        pair = (from_currency, to_currency)
        if pair not in seen_conversions:
            seen_conversions.add(pair)
            conversions_applied.append(
                CurrencyConversionDetail(
                    from_currency=from_currency,
                    to_currency=to_currency,
                    rate=rate,
                    source="configured_exchange_rates",
                )
            )
        return round(amount * rate, 2)

    async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
        raw_budget = state.get("total_budget")
        user_budget = (
            _validate_non_negative_amount(raw_budget, "total_budget")
            if raw_budget is not None
            else None
        )
        user_currency = _normalize_currency(state["currency"], "currency")
        travelers = int(state.get("travelers") or 1)
        if travelers < 1:
            raise ValueError("Traveler count must be at least 1.")
        duration_days = int(state.get("trip_duration_days") or 1)
        if duration_days < 1:
            raise ValueError("trip_duration_days must be at least 1.")

        raw_rates = state.get("exchange_rates")
        rates_map: Dict[str, Any] = dict(self._default_exchange_rates)
        if isinstance(raw_rates, Mapping):
            rates_map.update(raw_rates)
        elif raw_rates is not None:
            raise ValueError("exchange_rates must be a mapping of currency pairs to positive rates.")

        calculated_at = datetime.now(timezone.utc)
        warnings: List[str] = []
        notes: List[str] = []
        source_references: List[str] = []
        missing_cost_categories: List[str] = []
        unconverted_totals: Dict[str, float] = {}
        conversions_applied: List[CurrencyConversionDetail] = []
        seen_conversions: set[Tuple[str, str]] = set()
        has_partial_upstream_failure = False

        def add_ref(ref: Optional[str]) -> None:
            if ref and ref not in source_references:
                source_references.append(ref)

        def add_unconverted(curr: str, amt: float) -> None:
            unconverted_totals[curr] = round(unconverted_totals.get(curr, 0.0) + amt, 2)

        # ------------------------------------------------------------------
        # 1. Transport cost collection across outbound and return legs
        # ------------------------------------------------------------------
        def _collect_leg_options(
            leg: Literal["outbound", "return"],
        ) -> Tuple[
            List[Tuple[str, str, float, float, str, str, Tuple[int, float, int]]],
            List[Tuple[str, str, float, str]],
        ]:
            nonlocal has_partial_upstream_failure
            conv: List[Tuple[str, str, float, float, str, str, Tuple[int, float, int]]] = []
            unconv: List[Tuple[str, str, float, str]] = []
            offers_key = "offers" if leg == "outbound" else "return_offers"
            fares_key = "fares" if leg == "outbound" else "return_fares"
            avail_key = "availability" if leg == "outbound" else "return_availability"
            buses_key = "intercity_trips" if leg == "outbound" else "return_intercity_trips"
            leg_label = "Outbound" if leg == "outbound" else "Return"

            flight_raw = state.get("flight_research")
            if isinstance(flight_raw, Mapping):
                if leg == "outbound" and flight_raw.get("search_status") in ("partial_failure", "failed"):
                    has_partial_upstream_failure = True
                for offer in flight_raw.get(offers_key) or []:
                    if not isinstance(offer, Mapping) or offer.get("total_price") is None:
                        continue
                    amt = _validate_non_negative_amount(offer["total_price"], "flight.total_price")
                    if amt <= 0:
                        continue
                    curr = _normalize_currency(offer.get("currency", user_currency), "flight.currency")
                    pid = str(offer.get("provider_id") or flight_raw.get("primary_provider") or "flight")
                    avail_str = (
                        f"{offer['seats_remaining']} seat(s) left"
                        if isinstance(offer.get("seats_remaining"), int)
                        else None
                    )
                    converted = self._convert_amount(
                        amt, curr, user_currency, rates_map, conversions_applied, seen_conversions
                    )
                    if converted is not None:
                        rank_key = transport_option_rank_key("flight", converted, avail_str, len(conv))
                        conv.append(
                            ("flight", pid, converted, amt, curr, f"{leg_label} quoted flight offer total", rank_key)
                        )
                    else:
                        unconv.append(("flight", pid, amt, curr))

            train_raw = state.get("train_research")
            if isinstance(train_raw, Mapping):
                if leg == "outbound" and train_raw.get("search_status") in ("partial_failure", "failed"):
                    has_partial_upstream_failure = True
                train_avail_exact: Dict[Tuple[str, str], str] = {}
                train_avail_any: Dict[str, str] = {}
                for av in train_raw.get(avail_key) or []:
                    if not isinstance(av, Mapping) or not av.get("train_number"):
                        continue
                    tnum_av = str(av["train_number"]).strip()
                    tcls_av = str(av.get("travel_class") or "").strip().upper()
                    av_text = str(av.get("availability_text") or av.get("status") or "").strip()
                    if not av_text:
                        continue
                    if tcls_av and (tnum_av, tcls_av) not in train_avail_exact:
                        train_avail_exact[(tnum_av, tcls_av)] = av_text
                    if tnum_av not in train_avail_any:
                        train_avail_any[tnum_av] = av_text

                for fare in train_raw.get(fares_key) or []:
                    if not isinstance(fare, Mapping) or fare.get("total_fare") is None:
                        continue
                    per_pax = _validate_non_negative_amount(fare["total_fare"], "train.total_fare")
                    if per_pax <= 0:
                        continue
                    total_train = round(per_pax * travelers, 2)
                    curr = _normalize_currency(fare.get("currency", "INR"), "train.currency")
                    pid = str(fare.get("provider_id") or train_raw.get("primary_provider") or "train")
                    tclass = str(fare.get("travel_class") or "").strip().upper()
                    tnum_f = str(fare.get("train_number") or "").strip()
                    avail_str = train_avail_exact.get((tnum_f, tclass)) or train_avail_any.get(tnum_f)
                    converted = self._convert_amount(
                        total_train, curr, user_currency, rates_map, conversions_applied, seen_conversions
                    )
                    if converted is not None:
                        rank_key = transport_option_rank_key("train", converted, avail_str, len(conv))
                        conv.append(
                            (
                                "train",
                                pid,
                                converted,
                                total_train,
                                curr,
                                f"{leg_label} train class {tclass or 'rail'} ({per_pax} x {travelers} traveler(s))",
                                rank_key,
                            )
                        )
                    else:
                        unconv.append(("train", pid, total_train, curr))

            bus_raw = state.get("bus_research")
            if isinstance(bus_raw, Mapping):
                if leg == "outbound" and bus_raw.get("search_status") in ("partial_failure", "failed"):
                    has_partial_upstream_failure = True
                for trip in bus_raw.get(buses_key) or []:
                    if not isinstance(trip, Mapping):
                        continue
                    fare_obj = trip.get("fare")
                    if not isinstance(fare_obj, Mapping) or fare_obj.get("fare_amount") is None:
                        continue
                    per_seat = _validate_non_negative_amount(fare_obj["fare_amount"], "bus.fare_amount")
                    if per_seat <= 0:
                        continue
                    total_bus = round(per_seat * travelers, 2)
                    curr = _normalize_currency(fare_obj.get("currency", "INR"), "bus.currency")
                    pid = str(fare_obj.get("provider_id") or trip.get("provider_id") or "bus")
                    avail_obj = trip.get("availability") if isinstance(trip.get("availability"), Mapping) else {}
                    bus_avail = (
                        f"{avail_obj['seats_available']} seat(s)"
                        if isinstance(avail_obj.get("seats_available"), int)
                        else (str(avail_obj.get("availability_status")) if avail_obj.get("availability_status") else None)
                    )
                    converted = self._convert_amount(
                        total_bus, curr, user_currency, rates_map, conversions_applied, seen_conversions
                    )
                    if converted is not None:
                        rank_key = transport_option_rank_key("bus", converted, bus_avail, len(conv))
                        conv.append(
                            (
                                "bus",
                                pid,
                                converted,
                                total_bus,
                                curr,
                                f"{leg_label} bus fare ({per_seat} x {travelers} traveler(s))",
                                rank_key,
                            )
                        )
                    else:
                        unconv.append(("bus", pid, total_bus, curr))
            return conv, unconv

        outbound_convertible, outbound_unconverted = _collect_leg_options("outbound")
        return_convertible, return_unconverted = _collect_leg_options("return")
        convertible_transport_options = [*outbound_convertible, *return_convertible]
        unconverted_transport_options = [*outbound_unconverted, *return_unconverted]

        transport_amount = 0.0
        transport_status = "unknown"
        transport_provider: Optional[str] = None
        transport_note: Optional[str] = None
        selected_transport: Optional[Tuple[str, str, float, float, str, str]] = None

        if outbound_convertible and return_convertible:
            best_out = min(outbound_convertible, key=lambda x: x[6])
            same_mode_returns = [r for r in return_convertible if r[0] == best_out[0]]
            best_ret = min(same_mode_returns or return_convertible, key=lambda x: x[6])
            combined_total = round(best_out[2] + best_ret[2], 2)
            selected_transport = (
                best_out[0],
                best_out[1],
                combined_total,
                combined_total,
                user_currency,
                f"Round-trip {best_out[0].title()}: Outbound {best_out[2]:g} + Return {best_ret[2]:g} {user_currency}",
            )
            transport_amount = combined_total
            transport_status = "quoted"
            transport_provider = best_out[1]
            transport_note = selected_transport[5]
            add_ref(best_out[1])
            add_ref(best_ret[1])
        elif outbound_convertible or return_convertible:
            pool = list(outbound_convertible or return_convertible)
            pool.sort(key=lambda x: x[6])
            chosen = pool[0]
            selected_transport = chosen[:6]
            transport_amount = chosen[2]
            transport_status = "quoted"
            transport_provider = chosen[1]
            transport_note = f"{chosen[0].title()}: {chosen[5]}"
            add_ref(transport_provider)
        elif unconverted_transport_options:
            mode, pid, raw_amt, raw_curr = min(unconverted_transport_options, key=lambda x: x[2])
            add_unconverted(raw_curr, raw_amt)
            transport_status = "partially_quoted"
            transport_provider = pid
            add_ref(pid)
            warnings.append(
                f"Missing exchange rate for {raw_curr} -> {user_currency}; {mode} cost ({raw_amt} {raw_curr}) kept separate in unconverted_totals."
            )
            missing_cost_categories.append("transport")
        else:
            missing_cost_categories.append("transport")
            warnings.append("No transport fare quotes found in TripState.")

        # Warn on unconverted secondary transport options if any currency lacked a rate
        for mode, pid, raw_amt, raw_curr in unconverted_transport_options:
            if convertible_transport_options:
                warnings.append(
                    f"Alternative {mode} option from '{pid}' in {raw_curr} ({raw_amt}) excluded from {user_currency} comparison due to missing exchange rate."
                )

        # ------------------------------------------------------------------
        # 2. Accommodation costs (never fabricated; Geoapify is discovery-only)
        # ------------------------------------------------------------------
        accom_amount = 0.0
        accom_status = "unknown"
        accom_provider: Optional[str] = None
        accom_note = "No live hotel prices available."
        nights = max(duration_days - 1, 1)

        hotel_raw = state.get("hotel_research")
        if isinstance(hotel_raw, Mapping):
            if hotel_raw.get("search_status") in ("partial_failure", "failed"):
                has_partial_upstream_failure = True
            accom_provider = hotel_raw.get("primary_provider")
            quoted_accom: List[Tuple[float, str, str]] = []
            for hotel in hotel_raw.get("accommodations") or []:
                if not isinstance(hotel, Mapping):
                    continue
                if hotel.get("total_price") is not None:
                    amt = _validate_non_negative_amount(hotel["total_price"], "hotel.total_price")
                    curr = _normalize_currency(hotel.get("currency", user_currency), "hotel.currency")
                    quoted_accom.append((amt, curr, str(hotel.get("provider_id") or accom_provider or "hotel")))
                elif hotel.get("price_per_night") is not None:
                    nightly = _validate_non_negative_amount(hotel["price_per_night"], "hotel.price_per_night")
                    curr = _normalize_currency(hotel.get("currency", user_currency), "hotel.currency")
                    quoted_accom.append(
                        (round(nightly * nights, 2), curr, str(hotel.get("provider_id") or accom_provider or "hotel"))
                    )

            if quoted_accom:
                amt, curr, pid = min(quoted_accom, key=lambda x: x[0])
                converted = self._convert_amount(
                    amt, curr, user_currency, rates_map, conversions_applied, seen_conversions
                )
                if converted is not None:
                    accom_amount = converted
                    accom_status = "quoted"
                    accom_provider = pid
                    accom_note = f"Quoted stay for {nights} night(s)"
                    add_ref(pid)
                else:
                    add_unconverted(curr, amt)
                    accom_status = "partially_quoted"
                    add_ref(pid)
                    missing_cost_categories.append("accommodation")
                    warnings.append(
                        f"Missing exchange rate for {curr} -> {user_currency}; accommodation price ({amt} {curr}) kept separate."
                    )
            else:
                missing_cost_categories.append("accommodation")
                if hotel_raw.get("accommodations"):
                    accom_note = "Hotel discovery only (Geoapify does not return room rates)."
                    warnings.append(
                        "Accommodation pricing is unavailable (hotel discovery provides property info only, not nightly rates)."
                    )
                else:
                    warnings.append("No accommodation pricing available.")
        elif state.get("include_hotel_recommendations") is not False:
            missing_cost_categories.append("accommodation")
            warnings.append("Accommodation research not available; hotel cost is unknown.")

        # ------------------------------------------------------------------
        # 3. Activities / Attractions expenses (only when explicitly priced)
        # ------------------------------------------------------------------
        activities_amount = 0.0
        activities_status = "unknown"
        activities_provider: Optional[str] = None
        activities_note = "No attraction ticket prices supplied."

        dest_raw = state.get("destination_research")
        if isinstance(dest_raw, Mapping):
            if dest_raw.get("search_status") in ("partial_failure", "failed"):
                has_partial_upstream_failure = True
            activities_provider = dest_raw.get("primary_provider")
            priced_activities = 0
            for attr in dest_raw.get("attractions") or []:
                if not isinstance(attr, Mapping):
                    continue
                raw_price = attr.get("ticket_price") if attr.get("ticket_price") is not None else attr.get("price")
                if raw_price is None:
                    continue
                unit_price = _validate_non_negative_amount(raw_price, "activity.price")
                curr = _normalize_currency(attr.get("currency", user_currency), "activity.currency")
                total_act = round(unit_price * travelers, 2)
                converted = self._convert_amount(
                    total_act, curr, user_currency, rates_map, conversions_applied, seen_conversions
                )
                if converted is not None:
                    activities_amount = round(activities_amount + converted, 2)
                    priced_activities += 1
                else:
                    add_unconverted(curr, total_act)
                    warnings.append(
                        f"Missing exchange rate for {curr} -> {user_currency}; activity cost ({total_act} {curr}) kept separate."
                    )
            if priced_activities > 0:
                activities_status = "quoted"
                activities_note = f"Ticket prices summed for {priced_activities} priced attraction(s) x {travelers} traveler(s)."
                add_ref(activities_provider)
            else:
                missing_cost_categories.append("activities")
                if dest_raw.get("attractions"):
                    warnings.append(
                        "Activity/attraction ticket prices are unavailable from Geoapify POI data."
                    )
        else:
            missing_cost_categories.append("activities")

        # ------------------------------------------------------------------
        # 4. Local travel & Other explicitly provided expenses
        # ------------------------------------------------------------------
        local_amount = 0.0
        local_status = "unknown"
        local_note = "No local transit fare rates provided."

        local_raw = state.get("local_travel_estimate")
        if isinstance(local_raw, Mapping) and local_raw.get("amount") is not None:
            amt = _validate_non_negative_amount(local_raw["amount"], "local_travel_estimate.amount")
            curr = _normalize_currency(local_raw.get("currency", user_currency), "local_travel.currency")
            converted = self._convert_amount(
                amt, curr, user_currency, rates_map, conversions_applied, seen_conversions
            )
            if converted is not None:
                local_amount = converted
                local_status = "estimated"
                local_note = str(local_raw.get("note") or "Explicitly provided local travel estimate.")
            else:
                add_unconverted(curr, amt)
                missing_cost_categories.append("local_travel")
                warnings.append(
                    f"Missing exchange rate for {curr} -> {user_currency}; local travel ({amt} {curr}) kept separate."
                )
        else:
            missing_cost_categories.append("local_travel")

        # Reference itinerary routed distance if available without inventing fare amounts
        itinerary_raw = state.get("itinerary_plan")
        total_routed_m = 0.0
        if isinstance(itinerary_raw, Mapping):
            if itinerary_raw.get("generation_status") in ("partial_failure", "failed"):
                has_partial_upstream_failure = True
            for day in itinerary_raw.get("days") or []:
                if not isinstance(day, Mapping):
                    continue
                for item in day.get("items") or []:
                    if isinstance(item, Mapping) and isinstance(
                        item.get("travel_distance_meters"), (int, float)
                    ):
                        total_routed_m += float(item["travel_distance_meters"])
        if total_routed_m > 0:
            notes.append(
                f"Itinerary includes {round(total_routed_m / 1000.0, 1)} km of routed local attraction travel."
            )

        other_amount = 0.0
        other_status = "unknown"
        other_note = "No additional expenses specified."
        additional_raw = state.get("additional_expenses")
        if additional_raw is not None:
            if not isinstance(additional_raw, list):
                raise ValueError("additional_expenses must be a list of expense items.")
            for idx, exp in enumerate(additional_raw):
                if not isinstance(exp, Mapping) or exp.get("amount") is None:
                    raise ValueError(f"additional_expenses[{idx}] must include a numeric 'amount'.")
                amt = _validate_non_negative_amount(exp["amount"], f"additional_expenses[{idx}].amount")
                curr = _normalize_currency(exp.get("currency", user_currency), "additional_expense.currency")
                converted = self._convert_amount(
                    amt, curr, user_currency, rates_map, conversions_applied, seen_conversions
                )
                if converted is not None:
                    other_amount = round(other_amount + converted, 2)
                    other_status = "estimated"
                    other_note = "Sum of explicitly provided additional expenses."
                else:
                    add_unconverted(curr, amt)
                    warnings.append(
                        f"Missing exchange rate for {curr} -> {user_currency}; additional expense ({amt} {curr}) kept separate."
                    )

        # ------------------------------------------------------------------
        # 5. Totals, percentages, per-person/daily metrics & honest budget fit
        # ------------------------------------------------------------------
        quoted_total = round(
            (transport_amount if transport_status == "quoted" else 0.0)
            + (accom_amount if accom_status == "quoted" else 0.0)
            + (activities_amount if activities_status == "quoted" else 0.0),
            2,
        )
        estimated_guidance_total = round(
            (local_amount if local_status == "estimated" else 0.0)
            + (other_amount if other_status == "estimated" else 0.0),
            2,
        )
        known_statuses = {transport_status, accom_status, activities_status, local_status, other_status}
        has_priced_category = bool(known_statuses & {"quoted", "estimated"})

        total_estimated: Optional[float] = (
            round(quoted_total + estimated_guidance_total, 2) if has_priced_category else None
        )

        def pct(part: float) -> Optional[float]:
            if total_estimated is None or total_estimated <= 0:
                return None
            return round((part / total_estimated) * 100.0, 1)

        categories = [
            BudgetCategoryItem(
                category="transport",
                estimated_amount=transport_amount,
                currency=user_currency,
                status=transport_status,
                percentage=pct(transport_amount),
                source_provider=transport_provider,
                notes=transport_note,
            ),
            BudgetCategoryItem(
                category="accommodation",
                estimated_amount=accom_amount,
                currency=user_currency,
                status=accom_status,
                percentage=pct(accom_amount),
                source_provider=accom_provider,
                notes=accom_note,
            ),
            BudgetCategoryItem(
                category="activities",
                estimated_amount=activities_amount,
                currency=user_currency,
                status=activities_status,
                percentage=pct(activities_amount),
                source_provider=activities_provider,
                notes=activities_note,
            ),
            BudgetCategoryItem(
                category="local_travel",
                estimated_amount=local_amount,
                currency=user_currency,
                status=local_status,
                percentage=pct(local_amount),
                notes=local_note,
            ),
            BudgetCategoryItem(
                category="other",
                estimated_amount=other_amount,
                currency=user_currency,
                status=other_status,
                percentage=pct(other_amount),
                notes=other_note,
            ),
        ]

        per_person_estimated = (
            round(total_estimated / travelers, 2) if total_estimated is not None else None
        )
        daily_estimated = (
            round(total_estimated / duration_days, 2) if total_estimated is not None else None
        )

        if user_budget is None:
            budget_delta: Optional[float] = None
            within_budget: Optional[bool] = None
            budget_fit_status: str = (
                "no_budget_set"
                if (has_priced_category and not missing_cost_categories and not unconverted_totals)
                else ("no_budget_set" if total_estimated is None else "incomplete_pricing")
            )
            notes.append(
                "No target budget was provided; category breakdown summarizes available quotes and unpriced areas."
            )
        elif total_estimated is None:
            budget_delta = None
            within_budget = None
            budget_fit_status = "incomplete_pricing"
            notes.append(
                "No convertible provider quotes were found; total estimated cost is omitted rather than shown as 0."
            )
        else:
            budget_delta = round(user_budget - total_estimated, 2)
            if total_estimated > user_budget:
                within_budget = False
                budget_fit_status = "over_budget"
            elif missing_cost_categories or unconverted_totals:
                # Insufficient pricing to conclude full trip fits inside target budget
                within_budget = None
                budget_fit_status = "incomplete_pricing"
            else:
                within_budget = True
                budget_fit_status = "within_budget"

        # ------------------------------------------------------------------
        # 6. Verifiable Optimization Recommendations (zero fabricated savings)
        # ------------------------------------------------------------------
        recommendations: List[OptimizationRecommendation] = []

        if len(convertible_transport_options) >= 2 and selected_transport is not None:
            sorted_opts = sorted(convertible_transport_options, key=lambda x: x[2])
            cheapest = sorted_opts[0]
            highest = sorted_opts[-1]
            diff = round(highest[2] - cheapest[2], 2)
            if diff > 0:
                recommendations.append(
                    OptimizationRecommendation(
                        category="transport",
                        title=f"Choose {cheapest[0].title()} via {cheapest[1]} over {highest[0].title()} via {highest[1]}",
                        description=(
                            f"Selecting the lowest quoted {cheapest[0]} option ({cheapest[2]} {user_currency}) "
                            f"saves {diff} {user_currency} compared to {highest[0]} ({highest[2]} {user_currency})."
                        ),
                        potential_savings=diff,
                        currency=user_currency,
                    )
                )

        if within_budget is False and total_estimated is not None and user_budget is not None:
            overrun = round(total_estimated - user_budget, 2)
            top_cat = max(categories, key=lambda c: c.estimated_amount)
            recommendations.append(
                OptimizationRecommendation(
                    category="budget",
                    title="Current quoted expenses exceed target budget",
                    description=(
                        f"Known expenses exceed your {user_budget} {user_currency} budget by "
                        f"{overrun} {user_currency}; largest category is '{top_cat.category}' "
                        f"({top_cat.estimated_amount} {user_currency})."
                    ),
                    potential_savings=None,
                    currency=user_currency,
                )
            )

        if total_routed_m > 25000:
            recommendations.append(
                OptimizationRecommendation(
                    category="itinerary",
                    title="Consolidate high-distance local travel days",
                    description=(
                        f"Routed local travel totals {round(total_routed_m / 1000.0, 1)} km across the itinerary; "
                        "clustering stops closer to your stay can reduce transit time and local transport costs."
                    ),
                    potential_savings=None,
                )
            )

        if "accommodation" in missing_cost_categories:
            subtotal_context = (
                f"in the {total_estimated} {user_currency} subtotal"
                if total_estimated is not None
                else "in current estimates because live hotel rates were unavailable"
            )
            recommendations.append(
                OptimizationRecommendation(
                    category="accommodation",
                    title="Reserve budget headroom for lodging",
                    description=(
                        f"Hotel pricing is not included {subtotal_context} "
                        f"for {nights} night(s); verify live property rates before booking."
                    ),
                    potential_savings=None,
                )
            )

        llm_guidance_obj, llm_ref, llm_warn = await self._generate_llm_guidance(
            destination=str(state.get("destination") or "") or None,
            currency=user_currency,
            travelers=travelers,
            duration_days=duration_days,
            user_budget=user_budget,
            quoted_total=quoted_total,
            estimated_guidance_total=estimated_guidance_total,
            missing_categories=missing_cost_categories,
            unconverted_totals=unconverted_totals,
        )
        llm_guidance_text: Optional[str] = None
        if llm_ref:
            add_ref(llm_ref)
        if llm_warn:
            warnings.append(llm_warn)
        if llm_guidance_obj is not None:
            llm_guidance_text = llm_guidance_obj.guidance_summary.strip()
            for tip in llm_guidance_obj.recommendations[:3]:
                recommendations.append(
                    OptimizationRecommendation(
                        category=tip.category,
                        title=tip.title.strip(),
                        description=tip.description.strip(),
                        potential_savings=None,
                    )
                )

        calculation_status = (
            "partial_failure"
            if (has_partial_upstream_failure or unconverted_totals)
            else "completed"
        )
        notes.append(
            "Verified provider quotes are kept separate from explicit estimates and unpriced 'unknown' categories."
        )

        budget_state = BudgetEstimateState(
            calculation_status=calculation_status,
            user_budget=user_budget,
            total_estimated=total_estimated,
            quoted_total=quoted_total,
            estimated_guidance_total=estimated_guidance_total,
            currency=user_currency,
            unconverted_totals=unconverted_totals,
            conversions_applied=conversions_applied,
            per_person_estimated=per_person_estimated,
            daily_estimated=daily_estimated,
            within_budget=within_budget,
            budget_delta=budget_delta,
            budget_fit_status=budget_fit_status,  # type: ignore[arg-type]
            categories=categories,
            missing_cost_categories=missing_cost_categories,
            recommendations=recommendations,
            llm_guidance=llm_guidance_text,
            source_references=source_references,
            calculated_at=calculated_at,
            notes=notes,
            warnings=warnings,
        )
        return {"budget_estimate": budget_state.model_dump(mode="json")}

