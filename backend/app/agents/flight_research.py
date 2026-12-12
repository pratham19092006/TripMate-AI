import asyncio
import logging
import re
from datetime import date, datetime, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

import httpx

from app.agents.base import AgentExecutionError, BaseAgent
from app.graph.state import FlightResearchState
from app.services.flights import get_flight_adapter
from app.services.flights.base import BaseFlightAdapter
from app.services.flights.models import (
    FlightCapability,
    FlightOffer,
    FlightOfferQuery,
    FlightScheduleQuery,
    FlightScheduleRecord,
)
from app.services.providers import (
    ProviderCategory,
    ProviderError,
    ProviderRegistry,
    get_provider_registry,
)

logger = logging.getLogger(__name__)

_PAREN_IATA_RE = re.compile(r"\(([A-Za-z]{3})\)")
_TRAILING_IATA_RE = re.compile(r"(?:^|[\s,\-/])([A-Za-z]{3})$")
_SECRET_QUERY_RE = re.compile(r"(api_key|access_key|apiKey|token)=([^&\s]+)", re.IGNORECASE)

_CITY_TO_IATA: Dict[str, str] = {
    # India — major hubs & popular destinations (nearest commercial airport)
    "delhi": "DEL",
    "new delhi": "DEL",
    "ncr": "DEL",
    "gurgaon": "DEL",
    "gurugram": "DEL",
    "noida": "DEL",
    "mumbai": "BOM",
    "bombay": "BOM",
    "goa": "GOI",
    "panaji": "GOI",
    "north goa": "GOX",
    "south goa": "GOI",
    "bengaluru": "BLR",
    "bangalore": "BLR",
    "chennai": "MAA",
    "madras": "MAA",
    "kolkata": "CCU",
    "calcutta": "CCU",
    "hyderabad": "HYD",
    "jaipur": "JAI",
    "kochi": "COK",
    "cochin": "COK",
    "alleppey": "COK",
    "alappuzha": "COK",
    "munnar": "COK",
    "pune": "PNQ",
    "ahmedabad": "AMD",
    "varanasi": "VNS",
    "banaras": "VNS",
    "udaipur": "UDR",
    "amritsar": "ATQ",
    "lucknow": "LKO",
    "srinagar": "SXR",
    "kashmir": "SXR",
    "gulmarg": "SXR",
    "pahalgam": "SXR",
    "leh": "IXL",
    "ladakh": "IXL",
    "manali": "KUU",
    "kullu": "KUU",
    "kasol": "KUU",
    "shimla": "SLV",
    "dharamshala": "DHM",
    "mcleodganj": "DHM",
    "rishikesh": "DED",
    "haridwar": "DED",
    "dehradun": "DED",
    "mussoorie": "DED",
    "nainital": "PGZ",
    "chandigarh": "IXC",
    "agra": "AGR",
    "jodhpur": "JDH",
    "jaisalmer": "JSA",
    "bikaner": "BKB",
    "ooty": "CJB",
    "coimbatore": "CJB",
    "kodaikanal": "IXM",
    "madurai": "IXM",
    "mysuru": "MYQ",
    "mysore": "MYQ",
    "coorg": "MYQ",
    "darjeeling": "IXB",
    "gangtok": "IXB",
    "sikkim": "IXB",
    "bagdogra": "IXB",
    "guwahati": "GAU",
    "shillong": "SHL",
    "bhubaneswar": "BBI",
    "puri": "BBI",
    "visakhapatnam": "VTZ",
    "vizag": "VTZ",
    "tirupati": "TIR",
    "thiruvananthapuram": "TRV",
    "trivandrum": "TRV",
    "kovalam": "TRV",
    "varkala": "TRV",
    "bhopal": "BHO",
    "indore": "IDR",
    "nagpur": "NAG",
    "patna": "PAT",
    "ranchi": "IXR",
    "port blair": "IXZ",
    "andaman": "IXZ",
    # International — cities & countries (mapped to primary gateway airport)
    "canada": "YYZ",
    "toronto": "YYZ",
    "vancouver": "YVR",
    "montreal": "YUL",
    "calgary": "YYC",
    "ottawa": "YOW",
    "edmonton": "YEG",
    "usa": "JFK",
    "united states": "JFK",
    "america": "JFK",
    "new york": "JFK",
    "los angeles": "LAX",
    "san francisco": "SFO",
    "chicago": "ORD",
    "miami": "MIA",
    "boston": "BOS",
    "seattle": "SEA",
    "las vegas": "LAS",
    "uk": "LHR",
    "united kingdom": "LHR",
    "england": "LHR",
    "london": "LHR",
    "manchester": "MAN",
    "edinburgh": "EDI",
    "uae": "DXB",
    "dubai": "DXB",
    "abu dhabi": "AUH",
    "singapore": "SIN",
    "thailand": "BKK",
    "bangkok": "BKK",
    "phuket": "HKT",
    "krabi": "KBV",
    "indonesia": "DPS",
    "bali": "DPS",
    "denpasar": "DPS",
    "jakarta": "CGK",
    "japan": "HND",
    "tokyo": "HND",
    "kyoto": "KIX",
    "osaka": "KIX",
    "france": "CDG",
    "paris": "CDG",
    "nice": "NCE",
    "germany": "FRA",
    "frankfurt": "FRA",
    "munich": "MUC",
    "berlin": "BER",
    "italy": "FCO",
    "rome": "FCO",
    "milan": "MXP",
    "venice": "VCE",
    "spain": "MAD",
    "madrid": "MAD",
    "barcelona": "BCN",
    "portugal": "LIS",
    "lisbon": "LIS",
    "switzerland": "ZRH",
    "zurich": "ZRH",
    "geneva": "GVA",
    "netherlands": "AMS",
    "amsterdam": "AMS",
    "australia": "SYD",
    "sydney": "SYD",
    "melbourne": "MEL",
    "maldives": "MLE",
    "male": "MLE",
    "nepal": "KTM",
    "kathmandu": "KTM",
    "pokhara": "PKR",
    "sri lanka": "CMB",
    "colombo": "CMB",
    "vietnam": "HAN",
    "hanoi": "HAN",
    "ho chi minh": "SGN",
    "turkey": "IST",
    "istanbul": "IST",
    "south korea": "ICN",
    "seoul": "ICN",
    "malaysia": "KUL",
    "kuala lumpur": "KUL",
    "hong kong": "HKG",
    "egypt": "CAI",
    "cairo": "CAI",
    "greece": "ATH",
    "athens": "ATH",
    "santorini": "JTR",
    "new zealand": "AKL",
    "auckland": "AKL",
}


def resolve_iata_code(raw_location: str) -> str:
    """Extract or resolve a 3-letter IATA airport code from a user location string."""
    cleaned = " ".join(str(raw_location).strip().split())
    if not cleaned:
        raise ValueError("Location cannot be empty.")

    city_key = cleaned.lower()
    if city_key in _CITY_TO_IATA:
        return _CITY_TO_IATA[city_key]

    if len(cleaned) == 3 and cleaned.isalpha():
        return cleaned.upper()

    paren_match = _PAREN_IATA_RE.search(cleaned)
    if paren_match:
        return paren_match.group(1).upper()

    # Check comma-separated parts (e.g., "Toronto, Canada" -> "toronto", then "canada")
    for part in [p.strip().lower() for p in cleaned.split(",") if p.strip()]:
        if part in _CITY_TO_IATA:
            return _CITY_TO_IATA[part]

    trailing_match = _TRAILING_IATA_RE.search(cleaned)
    if trailing_match and trailing_match.group(1).lower() not in {"via", "and", "the"}:
        token = trailing_match.group(1).upper()
        if cleaned.isupper() or len(cleaned) <= 7:
            return token

    raise ValueError(
        f"Could not resolve a 3-letter IATA airport code from '{cleaned}'. "
        "Include an airport code such as 'Delhi (DEL)'."
    )


async def resolve_iata_code_async(raw_location: str) -> str:
    """Resolve IATA code synchronously first, falling back to LLM lookup for unknown places."""
    try:
        return resolve_iata_code(raw_location)
    except ValueError:
        from app.services.llm import LLMGateway

        cleaned = " ".join(str(raw_location).strip().split())
        if not cleaned:
            raise

        def _parse_iata(raw_text: str) -> str:
            import json as _json

            text = raw_text.strip()
            if text.startswith("```"):
                text = text.strip("`")
                if text.lower().startswith("json"):
                    text = text[4:].strip()
            try:
                data = _json.loads(text)
                code = str(data.get("iata") or data.get("code") or "").strip().upper()
            except Exception:
                code = text.strip().upper()[:3]
            if len(code) == 3 and code.isalpha():
                return code
            raise ValueError(f"Invalid IATA code '{code}'")

        try:
            code, _ = await LLMGateway().complete_structured_json(
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "Given a city, region, or country name, return the 3-letter IATA code "
                            'of its primary commercial airport as JSON: {"iata": "XXX"}.'
                        ),
                    },
                    {"role": "user", "content": cleaned},
                ],
                parse_and_validate_fn=_parse_iata,
                temperature=0.0,
                max_tokens=40,
            )
            _CITY_TO_IATA[cleaned.lower()] = code
            return code
        except Exception as exc:
            raise ValueError(
                f"Could not resolve a 3-letter IATA airport code from '{cleaned}'."
            ) from exc


def _sanitize_message(message: str) -> str:
    return _SECRET_QUERY_RE.sub(r"\1=[REDACTED]", message)


def _deduplicate_offers(offers: List[FlightOffer]) -> List[FlightOffer]:
    """Deduplicate normalized flight offers across providers, keeping cheapest valid fare."""
    by_key: Dict[Tuple[Any, ...], FlightOffer] = {}
    ordered_keys: List[Tuple[Any, ...]] = []
    for offer in offers:
        seg_key = tuple(
            (
                str(s.flight_number or s.carrier_code or s.carrier_name or "").strip().upper(),
                str(s.origin_iata or "").strip().upper(),
                str(s.destination_iata or "").strip().upper(),
                str(s.departure_time or "")[:16],
            )
            for s in (offer.segments or [])
        )
        key = seg_key or (offer.provider_id, offer.offer_id, offer.total_price)
        existing = by_key.get(key)
        if existing is None:
            by_key[key] = offer
            ordered_keys.append(key)
        elif offer.total_price > 0 and (existing.total_price <= 0 or offer.total_price < existing.total_price):
            by_key[key] = offer
    return [by_key[k] for k in ordered_keys]


def _deduplicate_schedules(schedules: List[FlightScheduleRecord]) -> List[FlightScheduleRecord]:
    """Deduplicate non-priced flight schedules across OAG/Aviationstack providers."""
    seen: set[Tuple[Any, ...]] = set()
    deduped: List[FlightScheduleRecord] = []
    for sched in schedules:
        key = (
            str(sched.flight_number or "").strip().upper(),
            str(sched.origin_iata or "").strip().upper(),
            str(sched.destination_iata or "").strip().upper(),
            str(sched.scheduled_departure or sched.departure_time or "")[:16],
        )
        if key in seen and sched.flight_number:
            continue
        seen.add(key)
        deduped.append(sched)
    return deduped


class FlightResearchAgent(BaseAgent):
    """Operational Flight Research Agent with capability-aware provider selection & fallback."""

    agent_id = "flight_research_agent"
    display_name = "Flight Research Agent"
    description = (
        "Searches commercial flight offers (and schedule fallback when needed) "
        "using capability-aware provider selection."
    )
    implemented = True
    required_state_fields = ("source", "destination", "departure_date", "travelers", "currency")
    output_state_fields = ("flight_research",)
    provider_categories = (ProviderCategory.FLIGHTS,)

    def __init__(
        self,
        provider_registry: Optional[ProviderRegistry] = None,
        adapter_factory: Optional[Callable[..., BaseFlightAdapter]] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self._provider_registry = provider_registry
        self._adapter_factory = adapter_factory or get_flight_adapter
        self._transport = transport

    def should_skip(self, state: Mapping[str, Any]) -> Optional[str]:
        pref = str(state.get("transport_preference", "any")).lower()
        if pref not in ("any", "flight"):
            return f"Skipped because transport_preference is '{pref}'."
        return None

    async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
        origin_iata = await resolve_iata_code_async(str(state["source"]))
        destination_iata = await resolve_iata_code_async(str(state["destination"]))
        if origin_iata == destination_iata:
            raise ValueError("Origin and destination airport codes must differ.")

        departure_dt = date.fromisoformat(str(state["departure_date"]))
        raw_return = state.get("return_date")
        return_dt = date.fromisoformat(str(raw_return)) if raw_return else None
        if return_dt is not None and return_dt < departure_dt:
            raise ValueError("Return date must not precede departure date.")

        travelers = int(state["travelers"])
        if travelers < 1:
            raise ValueError("Traveler count must be at least 1.")

        currency = str(state["currency"]).strip().upper()
        if len(currency) != 3 or not currency.isalpha():
            raise ValueError(f"Invalid 3-letter currency code '{currency}'.")

        warnings: List[str] = []
        adults = travelers
        if travelers > 9:
            adults = 9
            warnings.append(
                "Commercial flight APIs limit single offer queries to 9 adults; queried for 9 travelers."
            )

        trip_type = "round_trip" if return_dt is not None else "one_way"
        searched_at = datetime.now(timezone.utc)

        registry = self._provider_registry or get_provider_registry()
        candidates = registry.get_fallback_candidates(ProviderCategory.FLIGHTS)

        adapters: List[BaseFlightAdapter] = []
        for provider in candidates:
            try:
                adapters.append(
                    self._adapter_factory(
                        provider.provider_id,
                        registry=registry,
                        transport=self._transport,
                    )
                )
            except ProviderError:
                continue

        # Strict capability filtering: never send commercial fare queries to schedule/tracking APIs
        offer_adapters = [a for a in adapters if a.supports(FlightCapability.COMMERCIAL_OFFERS)]
        schedule_adapters = [a for a in adapters if a.supports(FlightCapability.FLIGHT_SCHEDULES)]

        offers: List[FlightOffer] = []
        return_offers: List[FlightOffer] = []
        schedules: List[FlightScheduleRecord] = []
        return_schedules: List[FlightScheduleRecord] = []
        providers_queried: List[str] = []
        provider_errors: List[Dict[str, Any]] = []
        primary_provider: Optional[str] = None
        failed_offer_pids: set[str] = set()

        def mark_queried(pid: str) -> None:
            if pid not in providers_queried:
                providers_queried.append(pid)

        async def _search_leg_offers(
            leg_query: FlightOfferQuery,
            *,
            preferred_pid: Optional[str] = None,
            skip_pids: Optional[set[str]] = None,
            record_errors: bool = True,
        ) -> Tuple[List[FlightOffer], Optional[str]]:
            ordered = offer_adapters
            if preferred_pid:
                ordered = [a for a in offer_adapters if a.provider.provider_id == preferred_pid] + [
                    a for a in offer_adapters if a.provider.provider_id != preferred_pid
                ]
            for adapter in ordered:
                pid = adapter.provider.provider_id
                if skip_pids and pid in skip_pids:
                    continue
                mark_queried(pid)
                try:
                    found_offers = await adapter.search_offers(leg_query)
                except ProviderError as exc:
                    failed_offer_pids.add(pid)
                    if record_errors:
                        safe_msg = _sanitize_message(str(exc))
                        provider_errors.append(
                            {
                                "provider_id": pid,
                                "capability": FlightCapability.COMMERCIAL_OFFERS.value,
                                "category": exc.category.value,
                                "retryable": exc.retryable,
                                "message": safe_msg,
                            }
                        )
                    warnings.append(
                        f"Flight offer provider '{pid}' failed ({exc.category.value}); checking fallback."
                    )
                    continue

                priced_only = [
                    o for o in found_offers if o.total_price is not None and o.total_price > 0
                ]
                if priced_only:
                    sorted_offers = sorted(
                        _deduplicate_offers(priced_only),
                        key=lambda o: o.total_price if o.total_price is not None else float("inf"),
                    )
                    return sorted_offers, pid
                warnings.append(f"Flight offer provider '{pid}' returned 0 priced offers.")
            return [], None

        async def _search_leg_schedules_parallel(
            sched_query: FlightScheduleQuery,
        ) -> Tuple[List[FlightScheduleRecord], Optional[str]]:
            if not schedule_adapters:
                return [], None
            for adapter in schedule_adapters:
                mark_queried(adapter.provider.provider_id)

            raw_results = await asyncio.gather(
                *(adapter.search_schedules(sched_query) for adapter in schedule_adapters),
                return_exceptions=True,
            )
            combined: List[FlightScheduleRecord] = []
            sched_primary: Optional[str] = None
            sched_errors: List[Dict[str, Any]] = []
            for adapter, result in zip(schedule_adapters, raw_results):
                pid = adapter.provider.provider_id
                if isinstance(result, ProviderError):
                    safe_msg = _sanitize_message(str(result))
                    sched_errors.append(
                        {
                            "provider_id": pid,
                            "capability": FlightCapability.FLIGHT_SCHEDULES.value,
                            "category": result.category.value,
                            "retryable": result.retryable,
                            "message": safe_msg,
                        }
                    )
                    warnings.append(
                        f"Schedule fallback provider '{pid}' failed ({result.category.value})."
                    )
                    continue
                if isinstance(result, Exception):
                    warnings.append(f"Schedule fallback provider '{pid}' failed unexpectedly.")
                    continue
                if result:
                    if sched_primary is None:
                        sched_primary = pid
                    combined.extend(result)
                else:
                    warnings.append(f"Schedule provider '{pid}' returned 0 schedules.")
            if not combined:
                provider_errors.extend(sched_errors)
            return _deduplicate_schedules(combined), sched_primary

        # 1. Outbound commercial flight offers (one-way type=2)
        cabin_class = str(state.get("cabin_class") or "ECONOMY").strip() or "ECONOMY"
        outbound_query = FlightOfferQuery(
            origin_iata=origin_iata,
            destination_iata=destination_iata,
            departure_date=departure_dt,
            return_date=None,
            adults=adults,
            currency=currency,
            cabin_class=cabin_class,
        )
        offers, primary_provider = await _search_leg_offers(outbound_query)

        # 1b. Return commercial flight offers run independently (one-way type=2) after a short delay
        return_primary: Optional[str] = None
        if return_dt is not None and offer_adapters:
            await asyncio.sleep(0.15)
            return_query = FlightOfferQuery(
                origin_iata=destination_iata,
                destination_iata=origin_iata,
                departure_date=return_dt,
                return_date=None,
                adults=adults,
                currency=currency,
                cabin_class=cabin_class,
            )
            return_offers, return_primary = await _search_leg_offers(
                return_query,
                preferred_pid=primary_provider,
                record_errors=not bool(offers),
            )
            if primary_provider is None and return_primary is not None:
                primary_provider = return_primary
            if len(return_offers) < len(offers):
                logger.info(
                    "Return leg %s->%s (%s) returned fewer priced options (%d) than outbound %s->%s (%d); return_provider=%s warnings=%s",
                    destination_iata,
                    origin_iata,
                    return_dt.isoformat(),
                    len(return_offers),
                    origin_iata,
                    destination_iata,
                    len(offers),
                    return_primary,
                    warnings[-3:] if warnings else [],
                )

        # 2. Schedule-only fallback in parallel independently per leg when offers are absent
        sched_tasks = []
        sched_targets: List[str] = []
        if not offers and schedule_adapters:
            sched_targets.append("outbound")
            sched_tasks.append(
                _search_leg_schedules_parallel(
                    FlightScheduleQuery(
                        origin_iata=origin_iata,
                        destination_iata=destination_iata,
                        departure_date=departure_dt,
                    )
                )
            )
        if return_dt is not None and not return_offers and schedule_adapters:
            sched_targets.append("return")
            sched_tasks.append(
                _search_leg_schedules_parallel(
                    FlightScheduleQuery(
                        origin_iata=destination_iata,
                        destination_iata=origin_iata,
                        departure_date=return_dt,
                    )
                )
            )
        if sched_tasks:
            sched_results = await asyncio.gather(*sched_tasks)
            for leg_tag, (found_scheds, sched_pid) in zip(sched_targets, sched_results):
                if leg_tag == "outbound" and found_scheds:
                    schedules = found_scheds
                    if primary_provider is None:
                        primary_provider = sched_pid
                    warnings.append(
                        "No priced outbound flight offers were available; returned non-priced flight schedules as fallback."
                    )
                elif leg_tag == "return" and found_scheds:
                    return_schedules = found_scheds
                    if primary_provider is None:
                        primary_provider = sched_pid
                    warnings.append(
                        "No priced return flight offers were available; returned non-priced return schedules as fallback."
                    )

        # Determine final search_status without fabricating results
        if not offer_adapters and not schedule_adapters:
            failed_state = FlightResearchState(
                search_status="failed",
                trip_type=trip_type,
                origin_iata=origin_iata,
                destination_iata=destination_iata,
                searched_at=searched_at,
                warnings=["No eligible flight offer or schedule providers are configured."],
                provider_errors=[
                    {
                        "provider_id": "flight_registry",
                        "category": "configuration",
                        "message": "No configured flight providers available for search.",
                    }
                ],
            )
            raise AgentExecutionError(
                "No eligible flight providers available in ProviderRegistry.",
                state_updates={"flight_research": failed_state.model_dump(mode="json")},
            )

        has_any_schedules = bool(schedules or return_schedules)
        has_any_offers = bool(offers or return_offers)
        if not has_any_offers and not has_any_schedules and provider_errors:
            failed_state = FlightResearchState(
                search_status="failed",
                trip_type=trip_type,
                origin_iata=origin_iata,
                destination_iata=destination_iata,
                searched_at=searched_at,
                providers_queried=providers_queried,
                warnings=warnings,
                provider_errors=provider_errors,
            )
            raise AgentExecutionError(
                "All attempted flight providers failed to return results.",
                state_updates={"flight_research": failed_state.model_dump(mode="json")},
            )

        if has_any_offers:
            search_status = "partial_failure" if provider_errors else "completed"
        elif has_any_schedules:
            search_status = "partial_failure" if provider_errors else "no_results"
        else:
            search_status = "no_results"

        research_state = FlightResearchState(
            search_status=search_status,
            trip_type=trip_type,
            origin_iata=origin_iata,
            destination_iata=destination_iata,
            return_date=return_dt.isoformat() if return_dt else None,
            searched_at=searched_at,
            primary_provider=primary_provider,
            offers=offers,
            return_offers=return_offers,
            schedules=schedules,
            return_schedules=return_schedules,
            providers_queried=providers_queried,
            warnings=warnings,
            provider_errors=provider_errors,
        )
        return {"flight_research": research_state.model_dump(mode="json")}
