from abc import ABC
from datetime import datetime
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional

from pydantic import BaseModel, Field

from app.services.providers.config import ProviderCategory, ProviderDefinition
from app.services.providers.exceptions import ProviderError, classify_exception
from app.services.providers.health import (
    ProviderHealthState,
    ProviderHealthTracker,
    ProviderStatus,
)

if TYPE_CHECKING:
    from app.services.providers.resilience import (
        ProviderResilienceConfig,
        ProviderResponseCache,
    )


class ProviderRequestMetadata(BaseModel):
    """Non-secret metadata attached to outbound provider calls."""

    request_id: str
    provider_id: str
    category: ProviderCategory
    attempt: int = 1
    timeout_seconds: float
    correlation_id: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)


class ProviderConfigValidation(BaseModel):
    """Validation report for a provider's configuration and credential presence."""

    provider_id: str
    valid: bool
    enabled: bool
    requires_credentials: bool
    credentials_configured: bool
    missing_env_vars: List[str] = Field(default_factory=list)
    present_env_vars: List[str] = Field(default_factory=list)
    issues: List[str] = Field(default_factory=list)


class ProviderPublicSummary(BaseModel):
    """Secret-free provider status snapshot safe for API responses and logs."""

    provider_id: str
    display_name: str
    category: ProviderCategory
    secondary_categories: List[ProviderCategory] = Field(default_factory=list)
    enabled: bool
    priority: int
    timeout_seconds: float
    max_retries: int
    requires_credentials: bool
    credentials_configured: bool
    status: ProviderStatus
    verified_live: bool
    missing_env_vars: List[str] = Field(default_factory=list)
    capabilities: List[str] = Field(default_factory=list)
    notes: str = ""


class BaseProvider(ABC):
    """Common provider contract encapsulating configuration, health, and error semantics."""

    def __init__(
        self,
        definition: ProviderDefinition,
        credentials: Optional[Dict[str, str]] = None,
        *,
        circuit_failure_threshold: int = 3,
        circuit_cooldown_seconds: int = 60,
        circuit_max_cooldown_seconds: int = 600,
        now_fn: Optional[Callable[[], datetime]] = None,
        resilience_config: Optional["ProviderResilienceConfig"] = None,
        response_cache: Optional["ProviderResponseCache"] = None,
    ) -> None:
        self.definition = definition
        # Stored privately and excluded from summaries, reprs, and exceptions.
        self._credentials: Dict[str, str] = dict(credentials or {})
        self.resilience_config = resilience_config
        self._response_cache = response_cache

        validation = self.validate_configuration()
        if not definition.enabled:
            initial_status = ProviderStatus.DISABLED
        elif definition.requires_credentials and not validation.credentials_configured:
            initial_status = ProviderStatus.MISSING_CREDENTIALS
        else:
            # Configured credentials do not imply verified upstream availability.
            initial_status = ProviderStatus.CONFIGURED_UNVERIFIED

        self._health_tracker = ProviderHealthTracker(
            provider_id=definition.provider_id,
            initial_status=initial_status,
            credentials_configured=validation.credentials_configured,
            failure_threshold=circuit_failure_threshold,
            cooldown_seconds=circuit_cooldown_seconds,
            max_cooldown_seconds=circuit_max_cooldown_seconds,
            now_fn=now_fn,
        )

    def __repr__(self) -> str:
        return (
            f"<{self.__class__.__name__} id={self.provider_id!r} "
            f"category={self.category.value!r} status={self.get_health().status.value!r}>"
        )

    @property
    def provider_id(self) -> str:
        return self.definition.provider_id

    @property
    def display_name(self) -> str:
        return self.definition.display_name

    @property
    def category(self) -> ProviderCategory:
        return self.definition.category

    @property
    def is_enabled(self) -> bool:
        return self.definition.enabled

    @property
    def timeout_seconds(self) -> float:
        return self.definition.timeout_seconds

    def _get_credential(self, env_var_name: str) -> Optional[str]:
        """Protected accessor for future provider implementations inside backend only."""
        return self._credentials.get(env_var_name)

    def has_credentials(self) -> bool:
        """Return True if all required credentials are populated (or none are required)."""
        if not self.definition.requires_credentials:
            return True
        return all(
            bool(self._credentials.get(var)) for var in self.definition.required_env_vars
        )

    def validate_configuration(self) -> ProviderConfigValidation:
        """Validate timeout/retry policies and check required env var presence."""
        present = [
            var
            for var in (*self.definition.required_env_vars, *self.definition.optional_env_vars)
            if bool(self._credentials.get(var))
        ]
        missing = [
            var
            for var in self.definition.required_env_vars
            if not bool(self._credentials.get(var))
        ]
        issues: List[str] = []
        if not self.definition.enabled:
            issues.append("Provider is disabled via configuration.")
        if self.definition.requires_credentials and missing:
            issues.append(f"Missing required credentials: {', '.join(missing)}.")
        if self.definition.timeout_seconds <= 0:
            issues.append("Timeout must be greater than zero.")

        credentials_configured = not missing if self.definition.requires_credentials else True
        valid = self.definition.enabled and credentials_configured and self.definition.timeout_seconds > 0

        return ProviderConfigValidation(
            provider_id=self.definition.provider_id,
            valid=valid,
            enabled=self.definition.enabled,
            requires_credentials=self.definition.requires_credentials,
            credentials_configured=credentials_configured,
            missing_env_vars=missing,
            present_env_vars=present,
            issues=issues,
        )

    def get_health(self) -> ProviderHealthState:
        """Return current provider health telemetry."""
        return self._health_tracker.state

    def get_response_cache(self) -> Optional["ProviderResponseCache"]:
        """Return the shared read-only response cache attached to this provider, if any."""
        return self._response_cache

    def record_latency(self, latency_ms: float) -> None:
        """Record latest upstream latency cleanly."""
        self._health_tracker.record_latency(latency_ms)

    def record_verified_success(
        self,
        latency_ms: Optional[float] = None,
    ) -> ProviderHealthState:
        """Record a successful live upstream interaction."""
        return self._health_tracker.record_verified_success(latency_ms=latency_ms)

    def record_failure(self, error: ProviderError) -> ProviderHealthState:
        """Record a classified provider error for health & cooldown tracking."""
        return self._health_tracker.record_failure(error)

    def is_eligible_for_fallback(self) -> bool:
        """Return whether this provider can currently be attempted in fallback routing."""
        return self.definition.enabled and self._health_tracker.is_eligible_for_attempt()

    def acquire_circuit_permit(self) -> bool:
        """Acquire execution permit from circuit breaker, opening half-open probes on cooldown expiry."""
        return self.definition.enabled and self._health_tracker.acquire_circuit_permit()

    def is_retry_eligible(self, error: ProviderError, attempt: int) -> bool:
        """Determine whether an error is eligible for retry at the given attempt index."""
        policy = self.definition.retry_policy
        if attempt > policy.max_retries:
            return False
        if not error.retryable:
            return False
        return error.category in policy.retryable_categories

    def classify_error(self, exc: Exception) -> ProviderError:
        """Normalize an exception into a standardized ProviderError."""
        return classify_exception(self.definition.provider_id, exc)

    def build_request_metadata(
        self,
        request_id: str,
        attempt: int = 1,
        correlation_id: Optional[str] = None,
        **extra: Any,
    ) -> ProviderRequestMetadata:
        """Create standardized request metadata without exposing credentials."""
        return ProviderRequestMetadata(
            request_id=request_id,
            provider_id=self.definition.provider_id,
            category=self.definition.category,
            attempt=attempt,
            timeout_seconds=self.definition.timeout_seconds,
            correlation_id=correlation_id,
            metadata=extra,
        )

    def to_public_summary(self) -> ProviderPublicSummary:
        """Return secret-free public metadata and status for diagnostics."""
        validation = self.validate_configuration()
        health = self.get_health()
        return ProviderPublicSummary(
            provider_id=self.definition.provider_id,
            display_name=self.definition.display_name,
            category=self.definition.category,
            secondary_categories=list(self.definition.secondary_categories),
            enabled=self.definition.enabled,
            priority=self.definition.priority,
            timeout_seconds=self.definition.timeout_seconds,
            max_retries=self.definition.retry_policy.max_retries,
            requires_credentials=self.definition.requires_credentials,
            credentials_configured=validation.credentials_configured,
            status=health.status,
            verified_live=health.verified_live,
            missing_env_vars=validation.missing_env_vars,
            capabilities=list(self.definition.capabilities),
            notes=self.definition.notes,
        )

