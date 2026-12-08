from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Callable, Optional

from pydantic import BaseModel

from app.services.providers.exceptions import ProviderError, ProviderErrorCategory


class ProviderStatus(str, Enum):
    """Operational availability status of a registered provider."""

    CONFIGURED_UNVERIFIED = "configured_unverified"
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNAVAILABLE = "unavailable"
    MISSING_CREDENTIALS = "missing_credentials"
    DISABLED = "disabled"


class CircuitBreakerState(str, Enum):
    """Circuit breaker lifecycle states."""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class ProviderHealthState(BaseModel):
    """Health telemetry tracked per provider without exposing credentials."""

    provider_id: str
    status: ProviderStatus
    credentials_configured: bool
    verified_live: bool = False
    circuit_state: CircuitBreakerState = CircuitBreakerState.CLOSED
    consecutive_failures: int = 0
    total_requests: int = 0
    total_failures: int = 0
    last_latency_ms: Optional[float] = None
    last_checked_at: Optional[datetime] = None
    last_success_at: Optional[datetime] = None
    last_error_category: Optional[ProviderErrorCategory] = None
    last_error_message: Optional[str] = None
    cooldown_until: Optional[datetime] = None


class ProviderHealthTracker:
    """Maintains provider health transitions, circuit breaker state, and cooldown recovery."""

    def __init__(
        self,
        provider_id: str,
        initial_status: ProviderStatus,
        credentials_configured: bool,
        failure_threshold: int = 3,
        cooldown_seconds: int = 60,
        max_cooldown_seconds: int = 600,
        now_fn: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self._failure_threshold = max(1, failure_threshold)
        self._cooldown_seconds = max(1, cooldown_seconds)
        self._max_cooldown_seconds = max(self._cooldown_seconds, max_cooldown_seconds)
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        self._state = ProviderHealthState(
            provider_id=provider_id,
            status=initial_status,
            credentials_configured=credentials_configured,
            verified_live=False,
        )

    @property
    def state(self) -> ProviderHealthState:
        return self._state.model_copy()

    def record_latency(self, latency_ms: float) -> None:
        """Record latest upstream response latency without altering status."""
        self._state = self._state.model_copy(
            update={"last_latency_ms": round(float(latency_ms), 2)}
        )

    def record_verified_success(
        self,
        latency_ms: Optional[float] = None,
    ) -> ProviderHealthState:
        """Mark provider healthy and close circuit breaker after a verified live call."""
        now = self._now_fn()
        self._state = ProviderHealthState(
            provider_id=self._state.provider_id,
            status=ProviderStatus.HEALTHY,
            credentials_configured=self._state.credentials_configured,
            verified_live=True,
            circuit_state=CircuitBreakerState.CLOSED,
            consecutive_failures=0,
            total_requests=self._state.total_requests + 1,
            total_failures=self._state.total_failures,
            last_latency_ms=(
                round(float(latency_ms), 2)
                if latency_ms is not None
                else self._state.last_latency_ms
            ),
            last_checked_at=now,
            last_success_at=now,
            last_error_category=None,
            last_error_message=None,
            cooldown_until=None,
        )
        return self.state

    def record_failure(self, error: ProviderError) -> ProviderHealthState:
        """Update health state and circuit breaker following a classified provider error."""
        now = self._now_fn()
        failures = self._state.consecutive_failures + 1
        cooldown: Optional[datetime] = None
        next_circuit = CircuitBreakerState.CLOSED

        raw_retry_after = error.metadata.get("retry_after_seconds")
        retry_after_sec: Optional[float] = None
        if isinstance(raw_retry_after, (int, float)) and raw_retry_after > 0:
            retry_after_sec = float(raw_retry_after)

        if error.category == ProviderErrorCategory.CONFIGURATION:
            next_status = ProviderStatus.MISSING_CREDENTIALS
        elif error.category == ProviderErrorCategory.AUTHENTICATION:
            next_status = ProviderStatus.UNAVAILABLE
            next_circuit = CircuitBreakerState.OPEN
            cooldown = now + timedelta(
                seconds=min(self._cooldown_seconds * 5, max(self._max_cooldown_seconds, self._cooldown_seconds * 5))
            )
        elif error.category == ProviderErrorCategory.RATE_LIMIT and retry_after_sec is not None:
            next_status = ProviderStatus.UNAVAILABLE
            next_circuit = CircuitBreakerState.OPEN
            bounded = min(retry_after_sec, float(self._max_cooldown_seconds))
            cooldown = now + timedelta(seconds=bounded)
        elif failures >= self._failure_threshold:
            next_status = ProviderStatus.UNAVAILABLE
            next_circuit = CircuitBreakerState.OPEN
            backoff_factor = 2 ** min(failures - self._failure_threshold, 4)
            bounded_cooldown = min(self._cooldown_seconds * backoff_factor, self._max_cooldown_seconds)
            cooldown = now + timedelta(seconds=bounded_cooldown)
        else:
            next_status = ProviderStatus.DEGRADED

        safe_err_msg = (
            f"{error.category.value} (HTTP {error.status_code})"
            if error.status_code is not None
            else error.category.value
        )

        self._state = ProviderHealthState(
            provider_id=self._state.provider_id,
            status=next_status,
            credentials_configured=self._state.credentials_configured,
            verified_live=False,
            circuit_state=next_circuit,
            consecutive_failures=failures,
            total_requests=self._state.total_requests + 1,
            total_failures=self._state.total_failures + 1,
            last_latency_ms=self._state.last_latency_ms,
            last_checked_at=now,
            last_success_at=self._state.last_success_at,
            last_error_category=error.category,
            last_error_message=safe_err_msg,
            cooldown_until=cooldown,
        )
        return self.state

    def is_eligible_for_attempt(self) -> bool:
        """Return whether provider can be attempted in fallback order."""
        if self._state.status in (ProviderStatus.DISABLED, ProviderStatus.MISSING_CREDENTIALS):
            return False
        if self._state.circuit_state == CircuitBreakerState.OPEN or (
            self._state.status == ProviderStatus.UNAVAILABLE and self._state.cooldown_until
        ):
            if self._state.cooldown_until is None:
                return False
            return self._now_fn() >= self._state.cooldown_until
        return True

    def acquire_circuit_permit(self) -> bool:
        """Check circuit state and transition expired open circuits to half-open for probe."""
        if not self.is_eligible_for_attempt():
            return False
        if self._state.circuit_state == CircuitBreakerState.OPEN:
            self._state = self._state.model_copy(
                update={"circuit_state": CircuitBreakerState.HALF_OPEN}
            )
        return True

