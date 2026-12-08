from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

from app.services.providers.config import ProviderCategory


class AgentStatus(str, Enum):
    """Lifecycle status of an individual TripMate AI agent."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"


class AgentCapabilityMetadata(BaseModel):
    """Static metadata describing a registered agent's contract and dependencies."""

    agent_id: str
    display_name: str
    description: str
    implemented: bool = False
    required_state_fields: Tuple[str, ...] = ()
    output_state_fields: Tuple[str, ...] = ()
    provider_categories: Tuple[ProviderCategory, ...] = ()


class AgentExecutionRecord(BaseModel):
    """Runtime execution status record stored per agent in TripState."""

    agent_id: str
    display_name: str
    status: AgentStatus = AgentStatus.PENDING
    implemented: bool = False
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    message: Optional[str] = None
    error: Optional[str] = None


class AgentErrorRecord(BaseModel):
    """Structured error entry produced during agent validation or execution."""

    agent_id: str
    error_type: str
    message: str
    error_category: str = "agent_execution"
    is_critical: bool = False
    node_id: Optional[str] = None
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class AgentOutput(BaseModel):
    """Standardized output contract returned by BaseAgent.execute()."""

    agent_id: str
    status: AgentStatus
    state_updates: Dict[str, Any] = Field(default_factory=dict)
    execution_record: AgentExecutionRecord
    errors: List[AgentErrorRecord] = Field(default_factory=list)

