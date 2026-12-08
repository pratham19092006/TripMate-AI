from datetime import date, datetime, timezone
from uuid import uuid4

from app.agents.registry import get_agent_registry
from app.graph.agent_nodes import (
    EXCLUDED_PLACEHOLDER_AGENT_IDS,
    INITIALIZE_REQUEST_NODE_ID,
    OPERATIONAL_AGENT_NODE_IDS,
    SEQUENTIAL_WORKFLOW_ORDER,
    build_operational_agent_nodes,
    create_agent_node,
    sanitize_sensitive_text,
)
from app.graph.state import TripState


def initialize_request_node(state: TripState) -> TripState:
    """Initialize request metadata, duration, nullable domain fields, and agent statuses."""
    request_id = state.get("request_id") or f"trip_{uuid4().hex[:12]}"
    created_at = state.get("created_at") or datetime.now(timezone.utc).isoformat()

    departure = date.fromisoformat(state["departure_date"])
    return_dt = date.fromisoformat(state["return_date"])
    duration_days = (return_dt - departure).days + 1

    transport_pref = state.get("transport_preference", "any")
    include_hotels = state.get("include_hotel_recommendations", True)

    pending_steps = []
    if transport_pref in ("any", "flight"):
        pending_steps.append("flight_research")
    if transport_pref in ("any", "train", "bus"):
        pending_steps.append("ground_transport_research")
    if include_hotels:
        pending_steps.append("hotel_research")
    pending_steps.extend(
        [
            "weather_lookup",
            "places_and_activities_research",
            "itinerary_and_budget_synthesis",
        ]
    )

    agent_registry = get_agent_registry()
    agent_statuses = agent_registry.build_initial_execution_records(
        {**state, "request_id": request_id, "trip_duration_days": duration_days}
    )

    return {
        **state,
        "request_id": request_id,
        "created_at": created_at,
        "trip_duration_days": duration_days,
        "status": "initialized",
        "current_node": "initialize_request",
        "next_route": "phase_1_complete",
        "completed_steps": ["request_validation", "request_initialization"],
        "pending_steps": pending_steps,
        "agent_statuses": agent_statuses,
        "errors": [],
        "warnings": list(state.get("warnings") or []),
        "flight_research": state.get("flight_research"),
        "train_research": state.get("train_research"),
        "bus_research": state.get("bus_research"),
        "hotel_research": state.get("hotel_research"),
        "destination_research": state.get("destination_research"),
        "routing_info": state.get("routing_info"),
        "weather_info": state.get("weather_info"),
        "itinerary_plan": state.get("itinerary_plan"),
        "budget_estimate": state.get("budget_estimate"),
        "validation_report": state.get("validation_report"),
        "final_response": state.get("final_response"),
    }


def route_after_initialization(state: TripState) -> str:
    """Determine next workflow route after request initialization.

    Phase 1 & Step 3.1 route to completion after initialization.
    Subsequent Phase 3 steps will attach registered agent nodes here.
    """
    return state.get("next_route", "phase_1_complete")
