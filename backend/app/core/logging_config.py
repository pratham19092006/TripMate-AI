from contextvars import ContextVar, Token
from datetime import datetime, timezone
import json
import logging
import os
import re
from typing import Any, Dict, List, Mapping, Optional
from uuid import uuid4

_REQUEST_ID_CTX: ContextVar[Optional[str]] = ContextVar("tm_request_id", default=None)
_ENDPOINT_CTX: ContextVar[Optional[str]] = ContextVar("tm_endpoint", default=None)
_WORKFLOW_ID_CTX: ContextVar[Optional[str]] = ContextVar("tm_workflow_id", default=None)

_SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._\-]{1,64}$")
_SECRET_QUERY_RE = re.compile(r"(api_key|apiKey|access_key|token|key)=([^&\s]+)", re.IGNORECASE)
_EXTENDED_SECRET_RE = re.compile(
    r"(client_secret|secret|password|auth_token|api_token|apikey|api_key|access_key|token|key)"
    r"(\s*[=:]\s*)([^\s&\"',;]+)",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"(Bearer\s+)([A-Za-z0-9._\-+/=]+)", re.IGNORECASE)
_JSON_SECRET_RE = re.compile(
    r'("(?:api_key|apiKey|access_key|token|client_secret|secret|password|authorization)"\s*:\s*")([^"]+)(")',
    re.IGNORECASE,
)
_PLACEHOLDER_PREFIXES = ("your_", "replace_", "changeme", "example_", "<")
_REDACT_FIELD_NAMES = frozenset(
    {
        "authorization",
        "api_key",
        "apikey",
        "token",
        "access_token",
        "secret",
        "client_secret",
        "password",
        "prompt",
        "messages",
        "content",
    }
)


def _active_env_secrets() -> List[str]:
    secrets: List[str] = []
    for key, raw in os.environ.items():
        upper = key.upper()
        if not any(marker in upper for marker in ("API_KEY", "TOKEN", "SECRET", "PASSWORD")):
            continue
        if not raw:
            continue
        cleaned = raw.strip()
        if len(cleaned) < 6:
            continue
        lowered = cleaned.lower()
        if any(lowered.startswith(prefix) for prefix in _PLACEHOLDER_PREFIXES):
            continue
        secrets.append(cleaned)
    return sorted(set(secrets), key=len, reverse=True)


def sanitize_log_text(message: Optional[str]) -> str:
    """Redact credentials, tokens, passwords, and env secrets from log messages."""
    if message is None:
        return ""
    cleaned = _SECRET_QUERY_RE.sub(r"\1=[REDACTED]", str(message))
    cleaned = _EXTENDED_SECRET_RE.sub(r"\1\2[REDACTED]", cleaned)
    cleaned = _BEARER_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _JSON_SECRET_RE.sub(r"\1[REDACTED]\3", cleaned)
    for secret in _active_env_secrets():
        if secret in cleaned:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned


def _sanitize_structured_value(key: str, value: Any) -> Any:
    if key.strip().lower() in _REDACT_FIELD_NAMES:
        return "[REDACTED]"
    if isinstance(value, str):
        return sanitize_log_text(value)
    if isinstance(value, Mapping):
        return {str(k): _sanitize_structured_value(str(k), v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_structured_value(key, item) for item in value]
    return value


def normalize_or_generate_request_id(raw_header: Optional[str]) -> str:
    """Validate an incoming X-Request-ID header or mint a fresh req_ ID."""
    if raw_header:
        candidate = raw_header.strip()
        if _SAFE_REQUEST_ID_RE.match(candidate):
            return candidate
    return f"req_{uuid4().hex[:12]}"


def bind_request_context(
    *,
    request_id: Optional[str] = None,
    endpoint: Optional[str] = None,
    workflow_id: Optional[str] = None,
) -> Dict[str, Token[Optional[str]]]:
    tokens: Dict[str, Token[Optional[str]]] = {}
    if request_id is not None:
        tokens["request_id"] = _REQUEST_ID_CTX.set(request_id)
    if endpoint is not None:
        tokens["endpoint"] = _ENDPOINT_CTX.set(endpoint)
    if workflow_id is not None:
        tokens["workflow_id"] = _WORKFLOW_ID_CTX.set(workflow_id)
    return tokens


def reset_request_context(tokens: Mapping[str, Token[Optional[str]]]) -> None:
    if "request_id" in tokens:
        _REQUEST_ID_CTX.reset(tokens["request_id"])
    if "endpoint" in tokens:
        _ENDPOINT_CTX.reset(tokens["endpoint"])
    if "workflow_id" in tokens:
        _WORKFLOW_ID_CTX.reset(tokens["workflow_id"])


def get_current_request_id() -> Optional[str]:
    return _REQUEST_ID_CTX.get()


def get_current_endpoint() -> Optional[str]:
    return _ENDPOINT_CTX.get()


def get_current_workflow_id() -> Optional[str]:
    return _WORKFLOW_ID_CTX.get()


class StructuredJsonFormatter(logging.Formatter):
    """Secret-safe JSON log formatter including request/workflow correlation metadata."""

    def format(self, record: logging.LogRecord) -> str:
        timestamp = datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat()
        payload: Dict[str, Any] = {
            "timestamp": timestamp,
            "level": record.levelname,
            "logger": record.name,
            "message": sanitize_log_text(record.getMessage()),
        }

        req_id = getattr(record, "request_id", None) or _REQUEST_ID_CTX.get()
        endpoint = getattr(record, "endpoint", None) or _ENDPOINT_CTX.get()
        workflow_id = getattr(record, "workflow_id", None) or _WORKFLOW_ID_CTX.get()

        if req_id:
            payload["request_id"] = req_id
        if endpoint:
            payload["endpoint"] = endpoint
        if workflow_id:
            payload["workflow_id"] = workflow_id

        extra_fields = getattr(record, "structured_fields", None)
        if isinstance(extra_fields, Mapping):
            for k, v in extra_fields.items():
                if v is not None:
                    payload[str(k)] = _sanitize_structured_value(str(k), v)

        if record.exc_info and record.exc_info[0] is not None:
            payload["error_type"] = record.exc_info[0].__name__
            # Deliberately omit formatted stack trace in JSON output to prevent internal path/secret leakage

        return json.dumps(payload, default=str)


def log_structured_event(
    logger_inst: logging.Logger,
    level: int,
    event: str,
    message: str,
    **fields: Any,
) -> None:
    """Emit a structured log record safely carrying event fields without raw secrets."""
    logger_inst.log(
        level,
        message,
        extra={
            "structured_fields": {
                "event": event,
                **fields,
            }
        },
    )


def configure_logging(level_name: str = "INFO") -> None:
    """Configure root JSON logging for TripMate AI and silence raw URL client loggers."""
    numeric_level = getattr(logging, level_name.strip().upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(numeric_level)

    formatter = StructuredJsonFormatter()
    if root.handlers:
        for handler in root.handlers:
            handler.setFormatter(formatter)
    else:
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(formatter)
        root.addHandler(stream_handler)

    # Prevent httpx/httpcore from logging full request URLs carrying query-string API keys
    for noisy_logger in ("httpx", "httpcore", "httpcore.http11", "httpcore.connection"):
        logging.getLogger(noisy_logger).setLevel(logging.WARNING)

