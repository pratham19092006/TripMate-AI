from collections import deque
from dataclasses import dataclass
import math
import time
from typing import Callable, Deque, Dict, Optional, Tuple

from fastapi import Request, status
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from app.core.config import Settings, get_settings


@dataclass(frozen=True)
class RateLimitRule:
    """Sliding-window rate limit rule for a route tier."""

    tier: str
    limit: int
    window_seconds: int


@dataclass
class RateLimitDecision:
    """Outcome returned when checking a client request against a rule."""

    allowed: bool
    tier: str
    limit: int
    remaining: int
    reset_after_seconds: int
    retry_after_seconds: int = 0


class SlidingWindowRateLimiter:
    """In-memory sliding-window rate limiter configurable from environment settings."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        plan_rule: Optional[RateLimitRule] = None,
        llm_rule: Optional[RateLimitRule] = None,
        recommendations_rule: Optional[RateLimitRule] = None,
        default_rule: Optional[RateLimitRule] = None,
        clock: Optional[Callable[[], float]] = None,
        max_buckets: int = 4096,
    ) -> None:
        self.enabled = enabled
        self.plan_rule = plan_rule or RateLimitRule("plan", 30, 60)
        self.llm_rule = llm_rule or RateLimitRule("llm", 60, 60)
        self.recommendations_rule = recommendations_rule or RateLimitRule("recommendations", 60, 60)
        self.default_rule = default_rule or RateLimitRule("default", 240, 60)
        self._clock = clock or time.monotonic
        self._max_buckets = max(128, max_buckets)
        self._windows: Dict[Tuple[str, str], Deque[float]] = {}

    @classmethod
    def from_settings(
        cls,
        settings: Optional[Settings] = None,
        *,
        clock: Optional[Callable[[], float]] = None,
    ) -> "SlidingWindowRateLimiter":
        cfg = settings or get_settings()
        return cls(
            enabled=cfg.rate_limit_enabled,
            plan_rule=RateLimitRule(
                "plan",
                cfg.rate_limit_plan_requests,
                cfg.rate_limit_plan_window_seconds,
            ),
            llm_rule=RateLimitRule(
                "llm",
                cfg.rate_limit_llm_requests,
                cfg.rate_limit_llm_window_seconds,
            ),
            recommendations_rule=RateLimitRule(
                "recommendations",
                cfg.rate_limit_recommendations_requests,
                cfg.rate_limit_recommendations_window_seconds,
            ),
            default_rule=RateLimitRule(
                "default",
                cfg.rate_limit_default_requests,
                cfg.rate_limit_default_window_seconds,
            ),
            clock=clock,
        )

    def reset(self) -> None:
        """Clear tracked request windows."""
        self._windows.clear()

    def classify_request(self, method: str, path: str) -> Optional[RateLimitRule]:
        """Map an incoming FastAPI HTTP method & path to its rate-limit tier, or None if exempt."""
        upper = method.upper()
        if upper == "OPTIONS":
            return None
        if not path.startswith("/api/"):
            return None
        if path in ("/api/health", "/api/health/ready", "/api/providers/health"):
            return None

        if upper == "POST" and (
            path == "/api/trips/plan"
            or (path.startswith("/api/trips/") and path.endswith("/modify"))
        ):
            return self.plan_rule

        if upper == "POST" and (
            path == "/api/trips/intent"
            or path == "/api/trips/intent/preview"
            or path == "/api/trips/clarification"
            or (path.startswith("/api/trips/clarification/") and path.endswith("/reply"))
            or (path.startswith("/api/trips/") and path.endswith("/modify/preview"))
        ):
            return self.llm_rule

        if path == "/api/recommendations" or path.startswith("/api/recommendations/"):
            return self.recommendations_rule

        return self.default_rule

    @staticmethod
    def extract_client_key(request: Request) -> str:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            first_ip = forwarded.split(",", 1)[0].strip()
            if first_ip:
                return first_ip
        if request.client and request.client.host:
            return request.client.host
        return "unknown"

    def check(self, client_key: str, rule: RateLimitRule) -> RateLimitDecision:
        """Evaluate and record a request attempt for (client_key, rule)."""
        if not self.enabled:
            return RateLimitDecision(
                allowed=True,
                tier=rule.tier,
                limit=rule.limit,
                remaining=rule.limit,
                reset_after_seconds=rule.window_seconds,
            )

        now = self._clock()
        cutoff = now - float(rule.window_seconds)
        bucket_key = (client_key, rule.tier)

        timestamps = self._windows.get(bucket_key)
        if timestamps is None:
            if len(self._windows) >= self._max_buckets:
                # Evict stale buckets first to keep memory bounded
                stale = [
                    k
                    for k, dq in self._windows.items()
                    if not dq or dq[-1] <= cutoff
                ]
                for k in stale:
                    self._windows.pop(k, None)
                if len(self._windows) >= self._max_buckets:
                    oldest_key = next(iter(self._windows))
                    self._windows.pop(oldest_key, None)
            timestamps = deque()
            self._windows[bucket_key] = timestamps

        while timestamps and timestamps[0] <= cutoff:
            timestamps.popleft()

        if len(timestamps) >= rule.limit:
            oldest = timestamps[0]
            retry_after = max(1, int(math.ceil((oldest + rule.window_seconds) - now)))
            return RateLimitDecision(
                allowed=False,
                tier=rule.tier,
                limit=rule.limit,
                remaining=0,
                reset_after_seconds=retry_after,
                retry_after_seconds=retry_after,
            )

        timestamps.append(now)
        remaining = max(0, rule.limit - len(timestamps))
        oldest = timestamps[0]
        reset_after = max(1, int(math.ceil((oldest + rule.window_seconds) - now)))
        return RateLimitDecision(
            allowed=True,
            tier=rule.tier,
            limit=rule.limit,
            remaining=remaining,
            reset_after_seconds=reset_after,
        )


class RateLimitMiddleware(BaseHTTPMiddleware):
    """FastAPI middleware applying SlidingWindowRateLimiter from app.state.rate_limiter."""

    async def dispatch(self, request: Request, call_next) -> Response:
        limiter: Optional[SlidingWindowRateLimiter] = getattr(
            request.app.state, "rate_limiter", None
        )
        if limiter is None or not limiter.enabled:
            return await call_next(request)

        rule = limiter.classify_request(request.method, request.url.path)
        if rule is None:
            return await call_next(request)

        client_key = limiter.extract_client_key(request)
        decision = limiter.check(client_key, rule)

        rate_headers = {
            "X-RateLimit-Limit": str(decision.limit),
            "X-RateLimit-Remaining": str(decision.remaining),
            "X-RateLimit-Reset": str(decision.reset_after_seconds),
            "X-RateLimit-Policy": f"{decision.tier};w={rule.window_seconds}",
        }

        if not decision.allowed:
            msg = (
                f"Too many requests for '{decision.tier}' operations. "
                f"Please retry after {decision.retry_after_seconds} seconds."
            )
            return JSONResponse(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                content={
                    "message": msg,
                    "errors": {"rate_limit": msg},
                    "detail": msg,
                    "retry_after_seconds": decision.retry_after_seconds,
                },
                headers={
                    **rate_headers,
                    "Retry-After": str(decision.retry_after_seconds),
                },
            )

        response = await call_next(request)
        for header_name, header_val in rate_headers.items():
            response.headers[header_name] = header_val
        return response

