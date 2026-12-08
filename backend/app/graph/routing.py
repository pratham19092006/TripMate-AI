from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from app.graph.state import TripState

FINALIZE_WORKFLOW_NODE_ID = "finalize_workflow"

OPTIONAL_RESEARCH_AGENT_IDS = frozenset(
    {
        "flight_research_agent",
        "train_research_agent",
        "bus_research_agent",
        "hotel_research_agent",
        "destination_activities_agent",
    }
)

CRITICAL_WORKFLOW_AGENT_IDS = frozenset(
    {
        "itinerary_agent",
        "budget_optimization_agent",
        "validation_consistency_agent",
    }
)

_SKIPPED_STEP_ALIAS_BY_AGENT: Mapping[str, Tuple[str, ...]] = {
    "flight_research_agent": ("flight_research",),
    "hotel_research_agent": ("hotel_research",),
    "destination_activities_agent": ("places_and_activities_research",),
}


def classify_agent_failure(agent_id: str, error_type: str) -> Tuple[str, bool]:
    """Classify an agent failure into (error_category, is_critical)."""
    if agent_id in CRITICAL_WORKFLOW_AGENT_IDS:
        if error_type == "AgentNotFoundError":
            return "missing_critical_agent", True
        return "critical_stage_failure", True
    if error_type == "AgentNotFoundError":
        return "missing_optional_agent", False
    if agent_id in OPTIONAL_RESEARCH_AGENT_IDS:
        return "optional_research_failure", False
    return "workflow_stage_failure", True


def has_critical_workflow_failure(state: Mapping[str, Any]) -> bool:
    """Return True if any critical workflow stage failed or raised a critical error."""
    statuses = state.get("agent_statuses") or {}
    if isinstance(statuses, Mapping):
        for crit_id in CRITICAL_WORKFLOW_AGENT_IDS:
            rec = statuses.get(crit_id)
            if isinstance(rec, Mapping) and rec.get("status") == "failed":
                return True

    for err in state.get("errors") or []:
        if isinstance(err, Mapping) and err.get("is_critical") is True:
            return True
    return False


def is_flight_research_eligible(state: Mapping[str, Any]) -> bool:
    """Flight research runs when transport_preference allows 'any' or 'flight'."""
    return str(state.get("transport_preference") or "any").lower() in ("any", "flight")


def is_train_research_eligible(state: Mapping[str, Any]) -> bool:
    """Train research runs when transport_preference allows 'any' or 'train'."""
    return str(state.get("transport_preference") or "any").lower() in ("any", "train")


def is_bus_research_eligible(state: Mapping[str, Any]) -> bool:
    """Bus research runs when transport_preference allows 'any' or 'bus'."""
    return str(state.get("transport_preference") or "any").lower() in ("any", "bus")


def is_hotel_research_eligible(state: Mapping[str, Any]) -> bool:
    """Hotel research runs unless include_hotel_recommendations is False."""
    return state.get("include_hotel_recommendations", True) is not False


def is_destination_research_eligible(state: Mapping[str, Any]) -> bool:
    """Destination activities run unless internal state flags explicitly disable them.

    Note: TravelPlanRequest has no user flag to opt out of destination activities
    (travel_preferences requires >= 1 preference), so standard requests always run it.
    """
    return (
        state.get("include_destination_activities") is not False
        and state.get("skip_destination_research") is not True
    )


_ELIGIBILITY_PREDICATES: Mapping[str, Callable[[Mapping[str, Any]], bool]] = {
    "flight_research_agent": is_flight_research_eligible,
    "train_research_agent": is_train_research_eligible,
    "bus_research_agent": is_bus_research_eligible,
    "hotel_research_agent": is_hotel_research_eligible,
    "destination_activities_agent": is_destination_research_eligible,
}


def is_node_eligible(node_id: str, state: Mapping[str, Any]) -> bool:
    """Determine whether a registered agent node should execute for the given TripState."""
    predicate = _ELIGIBILITY_PREDICATES.get(node_id)
    if predicate is None:
        return True
    return predicate(state)


def make_sequential_router(
    following_nodes: Sequence[str],
    *,
    fallback_node: str = FINALIZE_WORKFLOW_NODE_ID,
) -> Callable[[TripState], str]:
    """Create a conditional router that picks the next eligible node or aborts on critical error."""

    def _route(state: TripState) -> str:
        if has_critical_workflow_failure(state):
            return fallback_node
        for candidate in following_nodes:
            if is_node_eligible(candidate, state):
                return candidate
        return fallback_node

    return _route


def make_parallel_fanout_router(
    parallel_nodes: Sequence[str],
    *,
    downstream_nodes: Sequence[str],
    fallback_node: str = FINALIZE_WORKFLOW_NODE_ID,
) -> Callable[[TripState], List[str]]:
    """Create a parallel fan-out router selecting only eligible research branches."""

    def _route(state: TripState) -> List[str]:
        if has_critical_workflow_failure(state):
            return [fallback_node]
        selected = [nid for nid in parallel_nodes if is_node_eligible(nid, state)]
        if selected:
            return selected
        for candidate in downstream_nodes:
            if is_node_eligible(candidate, state):
                return [candidate]
        return [fallback_node]

    return _route


def make_downstream_router(
    following_nodes: Sequence[str],
    *,
    fallback_node: str = FINALIZE_WORKFLOW_NODE_ID,
) -> Callable[[TripState], str]:
    """Create a conditional router for post-research sequential synthesis/validation nodes."""
    return make_sequential_router(following_nodes, fallback_node=fallback_node)


def finalize_workflow_node(state: TripState) -> Dict[str, Any]:
    """Reconcile workflow status, next_route, and pending_steps after workflow execution.

    Does not execute or fabricate `final_response_agent` output (Step 4.5).
    """
    statuses = state.get("agent_statuses") or {}
    errors = state.get("errors") or []
    warnings = state.get("warnings") or []
    validation_report = state.get("validation_report")

    # Clear pending aliases only for steps that were skipped cleanly or completed/failed
    prev_pending = list(state.get("pending_steps") or [])
    cleared_aliases: set[str] = set()
    for agent_id, aliases in _SKIPPED_STEP_ALIAS_BY_AGENT.items():
        status_val = (statuses.get(agent_id) or {}).get("status")
        if status_val in ("skipped", "completed", "failed"):
            cleared_aliases.update(aliases)

    train_status = (statuses.get("train_research_agent") or {}).get("status")
    bus_status = (statuses.get("bus_research_agent") or {}).get("status")
    if train_status != "pending" and bus_status != "pending":
        cleared_aliases.add("ground_transport_research")

    next_pending = [step for step in prev_pending if step not in cleared_aliases]

    critical_failed = has_critical_workflow_failure(state)
    any_agent_failed = any(
        isinstance(rec, Mapping) and rec.get("status") == "failed"
        for rec in statuses.values()
    )
    validation_status = (
        validation_report.get("overall_status")
        if isinstance(validation_report, Mapping)
        else None
    )
    ready_flag = (
        bool(validation_report.get("ready_for_final_response"))
        if isinstance(validation_report, Mapping)
        else False
    )

    if critical_failed:
        final_status = "failed"
        next_route = "workflow_failed"
    elif (
        any_agent_failed
        or len(errors) > 0
        or len(warnings) > 0
        or validation_status in ("valid_with_warnings", "invalid")
    ):
        final_status = "completed_with_warnings"
        next_route = "ready_for_final_response" if ready_flag else "completed_with_warnings"
    else:
        final_status = "completed"
        next_route = "ready_for_final_response" if ready_flag else "completed"

    delta: Dict[str, Any] = {
        "status": final_status,
        "next_route": next_route,
    }
    if next_pending != prev_pending:
        delta["pending_steps"] = next_pending
    return delta

