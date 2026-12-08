import re
from datetime import date, datetime, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional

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

_PAREN_IATA_RE = re.compile(r"\(([A-Za-z]{3})\)")
_TRAILING_IATA_RE = re.compile(r"(?:^|[\s,\-/])([A-Za-z]{3})$")
_SECRET_QUERY_RE = re.compile(r"(api_key|access_key|apiKey|token)=([^&\s]+)", re.IGNORECASE)

_CITY_TO_IATA: Dict[str, str] = {
    "delhi": "DEL",
    "new delhi": "DEL",
    "mumbai": "BOM",
    "bombay": "BOM",
    "goa": "GOI",
    "bengaluru": "BLR",
    "bangalore": "BLR",
    "chennai": "MAA",
    "kolkata": "CCU",
    "hyderabad": "HYD",
    "jaipur": "JAI",
    "kochi": "COK",
    "cochin": "COK",
    "pune": "PNQ",
    "ahmedabad": "AMD",
    "varanasi": "VNS",
    "udaipur": "UDR",
    "amritsar": "ATQ",
    "lucknow": "LKO",
    "srinagar": "SXR",
    "london": "LHR",
    "new york": "JFK",
    "dubai": "DXB",
    "singapore": "SIN",
    "paris": "CDG",
    "bangkok": "BKK",
    "tokyo": "HND",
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

    trailing_match = _TRAILING_IATA_RE.search(cleaned)
    if trailing_match and trailing_match.group(1).lower() not in {"via", "and", "the"}:
        token = trailing_match.group(1).upper()
        if cleaned.isupper() or len(cleaned) <= 7:
            return token

    raise ValueError(
        f"Could not resolve a 3-letter IATA airport code from '{cleaned}'. "
        "Include an airport code such as 'Delhi (DEL)'."
    )


def _sanitize_message(message: str) -> str:
    return _SECRET_QUERY_RE.sub(r"\1=[REDACTED]", message)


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
        origin_iata = resolve_iata_code(str(state["source"]))
        destination_iata = resolve_iata_code(str(state["destination"]))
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
        schedules: List[FlightScheduleRecord] = []
        providers_queried: List[str] = []
        provider_errors: List[Dict[str, Any]] = []
        primary_provider: Optional[str] = None

        offer_query = FlightOfferQuery(
            origin_iata=origin_iata,
            destination_iata=destination_iata,
            departure_date=departure_dt,
            return_date=return_dt,
            adults=adults,
            currency=currency,
        )

        # 1. Commercial flight offer search with controlled fallback
        for adapter in offer_adapters:
            pid = adapter.provider.provider_id
            providers_queried.append(pid)
            try:
                found_offers = await adapter.search_offers(offer_query)
            except ProviderError as exc:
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

            if found_offers:
                offers = found_offers
                primary_provider = pid
                break
            warnings.append(f"Flight offer provider '{pid}' returned 0 offers.")

        # 2. Schedule-only fallback only when commercial offer providers returned nothing
        if not offers and schedule_adapters:
            sched_query = FlightScheduleQuery(
                origin_iata=origin_iata,
                destination_iata=destination_iata,
                departure_date=departure_dt,
            )
            for adapter in schedule_adapters:
                pid = adapter.provider.provider_id
                providers_queried.append(pid)
                try:
                    found_schedules = await adapter.search_schedules(sched_query)
                except ProviderError as exc:
                    safe_msg = _sanitize_message(str(exc))
                    provider_errors.append(
                        {
                            "provider_id": pid,
                            "capability": FlightCapability.FLIGHT_SCHEDULES.value,
                            "category": exc.category.value,
                            "retryable": exc.retryable,
                            "message": safe_msg,
                        }
                    )
                    warnings.append(
                        f"Schedule fallback provider '{pid}' failed ({exc.category.value})."
                    )
                    continue

                if found_schedules:
                    schedules = found_schedules
                    primary_provider = pid
                    warnings.append(
                        "No priced commercial flight offers were available; returned non-priced flight schedules as fallback."
                    )
                    break
                warnings.append(f"Schedule provider '{pid}' returned 0 schedules.")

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

        if not offers and not schedules and provider_errors:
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

        if offers:
            search_status = "partial_failure" if provider_errors else "completed"
        elif schedules:
            search_status = "partial_failure" if provider_errors else "no_results"
        else:
            search_status = "no_results"

        research_state = FlightResearchState(
            search_status=search_status,
            trip_type=trip_type,
            origin_iata=origin_iata,
            destination_iata=destination_iata,
            searched_at=searched_at,
            primary_provider=primary_provider,
            offers=offers,
            schedules=schedules,
            providers_queried=providers_queried,
            warnings=warnings,
            provider_errors=provider_errors,
        )
        return {"flight_research": research_state.model_dump(mode="json")}
