from abc import ABC, abstractmethod
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field

LLMProviderId = Literal["gemini", "groq", "openrouter"]


class LLMProviderAttempt(BaseModel):
    """Secret-free telemetry for an individual provider attempt."""

    provider_id: str
    model_id: str
    status: Literal["succeeded", "failed", "skipped"]
    error_category: Optional[str] = None
    message: Optional[str] = None


class LLMCompletionResult(BaseModel):
    """Normalized completion metadata returned by LLMGateway."""

    provider_id: str
    model_id: str
    content: str
    fallback_used: bool = False
    attempts: List[LLMProviderAttempt] = Field(default_factory=list)
    context_reduced: bool = False
    original_estimated_tokens: Optional[int] = None
    final_estimated_tokens: Optional[int] = None
    available_input_budget: Optional[int] = None
    reduction_reason: Optional[str] = None
    omitted_content_categories: List[str] = Field(default_factory=list)


class IntentExtractionError(Exception):
    """Base error for LLM operations with safe HTTP status and category metadata."""

    status_code: int = 500
    category: str = "internal_error"
    retryable: bool = False

    def __init__(
        self,
        message: str,
        *,
        status_code: Optional[int] = None,
        category: Optional[str] = None,
        retryable: Optional[bool] = None,
    ) -> None:
        from app.graph.agent_nodes import sanitize_sensitive_text

        safe_message = sanitize_sensitive_text(message) or "LLM request failed."
        super().__init__(safe_message)
        if status_code is not None:
            self.status_code = status_code
        if category is not None:
            self.category = category
        if retryable is not None:
            self.retryable = retryable
        self.safe_message = safe_message


class LLMConfigurationError(IntentExtractionError):
    status_code = 503
    category = "configuration"
    retryable = False


class LLMUnavailableError(IntentExtractionError):
    status_code = 503
    category = "unavailable"
    retryable = True


class LLMTimeoutError(IntentExtractionError):
    status_code = 504
    category = "timeout"
    retryable = True


class LLMRateLimitError(IntentExtractionError):
    status_code = 429
    category = "rate_limit"
    retryable = True

    def __init__(
        self,
        message: str,
        *,
        retry_after_seconds: Optional[float] = None,
    ) -> None:
        self.retry_after_seconds = retry_after_seconds
        super().__init__(message)


class LLMUpstreamError(IntentExtractionError):
    status_code = 502
    category = "upstream_error"
    retryable = True


class LLMContextOverflowError(IntentExtractionError):
    """Raised when prompt exceeds context window or upstream rejects due to context length."""

    status_code = 413
    category = "context_overflow"
    retryable = False


class IntentModelOutputError(IntentExtractionError):
    """Raised when LLM output is malformed JSON or fails Pydantic validation."""

    status_code = 502
    category = "invalid_json"
    retryable = False


class BaseLLMProviderAdapter(ABC):
    """Provider-agnostic interface implemented by cloud LLM adapters."""

    provider_id: str
    registry_id: str
    display_name: str
    default_model_id: str

    @property
    @abstractmethod
    def model_id(self) -> str:
        """Configured model identifier for this provider."""

    @property
    @abstractmethod
    def enabled(self) -> bool:
        """Whether this provider is enabled via configuration."""

    @abstractmethod
    def is_configured(self) -> bool:
        """Return True if required credentials and endpoint settings are present."""

    @abstractmethod
    async def complete_json(
        self,
        messages: List[Dict[str, str]],
        *,
        temperature: float = 0.0,
        max_tokens: int = 1200,
    ) -> str:
        """Execute a chat/generation request requesting JSON text output."""

