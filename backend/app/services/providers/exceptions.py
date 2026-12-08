from enum import Enum
from typing import Any, Dict, Optional


class ProviderErrorCategory(str, Enum):
    """Standardized error classifications for API providers."""

    CONFIGURATION = "configuration"
    AUTHENTICATION = "authentication"
    TIMEOUT = "timeout"
    RATE_LIMIT = "rate_limit"
    NETWORK = "network"
    UPSTREAM_UNAVAILABLE = "upstream_unavailable"
    INVALID_RESPONSE = "invalid_response"
    NOT_IMPLEMENTED = "not_implemented"


class ProviderError(Exception):
    """Base structured exception for all provider failures."""

    def __init__(
        self,
        provider_id: str,
        message: str,
        category: ProviderErrorCategory = ProviderErrorCategory.UPSTREAM_UNAVAILABLE,
        retryable: bool = False,
        status_code: Optional[int] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.provider_id = provider_id
        self.category = category
        self.retryable = retryable
        self.status_code = status_code
        self.metadata = metadata or {}
        super().__init__(f"[{provider_id}] ({category.value}) {message}")


class ProviderNotFoundError(ProviderError):
    """Raised when a requested provider ID is not registered."""

    def __init__(self, provider_id: str) -> None:
        super().__init__(
            provider_id=provider_id,
            message="Provider is not registered.",
            category=ProviderErrorCategory.CONFIGURATION,
            retryable=False,
        )


class ProviderDisabledError(ProviderError):
    """Raised when a provider is explicitly disabled in configuration."""

    def __init__(self, provider_id: str) -> None:
        super().__init__(
            provider_id=provider_id,
            message="Provider is disabled.",
            category=ProviderErrorCategory.CONFIGURATION,
            retryable=False,
        )


class ProviderConfigurationError(ProviderError):
    """Raised when required provider configuration or credentials are missing."""

    def __init__(self, provider_id: str, message: str) -> None:
        super().__init__(
            provider_id=provider_id,
            message=message,
            category=ProviderErrorCategory.CONFIGURATION,
            retryable=False,
        )


class ProviderAuthenticationError(ProviderError):
    """Raised when a provider rejects authentication credentials."""

    def __init__(
        self,
        provider_id: str,
        message: str = "Authentication failed.",
        status_code: Optional[int] = 401,
    ) -> None:
        super().__init__(
            provider_id=provider_id,
            message=message,
            category=ProviderErrorCategory.AUTHENTICATION,
            retryable=False,
            status_code=status_code,
        )


class ProviderTimeoutError(ProviderError):
    """Raised when a provider request exceeds its configured timeout."""

    def __init__(
        self,
        provider_id: str,
        timeout_seconds: Optional[float] = None,
    ) -> None:
        detail = (
            f"Request timed out after {timeout_seconds}s."
            if timeout_seconds is not None
            else "Request timed out."
        )
        super().__init__(
            provider_id=provider_id,
            message=detail,
            category=ProviderErrorCategory.TIMEOUT,
            retryable=True,
            status_code=504,
        )


class ProviderRateLimitError(ProviderError):
    """Raised when a provider enforces a rate limit (HTTP 429)."""

    def __init__(
        self,
        provider_id: str,
        retry_after_seconds: Optional[float] = None,
    ) -> None:
        metadata = (
            {"retry_after_seconds": retry_after_seconds}
            if retry_after_seconds is not None
            else {}
        )
        super().__init__(
            provider_id=provider_id,
            message="Provider rate limit exceeded.",
            category=ProviderErrorCategory.RATE_LIMIT,
            retryable=True,
            status_code=429,
            metadata=metadata,
        )


class ProviderUnavailableError(ProviderError):
    """Raised when an upstream provider service is unreachable or returns 5xx."""

    def __init__(
        self,
        provider_id: str,
        message: str = "Upstream provider is temporarily unavailable.",
        status_code: Optional[int] = 503,
    ) -> None:
        super().__init__(
            provider_id=provider_id,
            message=message,
            category=ProviderErrorCategory.UPSTREAM_UNAVAILABLE,
            retryable=True,
            status_code=status_code,
        )


class ProviderCircuitOpenError(ProviderError):
    """Raised when a provider circuit breaker is open during its cooldown period."""

    def __init__(
        self,
        provider_id: str,
        cooldown_until: Optional[str] = None,
    ) -> None:
        detail = (
            f"Circuit breaker is open until {cooldown_until}."
            if cooldown_until
            else "Circuit breaker is open due to repeated upstream failures."
        )
        super().__init__(
            provider_id=provider_id,
            message=detail,
            category=ProviderErrorCategory.UPSTREAM_UNAVAILABLE,
            retryable=False,
            status_code=503,
            metadata={"circuit_state": "open", "cooldown_until": cooldown_until},
        )


def classify_exception(provider_id: str, exc: Exception) -> ProviderError:
    """Map an arbitrary exception into a standardized, retry-aware ProviderError."""
    if isinstance(exc, ProviderError):
        return exc

    if isinstance(exc, TimeoutError):
        return ProviderTimeoutError(provider_id=provider_id)

    status_code = getattr(getattr(exc, "response", None), "status_code", None)
    if status_code in (401, 403):
        return ProviderAuthenticationError(provider_id=provider_id, status_code=status_code)
    if status_code == 429:
        return ProviderRateLimitError(provider_id=provider_id)
    if isinstance(status_code, int) and status_code >= 500:
        return ProviderUnavailableError(provider_id=provider_id, status_code=status_code)

    return ProviderError(
        provider_id=provider_id,
        message=type(exc).__name__,
        category=ProviderErrorCategory.NETWORK,
        retryable=True,
    )

