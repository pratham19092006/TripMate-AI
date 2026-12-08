from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import Lock
from typing import Any, Deque, Dict, List, Optional

from app.core.logging_config import sanitize_log_text


@dataclass
class _ProviderObsBucket:
    attempts: int = 0
    successes: int = 0
    failures: int = 0
    timeouts: int = 0
    rate_limits: int = 0
    malformed_responses: int = 0
    total_latency_ms: float = 0.0
    latency_samples: int = 0


class ApiMetricsCollector:
    """Thread-safe in-memory telemetry collector for API latency, errors, and provider fallback."""

    def __init__(self, *, max_latency_samples: int = 512, max_recent_errors: int = 50) -> None:
        self._lock = Lock()
        self._max_latency_samples = max_latency_samples
        self._total_requests = 0
        self._status_2xx = 0
        self._status_4xx = 0
        self._status_5xx = 0
        self._rate_limited_requests = 0
        self._unhandled_exceptions = 0
        self._latencies_ms: Deque[float] = deque(maxlen=max_latency_samples)
        self._recent_errors: Deque[Dict[str, Any]] = deque(maxlen=max_recent_errors)
        self._llm_fallbacks = 0
        self._llm_stats: Dict[str, _ProviderObsBucket] = {}

    def reset(self) -> None:
        with self._lock:
            self._total_requests = 0
            self._status_2xx = 0
            self._status_4xx = 0
            self._status_5xx = 0
            self._rate_limited_requests = 0
            self._unhandled_exceptions = 0
            self._latencies_ms.clear()
            self._recent_errors.clear()
            self._llm_fallbacks = 0
            self._llm_stats.clear()

    def record_http_request(
        self,
        *,
        request_id: Optional[str],
        endpoint: str,
        status_code: int,
        duration_ms: float,
        error_category: Optional[str] = None,
    ) -> None:
        with self._lock:
            self._total_requests += 1
            self._latencies_ms.append(round(max(0.0, float(duration_ms)), 2))
            if 200 <= status_code < 400:
                self._status_2xx += 1
            elif 400 <= status_code < 500:
                self._status_4xx += 1
                if status_code == 429:
                    self._rate_limited_requests += 1
            else:
                self._status_5xx += 1

            if status_code >= 500 or error_category is not None:
                self._recent_errors.append(
                    {
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "request_id": request_id,
                        "endpoint": endpoint,
                        "status_code": status_code,
                        "error_category": sanitize_log_text(error_category or f"http_{status_code}"),
                    }
                )

    def record_unhandled_exception(
        self,
        *,
        request_id: Optional[str],
        endpoint: str,
        error_type: str,
    ) -> None:
        with self._lock:
            self._unhandled_exceptions += 1
            self._recent_errors.append(
                {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "request_id": request_id,
                    "endpoint": endpoint,
                    "status_code": 500,
                    "error_category": sanitize_log_text(error_type),
                }
            )

    def record_llm_outcome(
        self,
        *,
        provider_id: str,
        success: bool,
        fallback_used: bool = False,
        error_category: Optional[str] = None,
        latency_ms: Optional[float] = None,
    ) -> None:
        with self._lock:
            bucket = self._llm_stats.setdefault(provider_id, _ProviderObsBucket())
            bucket.attempts += 1
            if success:
                bucket.successes += 1
                if fallback_used:
                    self._llm_fallbacks += 1
            else:
                bucket.failures += 1
                if error_category == "timeout":
                    bucket.timeouts += 1
                elif error_category == "rate_limit":
                    bucket.rate_limits += 1
                elif error_category in ("invalid_json", "validation_error", "upstream_error"):
                    bucket.malformed_responses += 1

            if latency_ms is not None and latency_ms >= 0:
                bucket.total_latency_ms += float(latency_ms)
                bucket.latency_samples += 1

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            samples = sorted(self._latencies_ms)
            count = len(samples)
            avg_ms = round(sum(samples) / count, 2) if count else 0.0
            p95_ms = (
                samples[min(count - 1, max(0, int(round(0.95 * (count - 1)))))]
                if count
                else 0.0
            )
            error_5xx_rate = (
                round(self._status_5xx / self._total_requests, 4)
                if self._total_requests > 0
                else 0.0
            )
            error_4xx_rate = (
                round(self._status_4xx / self._total_requests, 4)
                if self._total_requests > 0
                else 0.0
            )
            llm_providers = {}
            for pid, b in self._llm_stats.items():
                llm_providers[pid] = {
                    "attempts": b.attempts,
                    "successes": b.successes,
                    "failures": b.failures,
                    "timeouts": b.timeouts,
                    "rate_limits": b.rate_limits,
                    "malformed_responses": b.malformed_responses,
                    "avg_latency_ms": (
                        round(b.total_latency_ms / b.latency_samples, 2)
                        if b.latency_samples > 0
                        else 0.0
                    ),
                }

            return {
                "http": {
                    "total_requests": self._total_requests,
                    "status_2xx_3xx": self._status_2xx,
                    "status_4xx": self._status_4xx,
                    "status_5xx": self._status_5xx,
                    "rate_limited_429": self._rate_limited_requests,
                    "unhandled_exceptions": self._unhandled_exceptions,
                    "error_4xx_rate": error_4xx_rate,
                    "error_5xx_rate": error_5xx_rate,
                    "avg_latency_ms": avg_ms,
                    "p95_latency_ms": p95_ms,
                },
                "llm": {
                    "fallback_activations": self._llm_fallbacks,
                    "providers": llm_providers,
                },
                "recent_failures": list(self._recent_errors)[-10:],
            }


_METRICS = ApiMetricsCollector()


def get_api_metrics() -> ApiMetricsCollector:
    """Return process-wide safe API metrics collector."""
    return _METRICS

