from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from app.services.providers import (
    CircuitBreakerState,
    ProviderCategory,
    ProviderHealthState,
    ProviderPublicSummary,
    ProviderStatus,
    get_provider_registry,
)

router = APIRouter(prefix="/api/providers", tags=["providers"])


class ProviderRegistryResponse(BaseModel):
    """Secret-free summary of registered providers and discovery checks."""

    total: int
    providers: List[ProviderPublicSummary]
    unregistered_env_vars: List[str]


class ProviderHealthSummaryResponse(BaseModel):
    """Aggregated provider health summary without credentials."""

    total: int
    counts_by_status: Dict[str, int]
    circuit_open_count: int = 0
    cache_stats: Dict[str, Any] = Field(default_factory=dict)
    providers: Dict[str, ProviderHealthState]


@router.get("", response_model=ProviderRegistryResponse)
async def list_providers(
    category: Optional[ProviderCategory] = Query(
        default=None,
        description="Optional provider category filter.",
    ),
) -> ProviderRegistryResponse:
    """List registered providers and credential readiness (never exposes secrets)."""
    registry = get_provider_registry()
    summaries = registry.summarize(category=category)
    return ProviderRegistryResponse(
        total=len(summaries),
        providers=summaries,
        unregistered_env_vars=registry.discover_unregistered_env_vars(),
    )


@router.get("/health", response_model=ProviderHealthSummaryResponse)
async def get_providers_health() -> ProviderHealthSummaryResponse:
    """Return health telemetry, circuit-breaker counts, and cache stats without credentials."""
    registry = get_provider_registry()
    report = registry.get_health_report()
    counts: Dict[str, int] = {status.value: 0 for status in ProviderStatus}
    circuit_open_count = 0
    for state in report.values():
        counts[state.status.value] = counts.get(state.status.value, 0) + 1
        if state.circuit_state == CircuitBreakerState.OPEN:
            circuit_open_count += 1

    return ProviderHealthSummaryResponse(
        total=len(report),
        counts_by_status=counts,
        circuit_open_count=circuit_open_count,
        cache_stats=registry.response_cache.stats(),
        providers=report,
    )

