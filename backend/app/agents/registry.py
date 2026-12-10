from functools import lru_cache
import logging
from typing import Any, Dict, List, Mapping, Optional

from app.agents.base import BaseAgent
from app.agents.budget_optimization import BudgetOptimizationAgent
from app.agents.bus_research import BusResearchAgent
from app.agents.destination_activities import DestinationActivitiesAgent
from app.agents.final_response import FinalResponseAgent
from app.agents.flight_research import FlightResearchAgent
from app.agents.hotel_research import HotelResearchAgent
from app.agents.itinerary import ItineraryAgent
from app.agents.models import (
    AgentCapabilityMetadata,
    AgentExecutionRecord,
    AgentStatus,
)
from app.agents.train_research import TrainResearchAgent
from app.agents.validation_consistency import ValidationConsistencyAgent
from app.services.providers import ProviderCategory, get_provider_registry
from app.services.routing import BaseRoutingAdapter, get_routing_adapter
from app.services.weather import BaseWeatherAdapter, get_weather_adapter

logger = logging.getLogger(__name__)


class AgentNotFoundError(KeyError):
    """Raised when querying an unregistered agent identifier."""


class AgentRegistry:
    """Centralized registry of TripMate AI workflow agents."""

    def __init__(self) -> None:
        self._agents: Dict[str, BaseAgent] = {}

    def register(self, agent: BaseAgent) -> None:
        """Register or replace an agent by agent_id."""
        self._agents[agent.agent_id] = agent

    def get(self, agent_id: str) -> BaseAgent:
        """Retrieve a registered agent by ID or raise AgentNotFoundError."""
        agent = self._agents.get(agent_id)
        if agent is None:
            raise AgentNotFoundError(f"Agent '{agent_id}' is not registered.")
        return agent

    def list_all(self) -> List[BaseAgent]:
        """Return all registered agents in registration order."""
        return list(self._agents.values())

    def list_metadata(self) -> List[AgentCapabilityMetadata]:
        """Return capability metadata for every registered agent."""
        return [agent.to_metadata() for agent in self._agents.values()]

    def build_initial_execution_records(
        self, state: Mapping[str, Any]
    ) -> Dict[str, Dict[str, Any]]:
        """Create initial pending/skipped AgentExecutionRecord dicts for a TripState."""
        records: Dict[str, Dict[str, Any]] = {}
        for agent in self._agents.values():
            skip_reason = agent.should_skip(state)
            status = AgentStatus.SKIPPED if skip_reason is not None else AgentStatus.PENDING
            rec = AgentExecutionRecord(
                agent_id=agent.agent_id,
                display_name=agent.display_name,
                status=status,
                implemented=agent.implemented,
                message=skip_reason,
            )
            records[agent.agent_id] = rec.model_dump(mode="json")
        return records


def _create_default_weather_adapter() -> Optional[BaseWeatherAdapter]:
    try:
        return get_weather_adapter("open_meteo")
    except Exception as exc:
        logger.warning("Could not initialize default Open-Meteo weather adapter: %s", type(exc).__name__)
        return None


def _create_default_routing_adapter() -> Optional[BaseRoutingAdapter]:
    try:
        reg = get_provider_registry()
        for candidate in reg.get_fallback_candidates(ProviderCategory.MAPS_AND_ROUTING):
            try:
                return get_routing_adapter(candidate.provider_id, registry=reg)
            except Exception:
                continue
    except Exception as exc:
        logger.warning("Could not initialize default routing adapter: %s", type(exc).__name__)
    return None


def _create_default_llm_gateway() -> Any:
    try:
        from app.services.llm.gateway import LLMGateway

        return LLMGateway()
    except Exception as exc:
        logger.warning("Could not initialize default LLMGateway: %s", type(exc).__name__)
        return None


def create_default_agent_registry() -> AgentRegistry:
    """Create the default registry populated with TripMate AI agents and default adapters."""
    llm_gateway = _create_default_llm_gateway()
    weather_adapter = _create_default_weather_adapter()
    routing_adapter = _create_default_routing_adapter()

    registry = AgentRegistry()
    for agent in (
        FlightResearchAgent(),
        TrainResearchAgent(),
        BusResearchAgent(),
        HotelResearchAgent(),
        DestinationActivitiesAgent(),
        ItineraryAgent(
            routing_adapter=routing_adapter,
            weather_adapter=weather_adapter,
            llm_gateway=llm_gateway,
        ),
        BudgetOptimizationAgent(llm_gateway=llm_gateway),
        ValidationConsistencyAgent(),
        FinalResponseAgent(),
    ):
        registry.register(agent)
    return registry


@lru_cache
def get_agent_registry() -> AgentRegistry:
    """Return cached singleton AgentRegistry."""
    return create_default_agent_registry()

