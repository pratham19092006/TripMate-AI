import asyncio
import logging
from datetime import date, timedelta
from typing import Any, Dict, List, Mapping, Optional, Tuple

from fastapi.testclient import TestClient
from langgraph.graph import END, START, StateGraph

from app.agents import FinalResponseAgent
from app.agents.base import AgentExecutionError, BaseAgent
from app.agents.models import AgentExecutionRecord, AgentStatus
from app.agents.registry import AgentRegistry
from app.api.routes.trips import get_workflow_registry
from app.graph import (
    EXCLUDED_PLACEHOLDER_AGENT_IDS,
    FINAL_RESPONSE_NODE_ID,
    INITIALIZE_REQUEST_NODE_ID,
    OPERATIONAL_AGENT_NODE_IDS,
    TripState,
    TripStateSnapshot,
    apply_trip_state_delta,
    build_trip_graph,
    create_agent_node,
    get_registered_node_ids,
    initialize_request_node,
    run_initial_trip_graph,
    sanitize_sensitive_text,
)
from app.main import app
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
    ret = dep + timedelta(days=3)
    return TravelPlanRequest(
        source="Delhi (DEL)",
        destination="Goa (GOI)",
        departure_date=dep,
        return_date=ret,
        travelers=2,
        total_budget=40000.0,
        currency=CurrencyCode.INR,
        travel_preferences=[TravelPreference.BEACHES],
        transport_preference=transport,
        include_hotel_recommendations=include_hotels,
    )


class _RecordingOperationalAgent(BaseAgent):
    agent_id = "flight_research_agent"
    display_name = "Recording Flight Agent"
    description = "Test double recording status transitions and state updates."
    implemented = True
    required_state_fields = ("request_id", "source", "destination")
    output_state_fields = ("flight_research",)

    def __init__(self) -> None:
        self.observed_running_status: Optional[str] = None

    async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
        status_rec = (state.get("agent_statuses") or {}).get(self.agent_id, {})
        self.observed_running_status = status_rec.get("status")
        return {
            # Protected fields must be ignored by wrapper
            "request_id": "tampered_request_id",
            "source": "TamperedCity",
            "flight_research": {
                "search_status": "completed",
                "primary_provider": "serpapi",
                "origin_iata": "DEL",
                "destination_iata": "GOI",
                "warnings": ["Partial fallback advisory."],
            },
        }


class _SecretFailingAgent(BaseAgent):
    agent_id = "train_research_agent"
    display_name = "Secret Failing Train Agent"
    description = "Test double raising credential-containing error."
    implemented = True
    required_state_fields = ("request_id",)

    async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
        raise AgentExecutionError(
            "HTTP 401 on https://api.example.com/trains?api_key=raw_q_secret&token=tok999 "
            "with Authorization: Bearer bearer_xyz_secret and env=SUPER_SECRET_ENV_VALUE_123"
        )


class _UnhandledRaisingAgent(BaseAgent):
    agent_id = "bus_research_agent"
    display_name = "Unhandled Raising Bus Agent"
    description = "Test double raising outside _run via execute override."
    implemented = True

    async def execute(self, state: Mapping[str, Any]):
        raise RuntimeError("Unexpected crash with client_secret=abc_secret_456")


class _SkippableHotelAgent(BaseAgent):
    agent_id = "hotel_research_agent"
    display_name = "Skippable Hotel Agent"
    description = "Test double skipping by preference."
    implemented = True

    def should_skip(self, state: Mapping[str, Any]) -> Optional[str]:
        if not state.get("include_hotel_recommendations", True):
            return "Skipped because user disabled hotel recommendations."
        return None

    async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
        raise AssertionError("Skipped agent should not invoke _run")


def test_build_trip_graph_registers_operational_nodes_and_excludes_final_response():
    graph = build_trip_graph()
    registered = get_registered_node_ids(graph)

    assert INITIALIZE_REQUEST_NODE_ID in registered
    for op_node_id in (*OPERATIONAL_AGENT_NODE_IDS, FINAL_RESPONSE_NODE_ID):
        assert op_node_id in registered

    for excluded in EXCLUDED_PLACEHOLDER_AGENT_IDS:
        assert excluded not in registered

    assert len(OPERATIONAL_AGENT_NODE_IDS) == 8

    # Optional flag cleanly builds init-only graph if requested
    init_only = build_trip_graph(include_agent_nodes=False)
    assert get_registered_node_ids(init_only) == [INITIALIZE_REQUEST_NODE_ID]


def test_initial_graph_and_api_routes_do_not_execute_agent_nodes_automatically():
    req = _sample_request()
    state = run_initial_trip_graph(req)

    assert state["status"] == "initialized"
    assert state["current_node"] == INITIALIZE_REQUEST_NODE_ID
    assert state["next_route"] == "phase_1_complete"
    assert state["flight_research"] is None
    assert state["validation_report"] is None
    assert state["agent_statuses"]["flight_research_agent"]["status"] == "pending"

    mock_reg = AgentRegistry()
    mock_reg.register(FinalResponseAgent())
    app.dependency_overrides[get_workflow_registry] = lambda: mock_reg
    try:
        client = TestClient(app)
        create_res = client.post(
            "/api/trips/plan",
            json={
                "source": "Delhi (DEL)",
                "destination": "Goa (GOI)",
                "departure_date": req.departure_date.isoformat(),
                "return_date": req.return_date.isoformat(),
                "travelers": 2,
                "total_budget": 40000.0,
                "currency": "INR",
                "travel_preferences": ["Beaches"],
                "transport_preference": "any",
                "include_hotel_recommendations": True,
            },
        )
        assert create_res.status_code == 201
        created = create_res.json()
        assert created["status"] in ("completed", "completed_with_warnings")
        assert created["final_response"]["request_id"] == created["request_id"]

        get_res = client.get(f"/api/trips/{created['request_id']}")
        assert get_res.status_code == 200
        assert get_res.json()["request_id"] == created["request_id"]
    finally:
        app.dependency_overrides.clear()


def test_agent_node_transitions_running_updates_state_and_runs_inside_state_graph():
    registry = AgentRegistry()
    recording_agent = _RecordingOperationalAgent()
    registry.register(recording_agent)

    transitions: List[Tuple[str, AgentStatus]] = []
    node_fn = create_agent_node(
        "flight_research_agent",
        agent_registry=registry,
        on_status_change=lambda aid, rec: transitions.append((aid, rec.status)),
    )

    builder = StateGraph(TripState)
    builder.add_node(INITIALIZE_REQUEST_NODE_ID, initialize_request_node)
    builder.add_node("flight_research_agent", node_fn)
    builder.add_edge(START, INITIALIZE_REQUEST_NODE_ID)
    builder.add_edge(INITIALIZE_REQUEST_NODE_ID, "flight_research_agent")
    builder.add_edge("flight_research_agent", END)
    mini_graph = builder.compile()

    req = _sample_request()
    initial: TripState = {
        "source": req.source,
        "destination": req.destination,
        "departure_date": req.departure_date.isoformat(),
        "return_date": req.return_date.isoformat(),
        "travelers": req.travelers,
        "total_budget": req.total_budget,
        "currency": req.currency.value,
        "travel_preferences": [p.value for p in req.travel_preferences],
        "transport_preference": req.transport_preference.value,
        "include_hotel_recommendations": req.include_hotel_recommendations,
        "hotel_research": {"search_status": "completed", "primary_provider": "geoapify"},
    }

    final_state = asyncio.run(mini_graph.ainvoke(initial))

    assert recording_agent.observed_running_status == "running"
    assert transitions == [
        ("flight_research_agent", AgentStatus.RUNNING),
        ("flight_research_agent", AgentStatus.COMPLETED),
    ]
    assert final_state["current_node"] == "flight_research_agent"
    assert final_state["source"] == "Delhi (DEL)"
    assert final_state["request_id"].startswith("trip_")
    assert final_state["hotel_research"]["primary_provider"] == "geoapify"
    assert final_state["flight_research"]["origin_iata"] == "DEL"
    assert final_state["agent_statuses"]["flight_research_agent"]["status"] == "completed"
    assert final_state["agent_statuses"]["flight_research_agent"]["started_at"] is not None
    assert final_state["agent_statuses"]["flight_research_agent"]["completed_at"] is not None
    assert "flight_research_agent" in final_state["completed_steps"]
    assert "flight_research" not in final_state["pending_steps"]
    assert "[flight_research_agent] Partial fallback advisory." in final_state["warnings"]

    snapshot = TripStateSnapshot.model_validate(final_state)
    assert snapshot.flight_research is not None


def test_missing_agent_in_registry_produces_structured_error_without_losing_state():
    empty_registry = AgentRegistry()
    node_fn = create_agent_node("unknown_agent", agent_registry=empty_registry)

    base_state = run_initial_trip_graph(_sample_request())
    delta = asyncio.run(node_fn(base_state))
    assert "request_id" not in delta
    assert "source" not in delta
    updated = apply_trip_state_delta(base_state, delta)

    assert updated["request_id"] == base_state["request_id"]
    assert updated["source"] == base_state["source"]
    assert updated["current_node"] == "unknown_agent"
    assert updated["agent_statuses"]["unknown_agent"]["status"] == "failed"
    assert "not registered" in updated["agent_statuses"]["unknown_agent"]["error"]
    assert len(updated["errors"]) == 1
    assert updated["errors"][0]["agent_id"] == "unknown_agent"
    assert updated["errors"][0]["error_type"] == "AgentNotFoundError"


def test_failed_and_unhandled_agent_exceptions_redact_credentials_and_preserve_state(
    monkeypatch, caplog
):
    monkeypatch.setenv("SERPAPI_API_KEY", "SUPER_SECRET_ENV_VALUE_123")
    caplog.set_level(logging.WARNING)

    registry = AgentRegistry()
    registry.register(_SecretFailingAgent())
    registry.register(_UnhandledRaisingAgent())

    train_node = create_agent_node("train_research_agent", agent_registry=registry)
    bus_node = create_agent_node("bus_research_agent", agent_registry=registry)

    base_state = run_initial_trip_graph(_sample_request())
    after_train = apply_trip_state_delta(base_state, asyncio.run(train_node(base_state)))
    after_bus = apply_trip_state_delta(after_train, asyncio.run(bus_node(after_train)))

    assert after_bus["request_id"] == base_state["request_id"]
    assert after_bus["agent_statuses"]["train_research_agent"]["status"] == "failed"
    assert after_bus["agent_statuses"]["bus_research_agent"]["status"] == "failed"
    assert "train_research_agent" not in after_bus["completed_steps"]
    assert "bus_research_agent" not in after_bus["completed_steps"]
    assert len(after_bus["errors"]) == 2

    serialized = str(after_bus) + "\n" + caplog.text
    for leaked in ("raw_q_secret", "tok999", "bearer_xyz_secret", "SUPER_SECRET_ENV_VALUE_123", "abc_secret_456"):
        assert leaked not in serialized

    assert sanitize_sensitive_text('{"api_key": "secret_val"}') == '{"api_key": "[REDACTED]"}'


def test_skipped_agent_remains_distinguishable_from_failed_agent():
    registry = AgentRegistry()
    registry.register(_SkippableHotelAgent())
    hotel_node = create_agent_node("hotel_research_agent", agent_registry=registry)

    base_state = run_initial_trip_graph(_sample_request(include_hotels=False))
    updated = apply_trip_state_delta(base_state, asyncio.run(hotel_node(base_state)))

    rec = updated["agent_statuses"]["hotel_research_agent"]
    assert rec["status"] == "skipped"
    assert rec["error"] is None
    assert "disabled hotel recommendations" in rec["message"]
    assert updated["errors"] == []
    assert "hotel_research_agent" not in updated["completed_steps"]
    assert updated["hotel_research"] is None

