from abc import ABC
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Tuple

from app.agents.models import (
    AgentCapabilityMetadata,
    AgentErrorRecord,
    AgentExecutionRecord,
    AgentOutput,
    AgentStatus,
)
from app.services.providers.config import ProviderCategory


class AgentExecutionError(Exception):
    """Error raised by an agent when execution fails while preserving partial state updates."""

    def __init__(
        self,
        message: str,
        state_updates: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.state_updates = state_updates or {}


class BaseAgent(ABC):
    """Common contract for all TripMate AI research, synthesis, and validation agents."""

    agent_id: str
    display_name: str
    description: str
    implemented: bool = False
    required_state_fields: Tuple[str, ...] = ()
    output_state_fields: Tuple[str, ...] = ()
    provider_categories: Tuple[ProviderCategory, ...] = ()

    def to_metadata(self) -> AgentCapabilityMetadata:
        """Return immutable registration metadata for this agent."""
        return AgentCapabilityMetadata(
            agent_id=self.agent_id,
            display_name=self.display_name,
            description=self.description,
            implemented=self.implemented,
            required_state_fields=self.required_state_fields,
            output_state_fields=self.output_state_fields,
            provider_categories=self.provider_categories,
        )

    def validate_inputs(self, state: Mapping[str, Any]) -> List[str]:
        """Return list of missing required state fields."""
        missing: List[str] = []
        for field in self.required_state_fields:
            if field not in state or state[field] is None:
                missing.append(field)
        return missing

    def should_skip(self, state: Mapping[str, Any]) -> Optional[str]:
        """Return skip reason if user preferences or state bypass this agent."""
        return None

    async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
        """Subclasses implement domain execution and return TripState field updates."""
        raise NotImplementedError(
            f"Agent '{self.agent_id}' is an unimplemented architecture placeholder."
        )

    async def execute(self, state: Mapping[str, Any]) -> AgentOutput:
        """Execute the agent with uniform status tracking, validation, and error handling."""
        now = datetime.now(timezone.utc)

        skip_reason = self.should_skip(state)
        if skip_reason is not None:
            record = AgentExecutionRecord(
                agent_id=self.agent_id,
                display_name=self.display_name,
                status=AgentStatus.SKIPPED,
                implemented=self.implemented,
                completed_at=now,
                message=skip_reason,
            )
            return AgentOutput(
                agent_id=self.agent_id,
                status=AgentStatus.SKIPPED,
                state_updates={},
                execution_record=record,
                errors=[],
            )

        if not self.implemented:
            record = AgentExecutionRecord(
                agent_id=self.agent_id,
                display_name=self.display_name,
                status=AgentStatus.PENDING,
                implemented=False,
                message="Architecture placeholder; execution scheduled for upcoming Phase 3 steps.",
            )
            return AgentOutput(
                agent_id=self.agent_id,
                status=AgentStatus.PENDING,
                state_updates={},
                execution_record=record,
                errors=[],
            )

        missing = self.validate_inputs(state)
        if missing:
            err_msg = f"Missing required state fields: {', '.join(missing)}."
            error_record = AgentErrorRecord(
                agent_id=self.agent_id,
                error_type="MissingStateInputs",
                message=err_msg,
                timestamp=now,
            )
            record = AgentExecutionRecord(
                agent_id=self.agent_id,
                display_name=self.display_name,
                status=AgentStatus.FAILED,
                implemented=self.implemented,
                started_at=now,
                completed_at=now,
                error=err_msg,
            )
            return AgentOutput(
                agent_id=self.agent_id,
                status=AgentStatus.FAILED,
                state_updates={},
                execution_record=record,
                errors=[error_record],
            )

        started_at = datetime.now(timezone.utc)
        try:
            updates = await self._run(state)
        except AgentExecutionError as exc:
            completed_at = datetime.now(timezone.utc)
            err_msg = str(exc) or type(exc).__name__
            error_record = AgentErrorRecord(
                agent_id=self.agent_id,
                error_type=type(exc).__name__,
                message=err_msg,
                timestamp=completed_at,
            )
            record = AgentExecutionRecord(
                agent_id=self.agent_id,
                display_name=self.display_name,
                status=AgentStatus.FAILED,
                implemented=self.implemented,
                started_at=started_at,
                completed_at=completed_at,
                error=err_msg,
            )
            return AgentOutput(
                agent_id=self.agent_id,
                status=AgentStatus.FAILED,
                state_updates=exc.state_updates,
                execution_record=record,
                errors=[error_record],
            )
        except Exception as exc:
            completed_at = datetime.now(timezone.utc)
            err_msg = f"{type(exc).__name__}: {exc}"
            error_record = AgentErrorRecord(
                agent_id=self.agent_id,
                error_type=type(exc).__name__,
                message=str(exc) or type(exc).__name__,
                timestamp=completed_at,
            )
            record = AgentExecutionRecord(
                agent_id=self.agent_id,
                display_name=self.display_name,
                status=AgentStatus.FAILED,
                implemented=self.implemented,
                started_at=started_at,
                completed_at=completed_at,
                error=err_msg,
            )
            return AgentOutput(
                agent_id=self.agent_id,
                status=AgentStatus.FAILED,
                state_updates={},
                execution_record=record,
                errors=[error_record],
            )

        completed_at = datetime.now(timezone.utc)
        record = AgentExecutionRecord(
            agent_id=self.agent_id,
            display_name=self.display_name,
            status=AgentStatus.COMPLETED,
            implemented=self.implemented,
            started_at=started_at,
            completed_at=completed_at,
            message=f"{self.display_name} completed.",
        )
        return AgentOutput(
            agent_id=self.agent_id,
            status=AgentStatus.COMPLETED,
            state_updates=updates,
            execution_record=record,
            errors=[],
        )

