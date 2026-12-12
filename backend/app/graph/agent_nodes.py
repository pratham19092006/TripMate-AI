import logging
import os
import re
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

from app.agents.models import (
    AgentErrorRecord,
    AgentExecutionRecord,
    AgentOutput,
    AgentStatus,
)
from app.agents.registry import AgentNotFoundError, AgentRegistry, get_agent_registry
from app.agents.utils import sanitize_secret_message
from app.core.logging_config import (
    bind_request_context,
    log_structured_event,
    reset_request_context,
)
from app.graph.routing import classify_agent_failure
from app.graph.state import TripState
from app.services.guardrails import apply_domain_input_guardrails
from app.services.providers.config import _is_valid_secret_value
from app.services.providers.registry import get_provider_registry

logger = logging.getLogger(__name__)

INITIALIZE_REQUEST_NODE_ID = "initialize_request"

PARALLEL_RESEARCH_NODE_IDS: Tuple[str, ...] = (
    "flight_research_agent",
    "train_research_agent",
    "bus_research_agent",
    "hotel_research_agent",
)

POST_RESEARCH_SEQUENCE_NODE_IDS: Tuple[str, ...] = (
    "destination_activities_agent",
    "itinerary_agent",
    "budget_optimization_agent",
    "validation_consistency_agent",
)

OPERATIONAL_AGENT_NODE_IDS: Tuple[str, ...] = (
    *PARALLEL_RESEARCH_NODE_IDS,
    *POST_RESEARCH_SEQUENCE_NODE_IDS,
)

SEQUENTIAL_WORKFLOW_ORDER: Tuple[str, ...] = (
    INITIALIZE_REQUEST_NODE_ID,
    *OPERATIONAL_AGENT_NODE_IDS,
)

FINAL_RESPONSE_NODE_ID = "final_response_agent"

EXCLUDED_PLACEHOLDER_AGENT_IDS: Tuple[str, ...] = ()

_PENDING_STEP_ALIAS_BY_AGENT: Mapping[str, Tuple[str, ...]] = {
    "flight_research_agent": ("flight_research",),
    "hotel_research_agent": ("hotel_research",),
    "destination_activities_agent": ("places_and_activities_research",),
    "itinerary_agent": ("weather_lookup",),
    "budget_optimization_agent": ("itinerary_and_budget_synthesis",),
}

_PROTECTED_STATE_KEYS = frozenset(
    {
        "request_id",
        "created_at",
        "status",
        "next_route",
        "source",
        "destination",
        "departure_date",
        "return_date",
        "trip_duration_days",
        "travelers",
        "total_budget",
        "currency",
        "travel_preferences",
        "transport_preference",
        "include_hotel_recommendations",
        "must_visit_places",
        "agent_statuses",
        "errors",
        "warnings",
        "completed_steps",
        "pending_steps",
    }
)

_EXTENDED_SECRET_RE = re.compile(
    r"(client_secret|secret|password|auth_token|api_token|apikey|api_key|access_key|token|key)"
    r"(\s*[=:]\s*)([^\s&\"',;]+)",
    re.IGNORECASE,
)
_BEARER_HEADER_RE = re.compile(r"(Bearer\s+)([A-Za-z0-9._\-+/=]+)", re.IGNORECASE)
_JSON_SECRET_RE = re.compile(
    r'("(?:api_key|apiKey|access_key|token|client_secret|secret|password)"\s*:\s*")([^"]+)(")',
    re.IGNORECASE,
)

AgentNodeCallable = Callable[[TripState], Awaitable[TripState]]
StatusChangeCallback = Callable[[str, AgentExecutionRecord], None]


def _active_secret_values() -> List[str]:
    """Collect non-placeholder provider secret values from environment for output redaction."""
    env_names: set[str] = set()
    try:
        for provider in get_provider_registry().list_all():
            env_names.update(provider.definition.required_env_vars)
            env_names.update(provider.definition.optional_env_vars)
    except Exception:
        pass

    for key in os.environ:
        upper = key.upper()
        if any(marker in upper for marker in ("API_KEY", "TOKEN", "SECRET", "PASSWORD")):
            env_names.add(key)

    secrets: List[str] = []
    for name in env_names:
        raw = os.environ.get(name)
        if raw and _is_valid_secret_value(raw) and len(raw.strip()) >= 6:
            secrets.append(raw.strip())
    return sorted(set(secrets), key=len, reverse=True)


def sanitize_sensitive_text(message: Optional[str]) -> Optional[str]:
    """Redact credential query parameters, bearer tokens, JSON secrets, and env secrets."""
    if message is None:
        return None
    cleaned = sanitize_secret_message(str(message))
    cleaned = _EXTENDED_SECRET_RE.sub(r"\1\2[REDACTED]", cleaned)
    cleaned = _BEARER_HEADER_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _JSON_SECRET_RE.sub(r"\1[REDACTED]\3", cleaned)
    for secret_val in _active_secret_values():
        if secret_val in cleaned:
            cleaned = cleaned.replace(secret_val, "[REDACTED]")
    return cleaned


def _sanitize_nested_strings(value: Any) -> Any:
    """Recursively sanitize strings inside dict/list agent state updates."""
    if isinstance(value, str):
        return sanitize_sensitive_text(value)
    if isinstance(value, list):
        return [_sanitize_nested_strings(item) for item in value]
    if isinstance(value, dict):
        return {k: _sanitize_nested_strings(v) for k, v in value.items()}
    return value


def _extract_domain_warnings(agent_id: str, updates: Mapping[str, Any]) -> List[str]:
    """Extract sanitized warning lines from domain state updates returned by an agent."""
    collected: List[str] = []
    for payload in updates.values():
        if not isinstance(payload, Mapping):
            continue
        raw_warnings = payload.get("warnings")
        if not isinstance(raw_warnings, Iterable) or isinstance(raw_warnings, (str, bytes)):
            continue
        for item in raw_warnings:
            if isinstance(item, str) and item.strip():
                safe = sanitize_sensitive_text(item.strip())
                if safe:
                    collected.append(f"[{agent_id}] {safe}")
    return collected


def _sanitize_execution_record(
    record: AgentExecutionRecord,
    fallback_started_at: datetime,
) -> AgentExecutionRecord:
    started_at = record.started_at
    if started_at is None and record.status in (AgentStatus.COMPLETED, AgentStatus.FAILED):
        started_at = fallback_started_at
    return record.model_copy(
        update={
            "started_at": started_at,
            "message": sanitize_sensitive_text(record.message),
            "error": sanitize_sensitive_text(record.error),
        }
    )


def _compute_step_progress_deltas(
    agent_id: str,
    node_id: str,
    status: AgentStatus,
    prev_pending: List[str],
    agent_statuses: Mapping[str, Mapping[str, Any]],
) -> Tuple[List[str], List[str]]:
    new_completed: List[str] = []
    next_pending = list(prev_pending)
    aliases = _PENDING_STEP_ALIAS_BY_AGENT.get(agent_id, ())

    if status == AgentStatus.COMPLETED:
        new_completed.append(node_id)
        for candidate in (node_id, *aliases):
            if candidate in next_pending:
                next_pending.remove(candidate)
    elif status in (AgentStatus.SKIPPED, AgentStatus.FAILED):
        for candidate in (node_id, *aliases):
            if candidate in next_pending:
                next_pending.remove(candidate)

    if "ground_transport_research" in next_pending:
        train_done = (agent_statuses.get("train_research_agent") or {}).get("status") != "pending"
        bus_done = (agent_statuses.get("bus_research_agent") or {}).get("status") != "pending"
        if train_done and bus_done:
            next_pending.remove("ground_transport_research")

    return new_completed, next_pending


def _record_node_failure(
    *,
    agent_id: str,
    display_name: str,
    implemented: bool,
    node_id: str,
    started_at: datetime,
    error_type: str,
    raw_error: str,
    on_status_change: Optional[StatusChangeCallback],
) -> TripState:
    completed_at = datetime.now(timezone.utc)
    safe_error = sanitize_sensitive_text(raw_error) or error_type
    logger.warning("Graph node '%s' failed (%s): %s", node_id, error_type, safe_error)

    failed_record = AgentExecutionRecord(
        agent_id=agent_id,
        display_name=display_name,
        status=AgentStatus.FAILED,
        implemented=implemented,
        started_at=started_at,
        completed_at=completed_at,
        error=safe_error,
    )
    if on_status_change is not None:
        on_status_change(agent_id, failed_record)

    error_category, is_critical = classify_agent_failure(agent_id, error_type)
    error_entry = AgentErrorRecord(
        agent_id=agent_id,
        error_type=error_type,
        message=safe_error,
        error_category=error_category,
        is_critical=is_critical,
        node_id=node_id,
        timestamp=completed_at,
    ).model_dump(mode="json")

    return {
        "current_node": node_id,
        "agent_statuses": {agent_id: failed_record.model_dump(mode="json")},
        "errors": [error_entry],
    }


def create_agent_node(
    agent_id: str,
    *,
    agent_registry: Optional[AgentRegistry] = None,
    node_name: Optional[str] = None,
    on_status_change: Optional[StatusChangeCallback] = None,
) -> AgentNodeCallable:
    """Create a concurrency-safe LangGraph async node returning partial state updates."""
    resolved_node_id = node_name or agent_id

    async def agent_node(state: TripState) -> TripState:
        started_at = datetime.now(timezone.utc)
        wf_id = state.get("request_id")
        ctx_tokens = bind_request_context(workflow_id=str(wf_id)) if wf_id else {}
        try:
            registry = agent_registry or get_agent_registry()

            try:
                agent = registry.get(agent_id)
            except AgentNotFoundError as exc:
                return _record_node_failure(
                    agent_id=agent_id,
                    display_name=agent_id,
                    implemented=False,
                    node_id=resolved_node_id,
                    started_at=started_at,
                    error_type="AgentNotFoundError",
                    raw_error=str(exc),
                    on_status_change=on_status_change,
                )

            running_record = AgentExecutionRecord(
                agent_id=agent.agent_id,
                display_name=agent.display_name,
                status=AgentStatus.RUNNING,
                implemented=agent.implemented,
                started_at=started_at,
                message=f"{agent.display_name} is running.",
            )
            if on_status_change is not None:
                on_status_change(agent.agent_id, running_record)

            running_statuses = dict(state.get("agent_statuses") or {})
            running_statuses[agent.agent_id] = running_record.model_dump(mode="json")
            running_state: TripState = {
                **state,
                "current_node": resolved_node_id,
                "agent_statuses": running_statuses,
            }

            try:
                output: AgentOutput = await agent.execute(running_state)
            except Exception as exc:
                return _record_node_failure(
                    agent_id=agent.agent_id,
                    display_name=agent.display_name,
                    implemented=agent.implemented,
                    node_id=resolved_node_id,
                    started_at=started_at,
                    error_type=type(exc).__name__,
                    raw_error=f"{type(exc).__name__}: {exc}",
                    on_status_change=on_status_change,
                )

            final_record = _sanitize_execution_record(output.execution_record, started_at)
            if on_status_change is not None:
                on_status_change(agent.agent_id, final_record)

            final_record_dict = final_record.model_dump(mode="json")
            effective_statuses = dict(running_statuses)
            effective_statuses[agent.agent_id] = final_record_dict

            safe_updates: Dict[str, Any] = {
                key: _sanitize_nested_strings(val)
                for key, val in output.state_updates.items()
                if key not in _PROTECTED_STATE_KEYS
            }
            safe_updates, guardrail_warnings = apply_domain_input_guardrails(safe_updates)

            new_errors: List[Dict[str, Any]] = []
            for err in output.errors:
                err_cat, err_crit = classify_agent_failure(agent.agent_id, err.error_type)
                sanitized_err = err.model_copy(
                    update={
                        "message": sanitize_sensitive_text(err.message) or err.error_type,
                        "error_category": err_cat,
                        "is_critical": err_crit,
                        "node_id": resolved_node_id,
                    }
                )
                new_errors.append(sanitized_err.model_dump(mode="json"))

            if output.status == AgentStatus.FAILED and not output.errors:
                err_cat, err_crit = classify_agent_failure(agent.agent_id, "AgentExecutionFailed")
                new_errors.append(
                    AgentErrorRecord(
                        agent_id=agent.agent_id,
                        error_type="AgentExecutionFailed",
                        message=final_record.error or f"{agent.display_name} failed.",
                        error_category=err_cat,
                        is_critical=err_crit,
                        node_id=resolved_node_id,
                        timestamp=final_record.completed_at or datetime.now(timezone.utc),
                    ).model_dump(mode="json")
                )

            duration_ms = round(
                (datetime.now(timezone.utc) - started_at).total_seconds() * 1000.0, 2
            )
            log_structured_event(
                logger,
                logging.WARNING if output.status == AgentStatus.FAILED else logging.INFO,
                "agent_node_completed",
                (
                    f"Graph node '{resolved_node_id}' recorded failure for '{agent.agent_id}': "
                    f"{final_record.error or 'unknown error'}"
                    if output.status == AgentStatus.FAILED
                    else f"Graph node '{resolved_node_id}' finished with status '{output.status.value}'"
                ),
                node_id=resolved_node_id,
                agent_id=agent.agent_id,
                agent_status=output.status.value,
                duration_ms=duration_ms,
                error_count=len(new_errors),
            )

            new_warnings = _extract_domain_warnings(agent.agent_id, safe_updates)
            for gw in guardrail_warnings:
                prefixed = f"[{agent.agent_id}] {gw}"
                if prefixed not in new_warnings:
                    new_warnings.append(prefixed)
            prev_pending = list(state.get("pending_steps") or [])
            new_completed, next_pending = _compute_step_progress_deltas(
                agent.agent_id,
                resolved_node_id,
                output.status,
                prev_pending,
                effective_statuses,
            )

            delta: Dict[str, Any] = {
                **safe_updates,
                "current_node": resolved_node_id,
                "agent_statuses": {agent.agent_id: final_record_dict},
            }
            if new_errors:
                delta["errors"] = new_errors
            if new_warnings:
                delta["warnings"] = new_warnings
            if new_completed:
                delta["completed_steps"] = new_completed
            if next_pending != prev_pending:
                delta["pending_steps"] = next_pending

            return delta  # type: ignore[return-value]
        finally:
            if ctx_tokens:
                reset_request_context(ctx_tokens)

    agent_node.__name__ = f"{resolved_node_id}_node"
    return agent_node


def build_operational_agent_nodes(
    agent_registry: Optional[AgentRegistry] = None,
    *,
    on_status_change: Optional[StatusChangeCallback] = None,
) -> Dict[str, AgentNodeCallable]:
    """Build LangGraph node callables for all implemented operational agents.

    Explicitly excludes unimplemented placeholders such as `final_response_agent`.
    """
    registry = agent_registry or get_agent_registry()
    nodes: Dict[str, AgentNodeCallable] = {}

    for agent in registry.list_all():
        if agent.agent_id in EXCLUDED_PLACEHOLDER_AGENT_IDS:
            continue
        if not agent.implemented:
            continue
        nodes[agent.agent_id] = create_agent_node(
            agent.agent_id,
            agent_registry=registry,
            node_name=agent.agent_id,
            on_status_change=on_status_change,
        )
    return nodes

