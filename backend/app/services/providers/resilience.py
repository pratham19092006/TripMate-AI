import asyncio
from collections import OrderedDict
import copy
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
import os
import random
import time
from typing import Any, Awaitable, Callable, Dict, Mapping, Optional, Tuple

import httpx
from pydantic import BaseModel, Field

from app.core.config import ROOT_ENV_PATH
from app.services.providers.base import BaseProvider
from app.services.providers.config import ProviderRetryPolicy, load_env_map
from app.services.providers.exceptions import (
    ProviderAuthenticationError,
    ProviderCircuitOpenError,
    ProviderError,
    ProviderErrorCategory,
    ProviderRateLimitError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)

_SENSITIVE_PARAM_KEYS = frozenset(
    {
        "apikey",
        "api_key",
        "access_key",
        "key",
        "token",
        "access_token",
        "secret",
        "client_secret",
        "auth",
        "signature",
        "password",
    }
)


def _parse_bool_env(raw: Optional[str], default: bool) -> bool:
    if raw is None:
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off", "disabled")


def _parse_float_env(raw: Optional[str], default: float, *, minimum: float = 0.0) -> float:
    if raw is None:
        return default
    try:
        parsed = float(raw.strip())
    except ValueError:
        return default
    return parsed if parsed >= minimum else default


def _parse_int_env(raw: Optional[str], default: int, *, minimum: int = 0) -> int:
    if raw is None:
        return default
    try:
        parsed = int(raw.strip())
    except ValueError:
        return default
    return parsed if parsed >= minimum else default


class ProviderResilienceConfig(BaseModel):
    """Environment-driven timeout, retry, circuit breaker, and read-only cache config."""

    connect_timeout_seconds: float = Field(default=5.0, gt=0.0, le=60.0)
    max_retries_override: Optional[int] = Field(default=None, ge=0, le=5)
    backoff_seconds_override: Optional[float] = Field(default=None, ge=0.0, le=30.0)
    max_backoff_seconds: float = Field(default=8.0, ge=0.0, le=60.0)
    max_retry_wait_seconds: float = Field(default=5.0, ge=0.0, le=120.0)
    jitter_ratio: float = Field(default=0.25, ge=0.0, le=1.0)
    circuit_failure_threshold: int = Field(default=3, ge=1, le=20)
    circuit_cooldown_seconds: int = Field(default=60, ge=1, le=3600)
    circuit_max_cooldown_seconds: int = Field(default=600, ge=1, le=7200)
    cache_enabled: bool = Field(default=True)
    cache_max_entries: int = Field(default=512, ge=1, le=10000)
    cache_geocode_ttl_seconds: float = Field(default=3600.0, ge=0.0, le=86400.0)
    cache_places_ttl_seconds: float = Field(default=900.0, ge=0.0, le=86400.0)
    cache_weather_ttl_seconds: float = Field(default=600.0, ge=0.0, le=86400.0)
    cache_routing_ttl_seconds: float = Field(default=1800.0, ge=0.0, le=86400.0)

    @classmethod
    def from_env(
        cls,
        env_map: Optional[Mapping[str, str]] = None,
    ) -> "ProviderResilienceConfig":
        resolved = dict(env_map) if env_map is not None else load_env_map(ROOT_ENV_PATH)
        for key in (
            "PROVIDER_CONNECT_TIMEOUT_SECONDS",
            "PROVIDER_MAX_RETRIES",
            "PROVIDER_RETRY_BACKOFF_SECONDS",
            "PROVIDER_MAX_BACKOFF_SECONDS",
            "PROVIDER_MAX_RETRY_WAIT_SECONDS",
            "PROVIDER_RETRY_JITTER_RATIO",
            "PROVIDER_CIRCUIT_FAILURE_THRESHOLD",
            "PROVIDER_CIRCUIT_COOLDOWN_SECONDS",
            "PROVIDER_CIRCUIT_MAX_COOLDOWN_SECONDS",
            "PROVIDER_CACHE_ENABLED",
            "PROVIDER_CACHE_MAX_ENTRIES",
            "PROVIDER_CACHE_GEOCODE_TTL_SECONDS",
            "PROVIDER_CACHE_PLACES_TTL_SECONDS",
            "PROVIDER_CACHE_WEATHER_TTL_SECONDS",
            "PROVIDER_CACHE_ROUTING_TTL_SECONDS",
        ):
            if env_map is None and key in os.environ:
                val = os.environ.get(key)
                if val is not None and val.strip():
                    resolved[key] = val.strip()

        raw_max_retries = resolved.get("PROVIDER_MAX_RETRIES")
        raw_backoff = resolved.get("PROVIDER_RETRY_BACKOFF_SECONDS")

        return cls(
            connect_timeout_seconds=_parse_float_env(
                resolved.get("PROVIDER_CONNECT_TIMEOUT_SECONDS"),
                5.0,
                minimum=0.1,
            ),
            max_retries_override=(
                _parse_int_env(raw_max_retries, 2, minimum=0)
                if raw_max_retries is not None
                else None
            ),
            backoff_seconds_override=(
                _parse_float_env(raw_backoff, 0.5, minimum=0.0)
                if raw_backoff is not None
                else None
            ),
            max_backoff_seconds=_parse_float_env(
                resolved.get("PROVIDER_MAX_BACKOFF_SECONDS"), 8.0, minimum=0.0
            ),
            max_retry_wait_seconds=_parse_float_env(
                resolved.get("PROVIDER_MAX_RETRY_WAIT_SECONDS"), 5.0, minimum=0.0
            ),
            jitter_ratio=min(
                1.0,
                _parse_float_env(resolved.get("PROVIDER_RETRY_JITTER_RATIO"), 0.25, minimum=0.0),
            ),
            circuit_failure_threshold=_parse_int_env(
                resolved.get("PROVIDER_CIRCUIT_FAILURE_THRESHOLD"), 3, minimum=1
            ),
            circuit_cooldown_seconds=_parse_int_env(
                resolved.get("PROVIDER_CIRCUIT_COOLDOWN_SECONDS"), 60, minimum=1
            ),
            circuit_max_cooldown_seconds=_parse_int_env(
                resolved.get("PROVIDER_CIRCUIT_MAX_COOLDOWN_SECONDS"), 600, minimum=1
            ),
            cache_enabled=_parse_bool_env(resolved.get("PROVIDER_CACHE_ENABLED"), True),
            cache_max_entries=_parse_int_env(
                resolved.get("PROVIDER_CACHE_MAX_ENTRIES"), 512, minimum=1
            ),
            cache_geocode_ttl_seconds=_parse_float_env(
                resolved.get("PROVIDER_CACHE_GEOCODE_TTL_SECONDS"), 3600.0, minimum=0.0
            ),
            cache_places_ttl_seconds=_parse_float_env(
                resolved.get("PROVIDER_CACHE_PLACES_TTL_SECONDS"), 900.0, minimum=0.0
            ),
            cache_weather_ttl_seconds=_parse_float_env(
                resolved.get("PROVIDER_CACHE_WEATHER_TTL_SECONDS"), 600.0, minimum=0.0
            ),
            cache_routing_ttl_seconds=_parse_float_env(
                resolved.get("PROVIDER_CACHE_ROUTING_TTL_SECONDS"), 1800.0, minimum=0.0
            ),
        )


def parse_retry_after_seconds(
    headers: Mapping[str, str],
    *,
    now: Optional[datetime] = None,
) -> Optional[float]:
    """Parse numeric or HTTP-date Retry-After headers into bounded seconds."""
    raw = (
        headers.get("retry-after")
        or headers.get("Retry-After")
        or headers.get("x-rate-limit-retry-after-seconds")
        or headers.get("X-Rate-Limit-Retry-After-Seconds")
    )
    if not raw:
        return None

    cleaned = raw.strip()
    if not cleaned:
        return None

    try:
        val = float(cleaned)
        return max(0.0, val)
    except ValueError:
        pass

    try:
        parsed_dt = parsedate_to_datetime(cleaned)
        if parsed_dt.tzinfo is None:
            parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
        ref = now or datetime.now(timezone.utc)
        return max(0.0, (parsed_dt - ref).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None


def build_httpx_timeout(
    read_timeout_seconds: float,
    connect_timeout_seconds: float = 5.0,
) -> httpx.Timeout:
    """Build explicit connect/read/write/pool httpx.Timeout bounds."""
    read = max(0.1, float(read_timeout_seconds))
    connect = min(max(0.1, float(connect_timeout_seconds)), read)
    write = min(10.0, read)
    pool = min(connect, read)
    return httpx.Timeout(timeout=read, connect=connect, read=read, write=write, pool=pool)


def compute_retry_delay_seconds(
    attempt: int,
    policy: ProviderRetryPolicy,
    *,
    retry_after_seconds: Optional[float] = None,
    backoff_override: Optional[float] = None,
    max_backoff_seconds: float = 8.0,
    jitter_ratio: float = 0.25,
    rng: Optional[random.Random] = None,
) -> float:
    """Compute bounded exponential backoff + jitter delay or honor Retry-After."""
    random_gen = rng or random
    if retry_after_seconds is not None and retry_after_seconds > 0:
        jitter_add = retry_after_seconds * min(jitter_ratio, 0.1) * random_gen.random()
        return round(retry_after_seconds + jitter_add, 4)

    base = policy.backoff_seconds if backoff_override is None else backoff_override
    if base <= 0:
        return 0.0
    exp_delay = min(base * (2 ** max(0, attempt - 1)), max_backoff_seconds)
    if jitter_ratio > 0:
        low = max(0.0, 1.0 - jitter_ratio)
        high = 1.0 + jitter_ratio
        exp_delay *= random_gen.uniform(low, high)
    return round(min(exp_delay, max_backoff_seconds), 4)


def map_http_status_error(
    provider_id: str,
    response: httpx.Response,
    *,
    timeout_seconds: float = 10.0,
) -> ProviderError:
    """Map HTTP status codes (>=400) into structured retry-aware ProviderErrors."""
    status_code = response.status_code
    if status_code in (401, 403):
        return ProviderAuthenticationError(
            provider_id=provider_id,
            message=f"Authentication rejected (HTTP {status_code}).",
            status_code=status_code,
        )
    if status_code == 408:
        return ProviderTimeoutError(
            provider_id=provider_id,
            timeout_seconds=timeout_seconds,
        )
    if status_code == 429:
        retry_after = parse_retry_after_seconds(response.headers)
        return ProviderRateLimitError(
            provider_id=provider_id,
            retry_after_seconds=retry_after,
        )
    if status_code >= 500:
        return ProviderUnavailableError(
            provider_id=provider_id,
            message=f"Upstream error (HTTP {status_code}).",
            status_code=status_code,
        )
    return ProviderError(
        provider_id=provider_id,
        message=f"Request rejected with HTTP {status_code}.",
        category=ProviderErrorCategory.INVALID_RESPONSE,
        retryable=False,
        status_code=status_code,
    )


def sanitize_cache_params(params: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """Strip API keys, tokens, and secrets before generating response cache keys."""
    if not params:
        return {}
    clean: Dict[str, Any] = {}
    for key in sorted(params.keys()):
        if key.strip().lower() in _SENSITIVE_PARAM_KEYS:
            continue
        clean[key] = params[key]
    return clean


def _build_cache_key(
    *,
    namespace: str,
    provider_id: str,
    method: str,
    url: str,
    params: Optional[Mapping[str, Any]],
    json_body: Optional[Mapping[str, Any]] = None,
) -> str:
    canonical = {
        "ns": namespace,
        "provider_id": provider_id,
        "method": method.upper(),
        "url": url,
        "params": sanitize_cache_params(params),
        "json_body": sanitize_cache_params(json_body) if json_body else None,
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _sanitize_cached_headers(headers: httpx.Headers) -> httpx.Headers:
    safe_pairs = [
        (k, v)
        for k, v in headers.multi_items()
        if k.lower() not in ("set-cookie", "authorization", "x-api-key", "x-goog-api-key")
    ]
    return httpx.Headers(safe_pairs)


class ProviderResponseCache:
    """In-memory bounded TTL cache with single-flight coalescing for read-only API calls."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        max_entries: int = 512,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self._enabled = enabled
        self._max_entries = max(1, max_entries)
        self._clock = clock or time.monotonic
        self._entries: "OrderedDict[str, Tuple[float, Any, httpx.Headers]]" = OrderedDict()
        self._inflight: Dict[str, asyncio.Future[Tuple[Any, httpx.Headers, float]]] = {}
        self._hits = 0
        self._misses = 0
        self._coalesced = 0

    @property
    def enabled(self) -> bool:
        return self._enabled

    def get(self, key: str) -> Optional[Tuple[Any, httpx.Headers]]:
        if not self._enabled:
            return None
        entry = self._entries.get(key)
        if entry is None:
            return None
        expires_at, payload, headers = entry
        if self._clock() >= expires_at:
            self._entries.pop(key, None)
            return None
        self._entries.move_to_end(key)
        self._hits += 1
        return copy.deepcopy(payload), headers.copy()

    def set(self, key: str, payload: Any, headers: httpx.Headers, ttl_seconds: float) -> None:
        if not self._enabled or ttl_seconds <= 0:
            return
        expires_at = self._clock() + float(ttl_seconds)
        self._entries[key] = (expires_at, copy.deepcopy(payload), _sanitize_cached_headers(headers))
        self._entries.move_to_end(key)
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)

    def clear(self) -> None:
        self._entries.clear()
        self._hits = 0
        self._misses = 0
        self._coalesced = 0

    def stats(self) -> Dict[str, Any]:
        now = self._clock()
        expired_keys = [k for k, (exp, _, _) in self._entries.items() if now >= exp]
        for k in expired_keys:
            self._entries.pop(k, None)
        return {
            "enabled": self._enabled,
            "entries": len(self._entries),
            "max_entries": self._max_entries,
            "hits": self._hits,
            "misses": self._misses,
            "coalesced_requests": self._coalesced,
        }

    async def get_or_coalesce(
        self,
        key: str,
        ttl_seconds: float,
        fetcher: Callable[[], Awaitable[Tuple[Any, httpx.Headers, float]]],
    ) -> Tuple[Any, httpx.Headers, float]:
        """Return cached entry, await matching inflight call, or execute fetcher once."""
        if self._enabled and ttl_seconds > 0:
            cached = self.get(key)
            if cached is not None:
                payload, headers = cached
                return payload, headers, 0.0

        inflight_future = self._inflight.get(key)
        if inflight_future is not None and not inflight_future.done():
            self._coalesced += 1
            payload, headers, latency_ms = await asyncio.shield(inflight_future)
            return copy.deepcopy(payload), headers.copy(), latency_ms

        self._misses += 1
        loop = asyncio.get_running_loop()
        leader_future: asyncio.Future[Tuple[Any, httpx.Headers, float]] = loop.create_future()
        self._inflight[key] = leader_future
        try:
            payload, headers, latency_ms = await fetcher()
            if self._enabled and ttl_seconds > 0:
                self.set(key, payload, headers, ttl_seconds)
            if not leader_future.done():
                leader_future.set_result((payload, _sanitize_cached_headers(headers), latency_ms))
            return copy.deepcopy(payload), headers, latency_ms
        except BaseException as exc:
            if not leader_future.done():
                leader_future.set_exception(exc)
            raise
        finally:
            if self._inflight.get(key) is leader_future:
                self._inflight.pop(key, None)


async def execute_resilient_http_json(
    provider: BaseProvider,
    method: str,
    url: str,
    *,
    transport: Optional[httpx.AsyncBaseTransport] = None,
    params: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    json_body: Optional[Dict[str, Any]] = None,
    form_data: Optional[Dict[str, Any]] = None,
    resilience_config: Optional[ProviderResilienceConfig] = None,
    cache: Optional[ProviderResponseCache] = None,
    cache_ttl_seconds: float = 0.0,
    cacheable: Optional[bool] = None,
    response_validator: Optional[Callable[[Any], None]] = None,
    sleep_fn: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    rng: Optional[random.Random] = None,
) -> Tuple[Any, httpx.Headers, float]:
    """Execute HTTP JSON call with circuit breaker, timeouts, Retry-After backoff, and TTL cache."""
    cfg = resilience_config or getattr(provider, "resilience_config", None) or ProviderResilienceConfig.from_env()
    effective_method = method.upper()
    cache_namespace = f"transport:{id(transport)}" if transport is not None else "live"
    is_cacheable = (
        cacheable if cacheable is not None else (effective_method == "GET")
    ) and cache_ttl_seconds > 0 and cfg.cache_enabled

    async def _perform_with_retries() -> Tuple[Any, httpx.Headers, float]:
        if not provider.acquire_circuit_permit():
            health = provider.get_health()
            cooldown_iso = health.cooldown_until.isoformat() if health.cooldown_until else None
            raise ProviderCircuitOpenError(provider.provider_id, cooldown_until=cooldown_iso)

        timeout = build_httpx_timeout(
            read_timeout_seconds=provider.timeout_seconds,
            connect_timeout_seconds=cfg.connect_timeout_seconds,
        )
        max_retries = (
            cfg.max_retries_override
            if cfg.max_retries_override is not None
            else provider.definition.retry_policy.max_retries
        )
        policy = provider.definition.retry_policy
        last_error: Optional[ProviderError] = None
        start = time.perf_counter()

        async with httpx.AsyncClient(timeout=timeout, transport=transport) as client:
            for attempt in range(1, max_retries + 2):
                try:
                    response = await client.request(
                        method=effective_method,
                        url=url,
                        params=params,
                        headers=headers,
                        json=json_body,
                        data=form_data,
                    )
                except httpx.TimeoutException as exc:
                    err: ProviderError = ProviderTimeoutError(
                        provider_id=provider.provider_id,
                        timeout_seconds=provider.timeout_seconds,
                    )
                    last_error = err
                    if attempt <= max_retries and err.retryable and err.category in policy.retryable_categories:
                        delay = compute_retry_delay_seconds(
                            attempt,
                            policy,
                            backoff_override=cfg.backoff_seconds_override,
                            max_backoff_seconds=cfg.max_backoff_seconds,
                            jitter_ratio=cfg.jitter_ratio,
                            rng=rng,
                        )
                        if delay > 0:
                            await sleep_fn(delay)
                        continue
                    provider.record_failure(err)
                    raise err from exc
                except httpx.RequestError as exc:
                    err = ProviderUnavailableError(
                        provider_id=provider.provider_id,
                        message=f"Network transport error: {type(exc).__name__}.",
                    )
                    last_error = err
                    if attempt <= max_retries and err.retryable and err.category in policy.retryable_categories:
                        delay = compute_retry_delay_seconds(
                            attempt,
                            policy,
                            backoff_override=cfg.backoff_seconds_override,
                            max_backoff_seconds=cfg.max_backoff_seconds,
                            jitter_ratio=cfg.jitter_ratio,
                            rng=rng,
                        )
                        if delay > 0:
                            await sleep_fn(delay)
                        continue
                    provider.record_failure(err)
                    raise err from exc

                latency_ms = round((time.perf_counter() - start) * 1000.0, 2)

                if response.status_code >= 400:
                    err = map_http_status_error(
                        provider.provider_id,
                        response,
                        timeout_seconds=provider.timeout_seconds,
                    )
                    last_error = err
                    retry_after = err.metadata.get("retry_after_seconds")
                    too_long_to_sleep = (
                        isinstance(retry_after, (int, float))
                        and retry_after > cfg.max_retry_wait_seconds
                    )
                    if (
                        attempt <= max_retries
                        and err.retryable
                        and err.category in policy.retryable_categories
                        and not too_long_to_sleep
                    ):
                        delay = compute_retry_delay_seconds(
                            attempt,
                            policy,
                            retry_after_seconds=retry_after,
                            backoff_override=cfg.backoff_seconds_override,
                            max_backoff_seconds=cfg.max_backoff_seconds,
                            jitter_ratio=cfg.jitter_ratio,
                            rng=rng,
                        )
                        if delay > 0:
                            await sleep_fn(delay)
                        continue
                    provider.record_failure(err)
                    raise err

                try:
                    payload = response.json()
                except ValueError as exc:
                    err = ProviderError(
                        provider_id=provider.provider_id,
                        message="Provider returned non-JSON response.",
                        category=ProviderErrorCategory.INVALID_RESPONSE,
                        retryable=False,
                        status_code=response.status_code,
                    )
                    provider.record_failure(err)
                    raise err from exc

                if response_validator is not None:
                    response_validator(payload)

                provider.record_latency(latency_ms)
                return payload, response.headers, latency_ms

        assert last_error is not None
        provider.record_failure(last_error)
        raise last_error

    if cache is not None and is_cacheable:
        key = _build_cache_key(
            namespace=cache_namespace,
            provider_id=provider.provider_id,
            method=effective_method,
            url=url,
            params=params,
            json_body=json_body,
        )
        return await cache.get_or_coalesce(key, cache_ttl_seconds, _perform_with_retries)

    return await _perform_with_retries()
