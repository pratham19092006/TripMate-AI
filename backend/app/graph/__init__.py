from app.graph.state import TripState, TripStateSnapshot, apply_trip_state_delta

__all__ = [
    "CRITICAL_WORKFLOW_AGENT_IDS",
    "EXCLUDED_PLACEHOLDER_AGENT_IDS",
    "FINALIZE_WORKFLOW_NODE_ID",
    "FINAL_RESPONSE_NODE_ID",
    "INITIALIZE_REQUEST_NODE_ID",
    "OPERATIONAL_AGENT_NODE_IDS",
    "OPTIONAL_RESEARCH_AGENT_IDS",
    "PARALLEL_RESEARCH_NODE_IDS",
    "POST_RESEARCH_SEQUENCE_NODE_IDS",
    "SEQUENTIAL_WORKFLOW_ORDER",
    "TripState",
    "TripStateSnapshot",
    "WorkflowMode",
    "apply_trip_state_delta",
    "build_initial_state_from_request",
    "build_operational_agent_nodes",
    "build_trip_graph",
    "classify_agent_failure",
    "create_agent_node",
    "finalize_workflow_node",
    "get_registered_node_ids",
    "has_critical_workflow_failure",
    "initialize_request_node",
    "is_node_eligible",
    "parallel_trip_graph",
    "route_after_initialization",
    "run_initial_trip_graph",
    "run_parallel_trip_graph",
    "run_sequential_trip_graph",
    "sanitize_sensitive_text",
    "sequential_trip_graph",
    "trip_graph",
]

_LAZY_EXPORTS = {
    "EXCLUDED_PLACEHOLDER_AGENT_IDS": ("app.graph.agent_nodes", "EXCLUDED_PLACEHOLDER_AGENT_IDS"),
    "FINAL_RESPONSE_NODE_ID": ("app.graph.agent_nodes", "FINAL_RESPONSE_NODE_ID"),
    "INITIALIZE_REQUEST_NODE_ID": ("app.graph.agent_nodes", "INITIALIZE_REQUEST_NODE_ID"),
    "OPERATIONAL_AGENT_NODE_IDS": ("app.graph.agent_nodes", "OPERATIONAL_AGENT_NODE_IDS"),
    "PARALLEL_RESEARCH_NODE_IDS": ("app.graph.agent_nodes", "PARALLEL_RESEARCH_NODE_IDS"),
    "POST_RESEARCH_SEQUENCE_NODE_IDS": ("app.graph.agent_nodes", "POST_RESEARCH_SEQUENCE_NODE_IDS"),
    "SEQUENTIAL_WORKFLOW_ORDER": ("app.graph.agent_nodes", "SEQUENTIAL_WORKFLOW_ORDER"),
    "build_operational_agent_nodes": ("app.graph.agent_nodes", "build_operational_agent_nodes"),
    "create_agent_node": ("app.graph.agent_nodes", "create_agent_node"),
    "sanitize_sensitive_text": ("app.graph.agent_nodes", "sanitize_sensitive_text"),
    "initialize_request_node": ("app.graph.nodes", "initialize_request_node"),
    "route_after_initialization": ("app.graph.nodes", "route_after_initialization"),
    "CRITICAL_WORKFLOW_AGENT_IDS": ("app.graph.routing", "CRITICAL_WORKFLOW_AGENT_IDS"),
    "FINALIZE_WORKFLOW_NODE_ID": ("app.graph.routing", "FINALIZE_WORKFLOW_NODE_ID"),
    "OPTIONAL_RESEARCH_AGENT_IDS": ("app.graph.routing", "OPTIONAL_RESEARCH_AGENT_IDS"),
    "classify_agent_failure": ("app.graph.routing", "classify_agent_failure"),
    "finalize_workflow_node": ("app.graph.routing", "finalize_workflow_node"),
    "has_critical_workflow_failure": ("app.graph.routing", "has_critical_workflow_failure"),
    "is_node_eligible": ("app.graph.routing", "is_node_eligible"),
    "WorkflowMode": ("app.graph.workflow", "WorkflowMode"),
    "build_initial_state_from_request": ("app.graph.workflow", "build_initial_state_from_request"),
    "build_trip_graph": ("app.graph.workflow", "build_trip_graph"),
    "get_registered_node_ids": ("app.graph.workflow", "get_registered_node_ids"),
    "parallel_trip_graph": ("app.graph.workflow", "parallel_trip_graph"),
    "run_initial_trip_graph": ("app.graph.workflow", "run_initial_trip_graph"),
    "run_parallel_trip_graph": ("app.graph.workflow", "run_parallel_trip_graph"),
    "run_sequential_trip_graph": ("app.graph.workflow", "run_sequential_trip_graph"),
    "sequential_trip_graph": ("app.graph.workflow", "sequential_trip_graph"),
    "trip_graph": ("app.graph.workflow", "trip_graph"),
}


def __getattr__(name: str):
    if name in _LAZY_EXPORTS:
        module_name, attr_name = _LAZY_EXPORTS[name]
        module = __import__(module_name, fromlist=[attr_name])
        return getattr(module, attr_name)
    raise AttributeError(f"module 'app.graph' has no attribute '{name}'")
