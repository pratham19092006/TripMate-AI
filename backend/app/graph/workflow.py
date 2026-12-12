from enum import Enum
from typing import Dict, List, Optional, Union

from langgraph.graph import END, START, StateGraph

from app.agents.registry import AgentRegistry, get_agent_registry
from app.graph.agent_nodes import (
    FINAL_RESPONSE_NODE_ID,
    INITIALIZE_REQUEST_NODE_ID,
    OPERATIONAL_AGENT_NODE_IDS,
    PARALLEL_RESEARCH_NODE_IDS,
    POST_RESEARCH_SEQUENCE_NODE_IDS,
    SEQUENTIAL_WORKFLOW_ORDER,
    StatusChangeCallback,
    build_operational_agent_nodes,
)
from app.graph.nodes import initialize_request_node, route_after_initialization
from app.graph.routing import (
    FINALIZE_WORKFLOW_NODE_ID,
    finalize_workflow_node,
    make_downstream_router,
    make_parallel_fanout_router,
    make_sequential_router,
)
from app.graph.state import TripState
from app.schemas.trip import TravelPlanRequest


class WorkflowMode(str, Enum):
    """Execution wiring modes supported by build_trip_graph()."""

    INITIALIZE_ONLY = "initialize_only"
    SEQUENTIAL = "sequential"
    PARALLEL = "parallel"


def _add_conditional_chain(
    builder: StateGraph,
    nodes_sequence: List[str],
    *,
    router_factory,
    fallback_node: str,
) -> None:
    """Wire conditional routing along a linear chain with short-circuit fallback."""
    for idx, src in enumerate(nodes_sequence):
        following = nodes_sequence[idx + 1 :]
        targets: Dict[str, str] = {nid: nid for nid in following}
        targets[fallback_node] = fallback_node
        builder.add_conditional_edges(src, router_factory(following), targets)


def build_trip_graph(
    agent_registry: Optional[AgentRegistry] = None,
    *,
    include_agent_nodes: bool = True,
    mode: Optional[Union[WorkflowMode, str]] = None,
    on_status_change: Optional[StatusChangeCallback] = None,
):
    """Build and compile the TripMate AI LangGraph StateGraph.

    - `WorkflowMode.SEQUENTIAL` (default when `include_agent_nodes=True`): routes
      `initialize_request` through eligible operational agents conditionally, skipping
      excluded modes and short-circuiting critical failures to `finalize_workflow`.
    - `WorkflowMode.PARALLEL`: fans out conditionally from `initialize_request` to
      eligible research branches (`flight`, `train`, `bus`, `hotel`), joins all active
      branches before downstream synthesis (`destination` -> `itinerary` -> `budget` ->
      `validation`), and reconciles lifecycle status in `finalize_workflow`.
    - `WorkflowMode.INITIALIZE_ONLY`: registers nodes (when `include_agent_nodes=True`)
      while keeping execution limited to `START -> initialize_request -> END`.
    """
    if mode is None:
        resolved_mode = (
            WorkflowMode.SEQUENTIAL if include_agent_nodes else WorkflowMode.INITIALIZE_ONLY
        )
    else:
        resolved_mode = WorkflowMode(mode)

    if resolved_mode in (WorkflowMode.SEQUENTIAL, WorkflowMode.PARALLEL) and not include_agent_nodes:
        raise ValueError(f"Workflow mode '{resolved_mode.value}' requires include_agent_nodes=True.")

    registry = agent_registry or get_agent_registry()
    builder = StateGraph(TripState)
    builder.add_node(INITIALIZE_REQUEST_NODE_ID, initialize_request_node)

    operational_nodes = (
        build_operational_agent_nodes(registry, on_status_change=on_status_change)
        if include_agent_nodes
        else {}
    )
    for node_id, node_fn in operational_nodes.items():
        builder.add_node(node_id, node_fn)

    if resolved_mode == WorkflowMode.PARALLEL:
        builder.add_node(FINALIZE_WORKFLOW_NODE_ID, finalize_workflow_node)
        has_final_response = FINAL_RESPONSE_NODE_ID in operational_nodes
        parallel_ids = [
            node_id for node_id in PARALLEL_RESEARCH_NODE_IDS if node_id in operational_nodes
        ]
        downstream_ids = [
            node_id for node_id in POST_RESEARCH_SEQUENCE_NODE_IDS if node_id in operational_nodes
        ]
        extra_ids = [
            node_id
            for node_id in operational_nodes
            if node_id not in parallel_ids
            and node_id not in downstream_ids
            and node_id != FINAL_RESPONSE_NODE_ID
        ]
        tail_sequence = [*downstream_ids, *extra_ids]

        builder.add_edge(START, INITIALIZE_REQUEST_NODE_ID)
        if parallel_ids:
            fanout_targets: Dict[str, str] = {pid: pid for pid in parallel_ids}
            for nid in tail_sequence:
                fanout_targets[nid] = nid
            fanout_targets[FINALIZE_WORKFLOW_NODE_ID] = FINALIZE_WORKFLOW_NODE_ID
            builder.add_conditional_edges(
                INITIALIZE_REQUEST_NODE_ID,
                make_parallel_fanout_router(
                    parallel_ids,
                    downstream_nodes=tail_sequence,
                    fallback_node=FINALIZE_WORKFLOW_NODE_ID,
                ),
                fanout_targets,
            )

            downstream_targets: Dict[str, str] = {nid: nid for nid in tail_sequence}
            downstream_targets[FINALIZE_WORKFLOW_NODE_ID] = FINALIZE_WORKFLOW_NODE_ID
            parallel_join_router = make_downstream_router(
                tail_sequence,
                fallback_node=FINALIZE_WORKFLOW_NODE_ID,
            )
            for pid in parallel_ids:
                builder.add_conditional_edges(pid, parallel_join_router, downstream_targets)
        else:
            init_targets: Dict[str, str] = {nid: nid for nid in tail_sequence}
            init_targets[FINALIZE_WORKFLOW_NODE_ID] = FINALIZE_WORKFLOW_NODE_ID
            builder.add_conditional_edges(
                INITIALIZE_REQUEST_NODE_ID,
                make_downstream_router(
                    tail_sequence,
                    fallback_node=FINALIZE_WORKFLOW_NODE_ID,
                ),
                init_targets,
            )

        if tail_sequence:
            _add_conditional_chain(
                builder,
                tail_sequence,
                router_factory=lambda following: make_downstream_router(
                    following,
                    fallback_node=FINALIZE_WORKFLOW_NODE_ID,
                ),
                fallback_node=FINALIZE_WORKFLOW_NODE_ID,
            )
        if has_final_response:
            builder.add_edge(FINALIZE_WORKFLOW_NODE_ID, FINAL_RESPONSE_NODE_ID)
            builder.add_edge(FINAL_RESPONSE_NODE_ID, END)
        else:
            builder.add_edge(FINALIZE_WORKFLOW_NODE_ID, END)
    elif resolved_mode == WorkflowMode.SEQUENTIAL:
        builder.add_node(FINALIZE_WORKFLOW_NODE_ID, finalize_workflow_node)
        has_final_response = FINAL_RESPONSE_NODE_ID in operational_nodes
        ordered_agent_ids = [
            node_id for node_id in OPERATIONAL_AGENT_NODE_IDS if node_id in operational_nodes
        ]
        for extra_id in operational_nodes:
            if extra_id not in ordered_agent_ids and extra_id != FINAL_RESPONSE_NODE_ID:
                ordered_agent_ids.append(extra_id)

        sequence = [INITIALIZE_REQUEST_NODE_ID, *ordered_agent_ids]
        builder.add_edge(START, sequence[0])
        _add_conditional_chain(
            builder,
            sequence,
            router_factory=lambda following: make_sequential_router(
                following,
                fallback_node=FINALIZE_WORKFLOW_NODE_ID,
            ),
            fallback_node=FINALIZE_WORKFLOW_NODE_ID,
        )
        if has_final_response:
            builder.add_edge(FINALIZE_WORKFLOW_NODE_ID, FINAL_RESPONSE_NODE_ID)
            builder.add_edge(FINAL_RESPONSE_NODE_ID, END)
        else:
            builder.add_edge(FINALIZE_WORKFLOW_NODE_ID, END)
    else:
        builder.add_edge(START, INITIALIZE_REQUEST_NODE_ID)
        builder.add_conditional_edges(
            INITIALIZE_REQUEST_NODE_ID,
            route_after_initialization,
            {
                "phase_1_complete": END,
            },
        )

    return builder.compile()


trip_graph = build_trip_graph(mode=WorkflowMode.INITIALIZE_ONLY)
sequential_trip_graph = build_trip_graph(mode=WorkflowMode.SEQUENTIAL)
parallel_trip_graph = build_trip_graph(mode=WorkflowMode.PARALLEL)


def get_registered_node_ids(graph=None) -> List[str]:
    """Return user-defined LangGraph node identifiers registered on the compiled graph."""
    target = graph or trip_graph
    return [
        node_id
        for node_id in target.nodes.keys()
        if not str(node_id).startswith("__")
    ]


def build_initial_state_from_request(payload: TravelPlanRequest) -> TripState:
    """Convert a validated TravelPlanRequest into an initial TripState payload."""
    return {
        "source": payload.source,
        "destination": payload.destination,
        "departure_date": payload.departure_date.isoformat(),
        "return_date": payload.return_date.isoformat(),
        "travelers": payload.travelers,
        "total_budget": payload.total_budget,
        "currency": payload.currency.value,
        "travel_preferences": [pref.value for pref in payload.travel_preferences],
        "transport_preference": payload.transport_preference.value,
        "include_hotel_recommendations": payload.include_hotel_recommendations,
        "must_visit_places": list(payload.must_visit_places),
    }


def run_initial_trip_graph(payload: TravelPlanRequest) -> TripState:
    """Invoke the initialization-only LangGraph entry point with a validated TravelPlanRequest."""
    return trip_graph.invoke(build_initial_state_from_request(payload))


async def run_sequential_trip_graph(
    payload: TravelPlanRequest,
    *,
    agent_registry: Optional[AgentRegistry] = None,
    on_status_change: Optional[StatusChangeCallback] = None,
) -> TripState:
    """Execute the full sequential operational LangGraph workflow asynchronously."""
    initial_state = build_initial_state_from_request(payload)
    if agent_registry is None and on_status_change is None:
        return await sequential_trip_graph.ainvoke(initial_state)

    graph = build_trip_graph(
        agent_registry=agent_registry,
        mode=WorkflowMode.SEQUENTIAL,
        on_status_change=on_status_change,
    )
    return await graph.ainvoke(initial_state)


async def run_parallel_trip_graph(
    payload: TravelPlanRequest,
    *,
    agent_registry: Optional[AgentRegistry] = None,
    on_status_change: Optional[StatusChangeCallback] = None,
) -> TripState:
    """Execute the parallel-research LangGraph workflow asynchronously."""
    initial_state = build_initial_state_from_request(payload)
    if agent_registry is None and on_status_change is None:
        return await parallel_trip_graph.ainvoke(initial_state)

    graph = build_trip_graph(
        agent_registry=agent_registry,
        mode=WorkflowMode.PARALLEL,
        on_status_change=on_status_change,
    )
    return await graph.ainvoke(initial_state)
