import logging
import time
from typing import Callable, Dict, List, Mapping, Optional, Sequence, Tuple, TypeVar

import httpx

from app.core.logging_config import log_structured_event
from app.core.monitoring import get_api_metrics
from app.graph.agent_nodes import sanitize_sensitive_text
from app.services.llm.base import (
    BaseLLMProviderAdapter,
    IntentExtractionError,
    IntentModelOutputError,
    LLMCompletionResult,
    LLMConfigurationError,
    LLMContextOverflowError,
    LLMProviderAttempt,
    LLMRateLimitError,
    LLMTimeoutError,
    LLMUnavailableError,
)
from app.services.llm.context_budget import (
    ContextBudgetConfig,
    ContextMessageValidationError,
    prepare_messages_for_budget,
    validate_and_copy_messages,
)
from app.services.llm.providers import (
    GeminiLLMAdapter,
    GroqLLMAdapter,
    OpenRouterLLMAdapter,
    resolve_cloud_llm_configs,
    resolve_context_budget_config,
)
from app.services.providers.exceptions import (
    ProviderAuthenticationError,
    ProviderError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from app.services.providers.registry import ProviderRegistry, get_provider_registry

logger = logging.getLogger(__name__)

T = TypeVar("T")


class LLMGateway:
    """Centralized provider-agnostic gateway enforcing sequential cloud fallback:
    1. OpenRouter (primary)
    2. Google Gemini API (fallback)
    3. Groq API (backup)
    """

    def __init__(
        self,
        adapters: Optional[Sequence[BaseLLMProviderAdapter]] = None,
        *,
        provider_registry: Optional[ProviderRegistry] = None,
        transports: Optional[Mapping[str, httpx.AsyncBaseTransport]] = None,
        env_override: Optional[Mapping[str, str]] = None,
        context_budget_config: Optional[ContextBudgetConfig] = None,
    ) -> None:
        self._provider_registry = provider_registry
        if adapters is not None:
            self._adapters: Optional[List[BaseLLMProviderAdapter]] = list(adapters)
        else:
            self._adapters = None
        self._transports = dict(transports or {})
        self._env_override = env_override
        self._explicit_context_budget_config = context_budget_config

    def _build_default_adapters(self) -> List[BaseLLMProviderAdapter]:
        configs = resolve_cloud_llm_configs(env_override=self._env_override)
        return [
            OpenRouterLLMAdapter(
                configs.openrouter,
                transport=self._transports.get("openrouter"),
            ),
            GeminiLLMAdapter(
                configs.gemini,
                transport=self._transports.get("gemini"),
            ),
            GroqLLMAdapter(
                configs.groq,
                transport=self._transports.get("groq"),
            ),
        ]

    def _get_adapters(self) -> List[BaseLLMProviderAdapter]:
        if self._adapters is not None:
            return self._adapters
        return self._build_default_adapters()

    def _get_registry(self) -> Optional[ProviderRegistry]:
        if self._provider_registry is not None:
            return self._provider_registry
        if self._env_override is not None or self._adapters is not None:
            return None
        try:
            return get_provider_registry()
        except Exception:
            return None

    def _acquire_registry_permit(self, adapter: BaseLLMProviderAdapter) -> Tuple[bool, Optional[str]]:
        registry = self._get_registry()
        if registry is None:
            return True, None
        try:
            provider = registry.get(adapter.registry_id)
        except Exception:
            return True, None
        if provider.acquire_circuit_permit():
            return True, None
        health = provider.get_health()
        cooldown_iso = health.cooldown_until.isoformat() if health.cooldown_until else None
        return False, cooldown_iso

    def _record_registry_outcome(
        self,
        adapter: BaseLLMProviderAdapter,
        *,
        success: bool,
        error: Optional[IntentExtractionError] = None,
        latency_ms: Optional[float] = None,
    ) -> None:
        registry = self._get_registry()
        if registry is None:
            return
        try:
            provider = registry.get(adapter.registry_id)
        except Exception:
            return

        if success:
            provider.record_verified_success(latency_ms=latency_ms)
            return

        if isinstance(error, LLMTimeoutError):
            prov_err: ProviderError = ProviderTimeoutError(
                provider.provider_id, timeout_seconds=30.0
            )
        elif isinstance(error, LLMRateLimitError):
            prov_err = ProviderRateLimitError(
                provider.provider_id,
                retry_after_seconds=getattr(error, "retry_after_seconds", None),
            )
        elif isinstance(error, LLMUnavailableError) and not error.retryable:
            prov_err = ProviderAuthenticationError(
                provider.provider_id, message=error.safe_message, status_code=401
            )
        elif isinstance(error, LLMUnavailableError):
            prov_err = ProviderUnavailableError(provider.provider_id, message=error.safe_message)
        else:
            prov_err = ProviderError(
                provider_id=provider.provider_id,
                message=error.safe_message if error else "LLM failure",
            )
        provider.record_failure(prov_err)

    def preferred_provider_meta(self) -> Tuple[str, str]:
        """Return (provider_id, model_id) of the first configured adapter, or ('llm', 'unconfigured')."""
        for adapter in self._get_adapters():
            if adapter.is_configured():
                return adapter.provider_id, adapter.model_id
        adapters = self._get_adapters()
        if adapters:
            return adapters[0].provider_id, adapters[0].model_id
        return "llm", "unconfigured"

    async def complete_structured_json(
        self,
        messages: List[Dict[str, str]],
        parse_and_validate_fn: Callable[[str], T],
        *,
        temperature: float = 0.0,
        max_tokens: int = 1200,
    ) -> Tuple[T, LLMCompletionResult]:
        """Invoke configured cloud LLM providers in sequential fallback order until valid output succeeds."""
        try:
            validate_and_copy_messages(messages)
        except ContextMessageValidationError as exc:
            raise IntentExtractionError(
                str(exc),
                status_code=400,
                category="validation_error",
                retryable=False,
            ) from exc

        adapters = self._get_adapters()
        budget_config = self._explicit_context_budget_config or resolve_context_budget_config(
            env_override=self._env_override
        )
        attempts: List[LLMProviderAttempt] = []
        errors: List[Tuple[BaseLLMProviderAdapter, IntentExtractionError]] = []

        for idx, adapter in enumerate(adapters):
            if not adapter.enabled:
                attempts.append(
                    LLMProviderAttempt(
                        provider_id=adapter.provider_id,
                        model_id=adapter.model_id,
                        status="skipped",
                        error_category="disabled",
                        message=f"{adapter.display_name} is disabled.",
                    )
                )
                continue

            if not adapter.is_configured():
                attempts.append(
                    LLMProviderAttempt(
                        provider_id=adapter.provider_id,
                        model_id=adapter.model_id,
                        status="skipped",
                        error_category="missing_credentials",
                        message=f"{adapter.display_name} API key is not configured.",
                    )
                )
                continue

            permitted, cooldown_iso = self._acquire_registry_permit(adapter)
            if not permitted:
                msg = (
                    f"{adapter.display_name} circuit breaker is open until {cooldown_iso}."
                    if cooldown_iso
                    else f"{adapter.display_name} circuit breaker is open."
                )
                attempts.append(
                    LLMProviderAttempt(
                        provider_id=adapter.provider_id,
                        model_id=adapter.model_id,
                        status="skipped",
                        error_category="circuit_open",
                        message=msg,
                    )
                )
                errors.append(
                    (
                        adapter,
                        LLMUnavailableError(msg),
                    )
                )
                continue

            budget_result = prepare_messages_for_budget(
                messages,
                config=budget_config,
                provider_id=adapter.provider_id,
                completion_tokens=max_tokens,
            )
            if budget_result.overflowed:
                overflow_msg = (
                    budget_result.reduction_reason
                    or f"{adapter.display_name} context budget exceeded."
                )
                attempts.append(
                    LLMProviderAttempt(
                        provider_id=adapter.provider_id,
                        model_id=adapter.model_id,
                        status="skipped",
                        error_category="context_overflow",
                        message=overflow_msg,
                    )
                )
                errors.append((adapter, LLMContextOverflowError(overflow_msg)))
                continue

            prepared_messages = budget_result.to_messages()
            start = time.perf_counter()
            try:
                raw_content = await adapter.complete_json(
                    prepared_messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
                validated = parse_and_validate_fn(raw_content)
            except IntentExtractionError as exc:
                attempt_latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
                safe_msg = sanitize_sensitive_text(exc.safe_message) or exc.safe_message
                self._record_registry_outcome(adapter, success=False, error=exc)
                get_api_metrics().record_llm_outcome(
                    provider_id=adapter.provider_id,
                    success=False,
                    error_category=exc.category,
                    latency_ms=attempt_latency_ms,
                )
                log_structured_event(
                    logger,
                    logging.WARNING,
                    "llm_provider_failed",
                    f"LLM provider '{adapter.provider_id}' failed ({exc.category}): {safe_msg}",
                    provider_id=adapter.provider_id,
                    model_id=adapter.model_id,
                    error_category=exc.category,
                    duration_ms=attempt_latency_ms,
                )
                attempts.append(
                    LLMProviderAttempt(
                        provider_id=adapter.provider_id,
                        model_id=adapter.model_id,
                        status="failed",
                        error_category=exc.category,
                        message=safe_msg,
                    )
                )
                errors.append((adapter, exc))
                continue

            latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
            self._record_registry_outcome(adapter, success=True, latency_ms=latency_ms)
            attempts.append(
                LLMProviderAttempt(
                    provider_id=adapter.provider_id,
                    model_id=adapter.model_id,
                    status="succeeded",
                )
            )
            fallback_used = idx > 0 and any(
                a.status == "failed"
                or a.error_category in ("circuit_open", "context_overflow")
                for a in attempts[:-1]
            )
            get_api_metrics().record_llm_outcome(
                provider_id=adapter.provider_id,
                success=True,
                fallback_used=fallback_used,
                latency_ms=latency_ms,
            )
            log_structured_event(
                logger,
                logging.INFO,
                "llm_provider_succeeded",
                f"LLM provider '{adapter.provider_id}' completed structured JSON ({latency_ms}ms)",
                provider_id=adapter.provider_id,
                model_id=adapter.model_id,
                fallback_used=fallback_used,
                duration_ms=latency_ms,
            )
            return (
                validated,
                LLMCompletionResult(
                    provider_id=adapter.provider_id,
                    model_id=adapter.model_id,
                    content=raw_content,
                    fallback_used=fallback_used,
                    attempts=attempts,
                    context_reduced=budget_result.context_reduced,
                    original_estimated_tokens=budget_result.original_estimated_tokens,
                    final_estimated_tokens=budget_result.final_estimated_tokens,
                    available_input_budget=budget_result.available_input_budget,
                    reduction_reason=budget_result.reduction_reason,
                    omitted_content_categories=list(budget_result.omitted_content_categories),
                ),
            )

        if not errors:
            raise LLMConfigurationError(
                "No cloud LLM provider is configured. Set GEMINI_API_KEY (primary), "
                "GROQ_API_KEY (fallback), or OPENROUTER_API_KEY (backup)."
            )

        # Single provider error preserves its exact error class cleanly
        if len(errors) == 1:
            raise errors[0][1]

        categories = {err.category for _, err in errors}
        last_err = errors[-1][1]
        summary_parts = [f"{adp.provider_id}: {err.safe_message}" for adp, err in errors]
        combined_msg = sanitize_sensitive_text(
            "All configured cloud LLM providers failed (" + "; ".join(summary_parts) + ")."
        ) or "All configured cloud LLM providers failed."

        if categories == {"context_overflow"}:
            raise LLMContextOverflowError(combined_msg)
        if categories.issubset({"invalid_json", "validation_error"}):
            raise IntentModelOutputError(
                combined_msg,
                category=last_err.category,
            )
        if categories == {"timeout"}:
            raise LLMTimeoutError(combined_msg)
        if categories == {"rate_limit"}:
            raise LLMRateLimitError(combined_msg)
        raise LLMUnavailableError(combined_msg)

