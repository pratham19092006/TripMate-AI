import re
from datetime import date, datetime, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional

import httpx

from app.agents.base import AgentExecutionError, BaseAgent
from app.graph.state import BusResearchState
from app.services.buses import get_bus_adapter
from app.services.buses.base import BaseBusAdapter
from app.services.buses.models import (
    BusCapability,
    BusOperatorInfo,
    IntercityBusSearchQuery,
    IntercityBusTrip,
    PublicTransitDepartureRecord,
    PublicTransitQuery,
    PublicTransitRouteRecord,
    PublicTransitStopRecord,
)
from app.services.providers import (
    ProviderCategory,
    ProviderError,
    ProviderRegistry,
    get_provider_registry,
)

_PAREN_CODE_RE = re.compile(r"\s*\([A-Za-z0-9]{2,5}\)\s*$")
_SECRET_QUERY_RE = re.compile(r"(api_key|apiKey|access_key|token)=([^&\s]+)", re.IGNORECASE)


def normalize_city_name(raw_location: str) -> str:
    """Strip trailing airport/station codes from location text for city-level bus lookup."""
    cleaned = " ".join(str(raw_location).strip().split())
    cleaned = _PAREN_CODE_RE.sub("", cleaned).strip()
    if len(cleaned) < 2:
        raise ValueError(f"Invalid city name '{raw_location}' for bus search.")
    return cleaned


def _sanitize_message(message: str) -> str:
    return _SECRET_QUERY_RE.sub(r"\1=[REDACTED]", message)


class BusResearchAgent(BaseAgent):
    """Operational Bus & Public Transit Research Agent."""

    agent_id = "bus_research_agent"
    display_name = "Bus Research Agent"
    description = (
        "Researches intercity bus services (via configured actor providers) and "
        "GTFS public transit routes/stops/operators via Transitland."
    )
    implemented = True
    required_state_fields = ("source", "destination", "departure_date", "travelers")
    output_state_fields = ("bus_research",)
    provider_categories = (ProviderCategory.BUSES, ProviderCategory.PUBLIC_TRANSPORT)

    def __init__(
        self,
        provider_registry: Optional[ProviderRegistry] = None,
        adapter_factory: Optional[Callable[..., BaseBusAdapter]] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        apify_actor_id: Optional[str] = None,
    ) -> None:
        self._provider_registry = provider_registry
        self._adapter_factory = adapter_factory or get_bus_adapter
        self._transport = transport
        self._apify_actor_id = apify_actor_id

    def should_skip(self, state: Mapping[str, Any]) -> Optional[str]:
        pref = str(state.get("transport_preference", "any")).lower()
        if pref not in ("any", "bus"):
            return f"Skipped because transport_preference is '{pref}'."
        return None

    async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
        origin = normalize_city_name(str(state["source"]))
        destination = normalize_city_name(str(state["destination"]))
        if origin.lower() == destination.lower():
            raise ValueError("Origin and destination cities must differ.")

        travel_date = date.fromisoformat(str(state["departure_date"]))
        travelers = int(state["travelers"])
        if travelers < 1:
            raise ValueError("Traveler count must be at least 1.")

        market = str(state.get("bus_market") or "in").strip().lower()
        actor_id = state.get("apify_bus_actor_id") or self._apify_actor_id
        searched_at = datetime.now(timezone.utc)

        registry = self._provider_registry or get_provider_registry()
        candidates = registry.get_fallback_candidates(ProviderCategory.BUSES)

        adapters: List[BaseBusAdapter] = []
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

        providers_queried: List[str] = []
        provider_errors: List[Dict[str, Any]] = []
        warnings: List[str] = []

        def mark_queried(pid: str) -> None:
            if pid not in providers_queried:
                providers_queried.append(pid)

        def record_err(pid: str, capability: BusCapability, exc: ProviderError) -> None:
            provider_errors.append(
                {
                    "provider_id": pid,
                    "capability": capability.value,
                    "category": exc.category.value,
                    "retryable": exc.retryable,
                    "message": _sanitize_message(str(exc)),
                }
            )
            warnings.append(
                f"Bus/transit provider '{pid}' failed during {capability.value} ({exc.category.value})."
            )

        if not adapters:
            failed_state = BusResearchState(
                search_status="failed",
                origin=origin,
                destination=destination,
                travel_date=travel_date.isoformat(),
                searched_at=searched_at,
                warnings=["No eligible bus or transit providers are configured in ProviderRegistry."],
                provider_errors=[
                    {
                        "provider_id": "bus_registry",
                        "category": "configuration",
                        "message": "No configured bus or transit providers available.",
                    }
                ],
            )
            raise AgentExecutionError(
                "No eligible bus or transit providers available in ProviderRegistry.",
                state_updates={"bus_research": failed_state.model_dump(mode="json")},
            )

        intercity_trips: List[IntercityBusTrip] = []
        transit_operators: List[BusOperatorInfo] = []
        transit_routes: List[PublicTransitRouteRecord] = []
        transit_stops: List[PublicTransitStopRecord] = []
        transit_departures: List[PublicTransitDepartureRecord] = []
        primary_provider: Optional[str] = None

        # Note explicitly if redBus is registered/eligible in registry without commercial capability
        for adapter in adapters:
            if adapter.provider.provider_id == "redbus" and not adapter.supports(
                BusCapability.INTERCITY_BUS_SEARCH
            ):
                warnings.append(
                    "Direct redBus SeatSeller integration is disabled (partner credentials and API documentation required)."
                )

        # 1. Commercial intercity bus search (strictly capability-gated; Apify requires actor_id)
        intercity_adapters = [
            a for a in adapters if a.supports(BusCapability.INTERCITY_BUS_SEARCH)
        ]
        for adapter in intercity_adapters:
            pid = adapter.provider.provider_id
            if pid == "apify" and not actor_id:
                warnings.append(
                    "Apify token is configured, but no verified bus scraper actor_id was provided; skipping Apify actor run."
                )
                continue

            mark_queried(pid)
            try:
                trips = await adapter.search_intercity_buses(
                    IntercityBusSearchQuery(
                        origin=origin,
                        destination=destination,
                        travel_date=travel_date,
                        market=market,
                        actor_id=actor_id if pid == "apify" else None,
                    )
                )
            except ProviderError as exc:
                record_err(pid, BusCapability.INTERCITY_BUS_SEARCH, exc)
                continue

            if trips:
                intercity_trips = trips
                primary_provider = pid
                break
            warnings.append(
                f"Intercity bus provider '{pid}' returned 0 trips for {origin}->{destination}."
            )

        # 2. Public transit GTFS lookup (strictly separate from commercial intercity ticketing)
        transit_adapters = [
            a for a in adapters if a.supports(BusCapability.PUBLIC_TRANSIT_GTFS)
        ]
        dest_lat = state.get("destination_lat")
        dest_lon = state.get("destination_lon")

        for adapter in transit_adapters:
            pid = adapter.provider.provider_id
            mark_queried(pid)
            try:
                operators = await adapter.search_operators(name_query=destination, limit=10)
                transit_operators.extend(operators)

                if isinstance(dest_lat, (int, float)) and isinstance(dest_lon, (int, float)):
                    tq = PublicTransitQuery(
                        latitude=float(dest_lat),
                        longitude=float(dest_lon),
                        route_type=3,
                        limit=15,
                    )
                    routes = await adapter.search_public_transit_routes(tq)
                    stops = await adapter.search_public_transit_stops(tq)
                    transit_routes.extend(routes)
                    transit_stops.extend(stops)

                    if stops and stops[0].onestop_id:
                        deps = await adapter.get_stop_departures(
                            PublicTransitQuery(stop_key=stops[0].onestop_id, limit=10)
                        )
                        transit_departures.extend(deps)
                else:
                    warnings.append(
                        "Destination coordinates not yet populated; queried Transitland operators by city without spatial GTFS stop radius."
                    )

                if primary_provider is None and (
                    operators or transit_routes or transit_stops
                ):
                    primary_provider = pid
                break
            except ProviderError as exc:
                record_err(pid, BusCapability.PUBLIC_TRANSIT_GTFS, exc)

        has_any_data = bool(
            intercity_trips or transit_operators or transit_routes or transit_stops
        )

        if not has_any_data and provider_errors:
            failed_state = BusResearchState(
                search_status="failed",
                origin=origin,
                destination=destination,
                travel_date=travel_date.isoformat(),
                searched_at=searched_at,
                providers_queried=providers_queried,
                warnings=warnings,
                provider_errors=provider_errors,
            )
            raise AgentExecutionError(
                "All attempted bus and transit providers failed.",
                state_updates={"bus_research": failed_state.model_dump(mode="json")},
            )

        if not has_any_data:
            search_status = "no_results"
        elif provider_errors:
            search_status = "partial_failure"
        else:
            search_status = "completed"

        research_state = BusResearchState(
            search_status=search_status,
            origin=origin,
            destination=destination,
            travel_date=travel_date.isoformat(),
            searched_at=searched_at,
            primary_provider=primary_provider,
            intercity_trips=intercity_trips,
            transit_operators=transit_operators,
            transit_routes=transit_routes,
            transit_stops=transit_stops,
            transit_departures=transit_departures,
            providers_queried=providers_queried,
            warnings=warnings,
            provider_errors=provider_errors,
        )
        return {"bus_research": research_state.model_dump(mode="json")}

