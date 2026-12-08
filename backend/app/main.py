from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.routes.profiles import router as profiles_router
from app.api.routes.providers import router as providers_router
from app.api.routes.recommendations import router as recommendations_router
from app.api.routes.trips import router as trips_router
from app.core.config import get_settings
from app.core.logging_config import (
    configure_logging,
    get_current_request_id,
    log_structured_event,
    sanitize_log_text,
)
from app.core.monitoring import get_api_metrics
from app.core.rate_limit import RateLimitMiddleware, SlidingWindowRateLimiter
from app.core.security import ObservabilityAndSecurityMiddleware
from app.services.db import DatabasePersistenceError, get_database
from app.services.providers import ProviderStatus, get_provider_registry

settings = get_settings()
configure_logging(settings.effective_log_level())
logger = logging.getLogger("app.main")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Ensure persistent SQLite schema is initialized automatically on startup."""
    _app.state.database = get_database()
    log_structured_event(
        logger,
        logging.INFO,
        "app_startup",
        f"{settings.app_name} started ({settings.environment})",
        environment=settings.environment,
        debug=settings.is_debug_enabled(),
        docs_enabled=settings.effective_docs_enabled(),
    )
    yield


docs_enabled = settings.effective_docs_enabled()

app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="TripMate AI backend API",
    debug=settings.is_debug_enabled(),
    docs_url="/docs" if docs_enabled else None,
    redoc_url="/redoc" if docs_enabled else None,
    openapi_url="/openapi.json" if docs_enabled else None,
    lifespan=lifespan,
)

app.state.rate_limiter = SlidingWindowRateLimiter.from_settings(settings)

app.add_middleware(RateLimitMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.get_effective_cors_origins(),
    allow_origin_regex=settings.cors_origin_regex,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Accept", "X-Request-ID"],
    expose_headers=[
        "X-Request-ID",
        "X-RateLimit-Limit",
        "X-RateLimit-Remaining",
        "X-RateLimit-Reset",
        "Retry-After",
    ],
)
app.add_middleware(ObservabilityAndSecurityMiddleware, settings=settings)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    """Return user-friendly field-level validation errors alongside FastAPI detail."""
    field_errors = {}
    for err in exc.errors():
        loc = [str(part) for part in err.get("loc", []) if part != "body"]
        field = loc[0] if loc else "_form"
        msg = err.get("msg", "Invalid value")
        if msg.startswith("Value error, "):
            msg = msg[len("Value error, "):]
        if field not in field_errors:
            field_errors[field] = msg

    summary_message = "Please fix the highlighted travel form errors."
    if "_form" in field_errors and len(field_errors) == 1:
        summary_message = field_errors["_form"]

    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={
            "message": summary_message,
            "errors": field_errors,
            "detail": jsonable_encoder(exc.errors()),
        },
    )


@app.exception_handler(DatabasePersistenceError)
async def database_persistence_exception_handler(
    _: Request,
    exc: DatabasePersistenceError,
) -> JSONResponse:
    """Return a clean, path-free error response when persistent storage fails."""
    safe_message = str(exc) or "Persistent storage is temporarily unavailable."
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={
            "message": safe_message,
            "errors": {"database": safe_message},
            "detail": safe_message,
        },
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Sanitize unexpected runtime errors so stack traces and secrets are never exposed."""
    req_id = getattr(request.state, "request_id", None) or get_current_request_id()
    safe_type = type(exc).__name__
    safe_msg = sanitize_log_text(str(exc)) or safe_type
    log_structured_event(
        logger,
        logging.ERROR,
        "unhandled_server_error",
        f"Unhandled server error ({safe_type}): {safe_msg}",
        error_type=safe_type,
        status_code=500,
    )
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={
            "message": "An unexpected internal server error occurred.",
            "errors": {"server": "Internal server error."},
            "request_id": req_id,
        },
    )


@app.get("/api/health", tags=["health"])
async def health_check() -> dict[str, str]:
    """Fast liveness check confirming the FastAPI application process is responsive."""
    return {
        "status": "ok",
        "service": settings.app_name,
        "version": settings.app_version,
        "environment": settings.environment,
    }


@app.get("/api/health/ready", tags=["health"])
async def readiness_check():
    """Readiness check validating persistent database availability separately from optional providers."""
    db_ok = True
    schema_version = 0
    try:
        db = getattr(app.state, "database", None) or get_database()
        with db.connection() as conn:
            conn.execute("SELECT 1;").fetchone()
        schema_version = db.get_schema_version()
    except Exception:
        db_ok = False

    registry = get_provider_registry()
    health_report = registry.get_health_report()
    degraded_optional = sum(
        1
        for state in health_report.values()
        if state.status in (ProviderStatus.DEGRADED, ProviderStatus.UNAVAILABLE)
    )

    payload = {
        "status": "ready" if (db_ok and schema_version >= 1) else "unavailable",
        "database": {
            "status": "ok" if db_ok else "unavailable",
            "schema_version": schema_version,
        },
        "optional_providers": {
            "total": len(health_report),
            "degraded_or_unavailable": degraded_optional,
            "impact": "degraded_gracefully" if degraded_optional else "nominal",
        },
    }
    if not db_ok or schema_version < 1:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=payload,
        )
    return payload


@app.get("/api/metrics", tags=["monitoring"])
async def get_monitoring_metrics() -> dict:
    """Return secret-free API monitoring, error rate, latency, and provider fallback telemetry."""
    registry = get_provider_registry()
    snapshot = get_api_metrics().snapshot()
    snapshot["provider_cache"] = registry.response_cache.stats()
    return snapshot


app.include_router(trips_router)
app.include_router(providers_router)
app.include_router(profiles_router)
app.include_router(recommendations_router)
