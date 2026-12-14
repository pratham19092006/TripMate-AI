import asyncio
import os
import random
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, Field

from app.core.config import (
    DEFAULT_GEMINI_BASE_URL,
    DEFAULT_GEMINI_CONTEXT_WINDOW,
    DEFAULT_GEMINI_MODEL_ID,
    DEFAULT_GROQ_BASE_URL,
    DEFAULT_GROQ_CONTEXT_WINDOW,
    DEFAULT_GROQ_MODEL_ID,
    DEFAULT_LLM_SAFETY_MARGIN_TOKENS,
    DEFAULT_OPENROUTER_BASE_URL,
    DEFAULT_OPENROUTER_CONTEXT_WINDOW,
    DEFAULT_OPENROUTER_MODEL_ID,
    ROOT_ENV_PATH,
)
from app.services.llm.context_budget import ContextBudgetConfig
from app.graph.agent_nodes import sanitize_sensitive_text
from app.services.llm.base import (
    BaseLLMProviderAdapter,
    LLMConfigurationError,
    LLMContextOverflowError,
    LLMRateLimitError,
    LLMTimeoutError,
    LLMUnavailableError,
    LLMUpstreamError,
)
from app.services.providers.config import (
    ProviderRetryPolicy,
    _is_valid_secret_value,
    load_env_map,
    resolve_enabled_override,
)
from app.services.providers.resilience import (
    build_httpx_timeout,
    compute_retry_delay_seconds,
    parse_retry_after_seconds,
)


_CONTEXT_OVERFLOW_MARKERS = (
    "context_length_exceeded",
    "maximum context length",
    "context window",
    "too many tokens",
    "reduce the length",
    "token limit",
    "prompt is too long",
    "request too large",
)


def _is_context_overflow_response(response: httpx.Response) -> bool:
    if response.status_code == 413:
        return True
    if response.status_code == 400:
        body_lower = (response.text or "").lower()
        return any(marker in body_lower for marker in _CONTEXT_OVERFLOW_MARKERS)
    return False


class LLMProviderConfig(BaseModel):
    """Runtime configuration for a single cloud LLM provider adapter."""

    provider_id: str
    api_key: Optional[str] = None
    base_url: str
    model_id: str
    timeout_seconds: float = Field(default=30.0, gt=0.0, le=120.0)
    connect_timeout_seconds: float = Field(default=5.0, gt=0.0, le=60.0)
    max_retries: int = Field(default=0, ge=0, le=5)
    retry_backoff_seconds: float = Field(default=0.5, ge=0.0, le=30.0)
    max_retry_wait_seconds: float = Field(default=5.0, ge=0.0, le=120.0)
    enabled: bool = True


class CloudLLMConfigSet(BaseModel):
    """Ordered cloud LLM configurations: Gemini (primary) -> Groq (fallback) -> OpenRouter (backup)."""

    gemini: LLMProviderConfig
    groq: LLMProviderConfig
    openrouter: LLMProviderConfig


def _load_merged_env(env_override: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    if env_override is not None:
        return {
            k: v.strip()
            for k, v in env_override.items()
            if _is_valid_secret_value(v)
        }

    env_map = load_env_map(ROOT_ENV_PATH)
    tracked_keys = (
        "GEMINI_API_KEY",
        "GEMINI_MODEL_ID",
        "GEMINI_BASE_URL",
        "GROQ_API_KEY",
        "GROQ_MODEL_ID",
        "GROQ_BASE_URL",
        "OPENROUTER_API_KEY",
        "OPENROUTER_MODEL_ID",
        "OPENROUTER_BASE_URL",
        "LLM_TIMEOUT_SECONDS",
        "LLM_CONNECT_TIMEOUT_SECONDS",
        "LLM_MAX_RETRIES",
        "LLM_RETRY_BACKOFF_SECONDS",
        "LLM_MAX_RETRY_WAIT_SECONDS",
        "PROVIDER_GEMINI_ENABLED",
        "PROVIDER_GROQ_ENABLED",
        "PROVIDER_OPENROUTER_ENABLED",
        "LLM_SAFETY_MARGIN_TOKENS",
        "LLM_MAX_INPUT_TOKENS",
        "OPENROUTER_CONTEXT_WINDOW",
        "GEMINI_CONTEXT_WINDOW",
        "GROQ_CONTEXT_WINDOW",
    )
    for key in tracked_keys:
        if key in os.environ:
            raw = os.environ.get(key)
            if not raw or not raw.strip() or not _is_valid_secret_value(raw):
                env_map.pop(key, None)
            else:
                env_map[key] = raw.strip()
    return env_map


def _parse_int_setting(
    env_map: Mapping[str, str],
    key: str,
    default: Optional[int],
    *,
    min_value: int,
) -> Optional[int]:
    raw = env_map.get(key)
    if raw is None or not str(raw).strip():
        return default
    try:
        parsed = int(str(raw).strip())
    except ValueError as exc:
        raise LLMConfigurationError(f"{key} must be a valid integer.") from exc
    if parsed < min_value:
        raise LLMConfigurationError(f"{key} must be >= {min_value}.")
    return parsed


def resolve_context_budget_config(
    env_override: Optional[Mapping[str, str]] = None,
) -> ContextBudgetConfig:
    """Resolve ContextBudgetConfig from environment using the shared LLM env loader."""
    env_map = _load_merged_env(env_override)
    safety_margin = _parse_int_setting(
        env_map,
        "LLM_SAFETY_MARGIN_TOKENS",
        DEFAULT_LLM_SAFETY_MARGIN_TOKENS,
        min_value=0,
    )
    max_input_cap = _parse_int_setting(
        env_map,
        "LLM_MAX_INPUT_TOKENS",
        None,
        min_value=1,
    )
    openrouter_win = _parse_int_setting(
        env_map,
        "OPENROUTER_CONTEXT_WINDOW",
        DEFAULT_OPENROUTER_CONTEXT_WINDOW,
        min_value=1,
    )
    gemini_win = _parse_int_setting(
        env_map,
        "GEMINI_CONTEXT_WINDOW",
        DEFAULT_GEMINI_CONTEXT_WINDOW,
        min_value=1,
    )
    groq_win = _parse_int_setting(
        env_map,
        "GROQ_CONTEXT_WINDOW",
        DEFAULT_GROQ_CONTEXT_WINDOW,
        min_value=1,
    )
    return ContextBudgetConfig(
        safety_margin_tokens=safety_margin if safety_margin is not None else DEFAULT_LLM_SAFETY_MARGIN_TOKENS,
        max_input_tokens_cap=max_input_cap,
        provider_context_windows={
            "openrouter": openrouter_win if openrouter_win is not None else DEFAULT_OPENROUTER_CONTEXT_WINDOW,
            "gemini": gemini_win if gemini_win is not None else DEFAULT_GEMINI_CONTEXT_WINDOW,
            "groq": groq_win if groq_win is not None else DEFAULT_GROQ_CONTEXT_WINDOW,
        },
    )


def resolve_cloud_llm_configs(
    env_override: Optional[Mapping[str, str]] = None,
) -> CloudLLMConfigSet:
    """Resolve Gemini, Groq, and OpenRouter configurations from environment without stale caching."""
    env_map = _load_merged_env(env_override)
    raw_timeout = env_map.get("LLM_TIMEOUT_SECONDS")
    try:
        timeout_seconds = float(raw_timeout) if raw_timeout is not None else 30.0
    except ValueError as exc:
        raise LLMConfigurationError("LLM_TIMEOUT_SECONDS must be a valid positive number.") from exc
    if timeout_seconds <= 0 or timeout_seconds > 120:
        raise LLMConfigurationError("LLM_TIMEOUT_SECONDS must be between 0 and 120.")

    raw_connect = env_map.get("LLM_CONNECT_TIMEOUT_SECONDS")
    try:
        connect_timeout = float(raw_connect) if raw_connect is not None else 5.0
    except ValueError:
        connect_timeout = 5.0
    connect_timeout = min(max(0.1, connect_timeout), timeout_seconds)

    raw_retries = env_map.get("LLM_MAX_RETRIES")
    try:
        max_retries = max(0, min(5, int(raw_retries))) if raw_retries is not None else 0
    except ValueError:
        max_retries = 0

    raw_backoff = env_map.get("LLM_RETRY_BACKOFF_SECONDS")
    try:
        retry_backoff = max(0.0, float(raw_backoff)) if raw_backoff is not None else 0.5
    except ValueError:
        retry_backoff = 0.5

    raw_max_wait = env_map.get("LLM_MAX_RETRY_WAIT_SECONDS")
    try:
        max_retry_wait = max(0.0, float(raw_max_wait)) if raw_max_wait is not None else 5.0
    except ValueError:
        max_retry_wait = 5.0

    gemini_key = env_map.get("GEMINI_API_KEY")
    groq_key = env_map.get("GROQ_API_KEY")
    if not _is_valid_secret_value(groq_key):
        alt_grok_key = env_map.get("GROK_API_KEY")
        if _is_valid_secret_value(alt_grok_key) and str(alt_grok_key).strip().startswith("gsk_"):
            groq_key = alt_grok_key
    openrouter_key = env_map.get("OPENROUTER_API_KEY")

    groq_enabled = resolve_enabled_override("groq", True, env_map)

    return CloudLLMConfigSet(
        gemini=LLMProviderConfig(
            provider_id="gemini",
            api_key=gemini_key if _is_valid_secret_value(gemini_key) else None,
            base_url=(env_map.get("GEMINI_BASE_URL") or DEFAULT_GEMINI_BASE_URL).rstrip("/"),
            model_id=env_map.get("GEMINI_MODEL_ID") or DEFAULT_GEMINI_MODEL_ID,
            timeout_seconds=timeout_seconds,
            connect_timeout_seconds=connect_timeout,
            max_retries=max_retries,
            retry_backoff_seconds=retry_backoff,
            max_retry_wait_seconds=max_retry_wait,
            enabled=resolve_enabled_override("gemini", True, env_map),
        ),
        groq=LLMProviderConfig(
            provider_id="groq",
            api_key=groq_key if _is_valid_secret_value(groq_key) else None,
            base_url=(env_map.get("GROQ_BASE_URL") or DEFAULT_GROQ_BASE_URL).rstrip("/"),
            model_id=env_map.get("GROQ_MODEL_ID") or DEFAULT_GROQ_MODEL_ID,
            timeout_seconds=timeout_seconds,
            connect_timeout_seconds=connect_timeout,
            max_retries=max_retries,
            retry_backoff_seconds=retry_backoff,
            max_retry_wait_seconds=max_retry_wait,
            enabled=groq_enabled,
        ),
        openrouter=LLMProviderConfig(
            provider_id="openrouter",
            api_key=openrouter_key if _is_valid_secret_value(openrouter_key) else None,
            base_url=(env_map.get("OPENROUTER_BASE_URL") or DEFAULT_OPENROUTER_BASE_URL).rstrip("/"),
            model_id=env_map.get("OPENROUTER_MODEL_ID") or DEFAULT_OPENROUTER_MODEL_ID,
            timeout_seconds=timeout_seconds,
            connect_timeout_seconds=connect_timeout,
            max_retries=max_retries,
            retry_backoff_seconds=retry_backoff,
            max_retry_wait_seconds=max_retry_wait,
            enabled=resolve_enabled_override("openrouter", True, env_map),
        ),
    )


def _validate_http_url(base_url: str, provider_label: str) -> str:
    parsed = urlparse(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise LLMConfigurationError(
            f"{provider_label} base URL must be a valid http:// or https:// URL."
        )
    return base_url.rstrip("/")


class _BaseCloudAdapter(BaseLLMProviderAdapter):
    """Shared HTTP error-classification and secret-redaction logic for cloud LLM providers."""

    def __init__(
        self,
        config: LLMProviderConfig,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        *,
        sleep_fn: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        rng: Optional[random.Random] = None,
    ) -> None:
        self.config = config
        self._transport = transport
        self._sleep_fn = sleep_fn
        self._rng = rng

    @property
    def model_id(self) -> str:
        return self.config.model_id

    @property
    def enabled(self) -> bool:
        return self.config.enabled

    def is_configured(self) -> bool:
        return bool(self.config.enabled and _is_valid_secret_value(self.config.api_key))

    def _scrub(self, text: str) -> str:
        cleaned = sanitize_sensitive_text(text) or text
        for secret in (self.config.api_key, self.config.base_url):
            if secret and secret in cleaned:
                cleaned = cleaned.replace(secret, "[REDACTED]")
        return cleaned

    async def _post_json(
        self,
        endpoint_url: str,
        *,
        headers: Dict[str, str],
        payload: Dict[str, Any],
    ) -> Any:
        if not self.config.enabled:
            raise LLMConfigurationError(f"{self.display_name} is disabled by configuration.")
        if not self.config.api_key:
            raise LLMConfigurationError(f"{self.display_name} API key is not configured.")

        timeout = build_httpx_timeout(
            read_timeout_seconds=self.config.timeout_seconds,
            connect_timeout_seconds=self.config.connect_timeout_seconds,
        )
        policy = ProviderRetryPolicy(
            max_retries=self.config.max_retries,
            backoff_seconds=self.config.retry_backoff_seconds,
        )
        max_retries = self.config.max_retries

        async with httpx.AsyncClient(timeout=timeout, transport=self._transport) as client:
            for attempt in range(1, max_retries + 2):
                try:
                    response = await client.post(endpoint_url, headers=headers, json=payload)
                except httpx.TimeoutException as exc:
                    err: LLMUnavailableError | LLMTimeoutError | LLMRateLimitError | LLMUpstreamError = LLMTimeoutError(
                        f"{self.display_name} request timed out after {self.config.timeout_seconds:g}s."
                    )
                    if attempt <= max_retries:
                        delay = compute_retry_delay_seconds(
                            attempt,
                            policy,
                            rng=self._rng,
                        )
                        if delay > 0:
                            await self._sleep_fn(delay)
                        continue
                    raise err from exc
                except httpx.RequestError as exc:
                    err = LLMUnavailableError(
                        f"{self.display_name} endpoint is unreachable ({type(exc).__name__})."
                    )
                    if attempt <= max_retries:
                        delay = compute_retry_delay_seconds(
                            attempt,
                            policy,
                            rng=self._rng,
                        )
                        if delay > 0:
                            await self._sleep_fn(delay)
                        continue
                    raise err from exc

                if response.status_code in (401, 403):
                    raise LLMUnavailableError(
                        f"{self.display_name} rejected authentication credentials.",
                        retryable=False,
                    )
                if response.status_code == 429:
                    retry_after = parse_retry_after_seconds(response.headers)
                    err = LLMRateLimitError(
                        f"{self.display_name} rate limit exceeded (HTTP 429).",
                        retry_after_seconds=retry_after,
                    )
                    too_long = (
                        retry_after is not None
                        and retry_after > self.config.max_retry_wait_seconds
                    )
                    if attempt <= max_retries and not too_long:
                        delay = compute_retry_delay_seconds(
                            attempt,
                            policy,
                            retry_after_seconds=retry_after,
                            rng=self._rng,
                        )
                        if delay > 0:
                            await self._sleep_fn(delay)
                        continue
                    raise err
                if response.status_code >= 500:
                    err = LLMUnavailableError(
                        f"{self.display_name} returned upstream server error (HTTP {response.status_code})."
                    )
                    if attempt <= max_retries:
                        delay = compute_retry_delay_seconds(
                            attempt,
                            policy,
                            rng=self._rng,
                        )
                        if delay > 0:
                            await self._sleep_fn(delay)
                        continue
                    raise err
                if response.status_code >= 400:
                    if _is_context_overflow_response(response):
                        raise LLMContextOverflowError(
                            f"{self.display_name} rejected request due to context length (HTTP {response.status_code})."
                        )
                    raise LLMUpstreamError(
                        f"{self.display_name} rejected the request (HTTP {response.status_code}).",
                        retryable=False,
                    )

                try:
                    body = response.json()
                except ValueError as exc:
                    raise LLMUpstreamError(
                        f"{self.display_name} returned a non-JSON HTTP response payload.",
                        retryable=False,
                    ) from exc

                if not isinstance(body, dict):
                    raise LLMUpstreamError(
                        f"{self.display_name} response payload must be a JSON object.",
                        retryable=False,
                    )
                return body

        raise LLMUnavailableError(f"{self.display_name} request failed after bounded retries.")


class GeminiLLMAdapter(_BaseCloudAdapter):
    """Primary cloud LLM adapter: Google Gemini API (generateContent)."""

    provider_id = "gemini"
    registry_id = "gemini"
    display_name = "Google Gemini"
    default_model_id = DEFAULT_GEMINI_MODEL_ID

    async def complete_json(
        self,
        messages: List[Dict[str, str]],
        *,
        temperature: float = 0.0,
        max_tokens: int = 1200,
    ) -> str:
        base = _validate_http_url(self.config.base_url, self.display_name)
        endpoint_url = f"{base}/models/{self.config.model_id}:generateContent"

        system_parts: List[str] = []
        contents: List[Dict[str, Any]] = []
        for msg in messages:
            role = msg.get("role", "user")
            text = str(msg.get("content", ""))
            if role == "system":
                if text.strip():
                    system_parts.append(text)
            else:
                gemini_role = "model" if role == "assistant" else "user"
                contents.append({"role": gemini_role, "parts": [{"text": text}]})

        if not contents:
            contents = [{"role": "user", "parts": [{"text": ""}]}]

        payload: Dict[str, Any] = {
            "contents": contents,
            "generationConfig": {
                "temperature": temperature,
                "maxOutputTokens": max_tokens,
                "responseMimeType": "application/json",
            },
        }
        if system_parts:
            payload["system_instruction"] = {
                "parts": [{"text": "\n\n".join(system_parts)}]
            }

        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self.config.api_key or "",
        }
        try:
            body = await self._post_json(endpoint_url, headers=headers, payload=payload)
        except LLMUpstreamError as exc:
            if (
                "404" in str(exc)
                and self.config.model_id != "gemini-2.0-flash"
            ):
                fallback_url = f"{base}/models/gemini-2.0-flash:generateContent"
                body = await self._post_json(fallback_url, headers=headers, payload=payload)
            else:
                raise

        candidates = body.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            raise LLMUpstreamError("Google Gemini response did not include any candidates.")

        first = candidates[0]
        content = first.get("content") if isinstance(first, dict) else None
        parts = content.get("parts") if isinstance(content, dict) else None
        if not isinstance(parts, list) or not parts:
            raise LLMUpstreamError("Google Gemini candidate contained no text parts.")

        text_chunks = [
            p.get("text", "")
            for p in parts
            if isinstance(p, dict) and isinstance(p.get("text"), str)
        ]
        joined = "".join(text_chunks).strip()
        if not joined:
            raise LLMUpstreamError("Google Gemini returned empty generated content.")
        return joined


class _OpenAICompatibleLLMAdapter(_BaseCloudAdapter):
    """Shared adapter for OpenAI-compatible cloud providers (Groq, OpenRouter)."""

    extra_headers: Dict[str, str] = {}

    async def complete_json(
        self,
        messages: List[Dict[str, str]],
        *,
        temperature: float = 0.0,
        max_tokens: int = 1200,
    ) -> str:
        base = _validate_http_url(self.config.base_url, self.display_name)
        endpoint_url = (
            base if base.endswith("/chat/completions") else f"{base}/chat/completions"
        )
        headers: Dict[str, str] = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.config.api_key or ''}",
            **self.extra_headers,
        }
        payload: Dict[str, Any] = {
            "model": self.config.model_id,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
        }
        body = await self._post_json(endpoint_url, headers=headers, payload=payload)

        choices = body.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMUpstreamError(
                f"{self.display_name} response did not include any choices."
            )
        first = choices[0]
        message = first.get("message") if isinstance(first, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise LLMUpstreamError(
                f"{self.display_name} response contained empty assistant content."
            )
        return content


class GroqLLMAdapter(_OpenAICompatibleLLMAdapter):
    """Fallback cloud LLM adapter: Groq API."""

    provider_id = "groq"
    registry_id = "groq"
    display_name = "Groq API"
    default_model_id = DEFAULT_GROQ_MODEL_ID


class OpenRouterLLMAdapter(_OpenAICompatibleLLMAdapter):
    """Backup/experimental cloud LLM adapter: OpenRouter."""

    provider_id = "openrouter"
    registry_id = "openrouter"
    display_name = "OpenRouter"
    default_model_id = DEFAULT_OPENROUTER_MODEL_ID
    extra_headers = {"X-Title": "TripMate AI"}

