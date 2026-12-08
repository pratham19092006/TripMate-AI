import asyncio
from datetime import date, timedelta
from typing import Any, Dict, Mapping

import pytest

from app.agents import (
    AgentNotFoundError,
    AgentStatus,
    BaseAgent,
    get_agent_registry,
)
from app.graph.state import (
    BudgetCategoryItem,
    BudgetEstimateState,
    FlightResearchState,
    TripStateSnapshot,
)
from app.graph.workflow import run_initial_trip_graph
from app.schemas.trip import (
    CurrencyCode,
    TransportPreference,
    TravelPlanRequest,
    TravelPreference,
)


def _sample_request(
    *,
    transport: TransportPreference = TransportPreference.ANY,
    include_hotels: bool = True,
) -> TravelPlanRequest:
    dep = date.today() + timedelta(days=10)
    ret = dep + timedelta(days=4)
    return TravelPlanRequest(
        source="Delhi (DEL)",
        destination="Goa (GOI)",
        departure_date=dep,
        return_date=ret,
        travelers=2,
        total_budget=50000,
        currency=CurrencyCode.INR,
        travel_preferences=[TravelPreference.BEACHES, TravelPreference.SIGHTSEEING],
        transport_preference=transport,
        include_hotel_recommendations=include_hotels,
    )


def test_agent_registry_contains_all_nine_planned_placeholders():
    registry = get_agent_registry()
    agents = registry.list_all()
    ids = [a.agent_id for a in agents]

    assert ids == [
        "flight_research_agent",
        "train_research_agent",
        "bus_research_agent",
        "hotel_research_agent",
        "destination_activities_agent",
        "itinerary_agent",
        "budget_optimization_agent",
        "validation_consistency_agent",
        "final_response_agent",
    ]
    implemented_flags = {a.agent_id: a.implemented for a in agents}
    for op_id in (
        "flight_research_agent",
        "train_research_agent",
        "bus_research_agent",
        "hotel_research_agent",
        "destination_activities_agent",
        "itinerary_agent",
        "budget_optimization_agent",
        "validation_consistency_agent",
        "final_response_agent",
    ):
        assert implemented_flags[op_id] is True
    assert all(implemented_flags.values())
    assert len(registry.list_metadata()) == 9

    with pytest.raises(AgentNotFoundError):
        registry.get("unknown_agent")


def test_placeholder_agents_never_fabricate_results_and_respect_skips():
    registry = get_agent_registry()
    state = run_initial_trip_graph(
        _sample_request(transport=TransportPreference.TRAIN, include_hotels=False)
    )

    flight_out = asyncio.run(registry.get("flight_research_agent").execute(state))
    assert flight_out.status == AgentStatus.SKIPPED
    assert flight_out.state_updates == {}

    hotel_out = asyncio.run(registry.get("hotel_research_agent").execute(state))
    assert hotel_out.status == AgentStatus.SKIPPED
    assert hotel_out.state_updates == {}

    class _DummyPlaceholder(BaseAgent):
        agent_id = "dummy_placeholder_agent"
        display_name = "Dummy Placeholder"
        description = "Verifies unimplemented agents stay pending."
        implemented = False

    placeholder_out = asyncio.run(_DummyPlaceholder().execute(state))
    assert placeholder_out.status == AgentStatus.PENDING
    assert placeholder_out.state_updates == {}

    final_out = asyncio.run(registry.get("final_response_agent").execute(state))
    assert final_out.status == AgentStatus.COMPLETED
    assert final_out.state_updates["final_response"]["booking_completed"] is False


def test_base_agent_contract_lifecycle_validation_and_error_reporting():
    class SampleConcreteAgent(BaseAgent):
        agent_id = "sample_test_agent"
        display_name = "Sample Test Agent"
        description = "Test implementation of BaseAgent contract."
        implemented = True
        required_state_fields = ("destination", "trip_duration_days")
        output_state_fields = ("final_response",)

        async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
            if state["destination"] == "FAIL_ME":
                raise RuntimeError("Simulated agent failure")
            return {"final_response": {"ok": True, "days": state["trip_duration_days"]}}

    agent = SampleConcreteAgent()

    # Missing required fields -> FAILED with MissingStateInputs error
    missing_out = asyncio.run(agent.execute({"destination": "Goa"}))
    assert missing_out.status == AgentStatus.FAILED
    assert missing_out.errors[0].error_type == "MissingStateInputs"
    assert "trip_duration_days" in missing_out.errors[0].message

    # Runtime exception -> FAILED with captured error record
    err_out = asyncio.run(agent.execute({"destination": "FAIL_ME", "trip_duration_days": 3}))
    assert err_out.status == AgentStatus.FAILED
    assert err_out.errors[0].error_type == "RuntimeError"
    assert err_out.execution_record.started_at is not None
    assert err_out.execution_record.completed_at is not None

    # Valid execution -> COMPLETED with state updates
    ok_out = asyncio.run(agent.execute({"destination": "Goa", "trip_duration_days": 5}))
    assert ok_out.status == AgentStatus.COMPLETED
    assert ok_out.errors == []
    assert ok_out.state_updates == {"final_response": {"ok": True, "days": 5}}


def test_langgraph_shared_state_initialization_and_snapshot_validation():
    state = run_initial_trip_graph(_sample_request())
    snapshot = TripStateSnapshot.model_validate(state)

    assert snapshot.request_id.startswith("trip_")
    assert snapshot.trip_duration_days == 5
    assert snapshot.status == "initialized"
    assert len(snapshot.agent_statuses) == 9
    assert snapshot.agent_statuses["flight_research_agent"].status == AgentStatus.PENDING
    assert snapshot.agent_statuses["hotel_research_agent"].status == AgentStatus.PENDING

    # Nullable domain outputs remain None until Phase 3 agents execute
    assert snapshot.flight_research is None
    assert snapshot.train_research is None
    assert snapshot.bus_research is None
    assert snapshot.hotel_research is None
    assert snapshot.destination_research is None
    assert snapshot.routing_info is None
    assert snapshot.weather_info is None
    assert snapshot.itinerary_plan is None
    assert snapshot.budget_estimate is None
    assert snapshot.validation_report is None
    assert snapshot.final_response is None

    # Typed domain containers validate cleanly when populated
    enriched = {
        **state,
        "flight_research": FlightResearchState(providers_queried=["serpapi"]).model_dump(mode="json"),
        "budget_estimate": BudgetEstimateState(
            total_estimated=42000,
            currency="INR",
            within_budget=True,
            budget_delta=8000,
            categories=[BudgetCategoryItem(category="Transport", estimated_amount=18000, percentage=42.8)],
        ).model_dump(mode="json"),
    }
    enriched_snapshot = TripStateSnapshot.model_validate(enriched)
    assert enriched_snapshot.flight_research is not None
    assert enriched_snapshot.flight_research.providers_queried == ["serpapi"]
    assert enriched_snapshot.budget_estimate is not None
    assert enriched_snapshot.budget_estimate.within_budget is True

