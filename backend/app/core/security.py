import logging
import time
from typing import Optional

from fastapi import Request, status
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from app.core.config import Settings, get_settings
from app.core.logging_config import (
    bind_request_context,
    log_structured_event,
    normalize_or_generate_request_id,
    reset_request_context,
    sanitize_log_text,
)
from app.core.monitoring import get_api_metrics

logger = logging.getLogger("app.http")


class ObservabilityAndSecurityMiddleware(BaseHTTPMiddleware):
    """Apply request correlation, payload size limits, security headers, logging, and metrics."""

    def __init__(self, app, *, settings: Optional[Settings] = None) -> None:
        super().__init__(app)
        self._settings = settings or get_settings()

    def _apply_security_headers(self, request: Request, response: Response, request_id: str) -> None:
        response.headers["X-Request-ID"] = request_id
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Permissions-Policy", "geolocation=(), microphone=(), camera=()"
        )

        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
            response.headers.setdefault("Pragma", "no-cache")
            response.headers.setdefault(
                "Content-Security-Policy",
                "default-src 'none'; frame-ancestors 'none'",
            )

        forwarded_proto = (request.headers.get("x-forwarded-proto") or "").lower()
        if self._settings.is_production() or forwarded_proto == "https":
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=31536000; includeSubDomains",
            )

    def _payload_too_large(
        self,
        request: Request,
        req_id: str,
        endpoint: str,
        start: float,
    ) -> JSONResponse:
        duration_ms = round((time.perf_counter() - start) * 1000.0, 2)
        get_api_metrics().record_http_request(
            request_id=req_id,
            endpoint=endpoint,
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            duration_ms=duration_ms,
            error_category="payload_too_large",
        )
        resp = JSONResponse(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            content={
                "message": "Request payload exceeds the maximum allowed size.",
                "errors": {"payload": "Request payload is too large."},
                "request_id": req_id,
            },
        )
        self._apply_security_headers(request, resp, req_id)
        return resp

    async def dispatch(self, request: Request, call_next) -> Response:
        req_id = normalize_or_generate_request_id(request.headers.get("x-request-id"))
        request.state.request_id = req_id
        endpoint = f"{request.method.upper()} {request.url.path}"
        tokens = bind_request_context(request_id=req_id, endpoint=endpoint)
        start = time.perf_counter()
        metrics = get_api_metrics()

        try:
            max_bytes = self._settings.max_request_body_bytes
            if request.method.upper() in ("POST", "PUT", "PATCH"):
                raw_cl = request.headers.get("content-length")
                if raw_cl is not None:
                    try:
                        if int(raw_cl) > max_bytes:
                            return self._payload_too_large(request, req_id, endpoint, start)
                    except ValueError:
                        pass

                body = await request.body()
                if len(body) > max_bytes:
                    return self._payload_too_large(request, req_id, endpoint, start)

            try:
                response = await call_next(request)
            except Exception as exc:
                duration_ms = round((time.perf_counter() - start) * 1000.0, 2)
                safe_type = type(exc).__name__
                safe_msg = sanitize_log_text(str(exc)) or safe_type
                metrics.record_unhandled_exception(
                    request_id=req_id,
                    endpoint=endpoint,
                    error_type=safe_type,
                )
                metrics.record_http_request(
                    request_id=req_id,
                    endpoint=endpoint,
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    duration_ms=duration_ms,
                    error_category=safe_type,
                )
                log_structured_event(
                    logger,
                    logging.ERROR,
                    "http_unhandled_exception",
                    f"Unhandled exception on {endpoint}: {safe_type} ({safe_msg})",
                    status_code=500,
                    duration_ms=duration_ms,
                    error_type=safe_type,
                )
                resp = JSONResponse(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    content={
                        "message": "An unexpected internal server error occurred.",
                        "errors": {"server": "Internal server error."},
                        "request_id": req_id,
                    },
                )
                self._apply_security_headers(request, resp, req_id)
                return resp

            duration_ms = round((time.perf_counter() - start) * 1000.0, 2)
            self._apply_security_headers(request, response, req_id)

            error_cat = None
            if response.status_code == 429:
                error_cat = "rate_limit"
            elif response.status_code >= 500:
                error_cat = "server_error"
            metrics.record_http_request(
                request_id=req_id,
                endpoint=endpoint,
                status_code=response.status_code,
                duration_ms=duration_ms,
                error_category=error_cat,
            )

            log_level = (
                logging.DEBUG
                if request.url.path in ("/api/health", "/api/health/ready")
                and response.status_code < 400
                else (
                    logging.ERROR
                    if response.status_code >= 500
                    else logging.WARNING if response.status_code >= 400 else logging.INFO
                )
            )
            log_structured_event(
                logger,
                log_level,
                "http_request_completed",
                f"{endpoint} -> {response.status_code} ({duration_ms}ms)",
                status_code=response.status_code,
                duration_ms=duration_ms,
            )
            return response
        finally:
            reset_request_context(tokens)
