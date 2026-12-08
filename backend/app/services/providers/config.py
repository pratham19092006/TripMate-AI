import os
from enum import Enum
from pathlib import Path
from typing import Dict, Tuple

from dotenv import dotenv_values
from pydantic import BaseModel, Field

from app.core.config import ROOT_ENV_PATH
from app.services.providers.exceptions import ProviderErrorCategory

_PLACEHOLDER_PREFIXES = ("your_", "replace_", "changeme", "example_", "<")
_DOTENV_CACHE: Dict[str, Tuple[int, int, Dict[str, str]]] = {}


class ProviderCategory(str, Enum):
    """Canonical travel & AI provider categories."""

    FLIGHTS = "flights"
    TRAINS = "trains"
    BUSES = "buses"
    PUBLIC_TRANSPORT = "public_transport"
    HOTELS_AND_PLACES = "hotels_and_places"
    MAPS_AND_ROUTING = "maps_and_routing"
    WEATHER = "weather"
    LLM = "llm"


class ProviderRetryPolicy(BaseModel):
    """Retry configuration for transient provider failures."""

    max_retries: int = Field(default=2, ge=0, le=5)
    backoff_seconds: float = Field(default=0.5, ge=0.0, le=30.0)
    retryable_categories: Tuple[ProviderErrorCategory, ...] = (
        ProviderErrorCategory.TIMEOUT,
        ProviderErrorCategory.RATE_LIMIT,
        ProviderErrorCategory.NETWORK,
        ProviderErrorCategory.UPSTREAM_UNAVAILABLE,
    )


class ProviderDefinition(BaseModel):
    """Static metadata and runtime policy for a registered provider."""

    provider_id: str
    display_name: str
    category: ProviderCategory
    secondary_categories: Tuple[ProviderCategory, ...] = ()
    requires_credentials: bool = True
    required_env_vars: Tuple[str, ...] = ()
    optional_env_vars: Tuple[str, ...] = ()
    enabled: bool = True
    priority: int = Field(default=100, ge=1)
    timeout_seconds: float = Field(default=10.0, gt=0.0, le=120.0)
    retry_policy: ProviderRetryPolicy = Field(default_factory=ProviderRetryPolicy)
    capabilities: Tuple[str, ...] = ()
    notes: str = ""


def _is_valid_secret_value(value: str | None) -> bool:
    """Return True if a credential value is non-empty and not an obvious placeholder."""
    if value is None:
        return False
    cleaned = value.strip()
    if not cleaned:
        return False
    lowered = cleaned.lower()
    return not any(lowered.startswith(prefix) for prefix in _PLACEHOLDER_PREFIXES)


def _read_dotenv_cached(env_path: Path) -> Dict[str, str]:
    try:
        stat = env_path.stat()
    except OSError:
        return {}

    cache_key = str(env_path)
    cached = _DOTENV_CACHE.get(cache_key)
    if cached is not None and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
        return cached[2]

    parsed: Dict[str, str] = {}
    file_values = dotenv_values(env_path, encoding="utf-8")
    for key, raw_val in file_values.items():
        if _is_valid_secret_value(raw_val):
            parsed[key] = raw_val.strip()  # type: ignore[union-attr]
    _DOTENV_CACHE[cache_key] = (stat.st_mtime_ns, stat.st_size, parsed)
    return parsed


def load_env_map(env_path: Path = ROOT_ENV_PATH) -> Dict[str, str]:
    """Load non-empty env values from root .env (stat-cached) and process environment."""
    merged = dict(_read_dotenv_cached(env_path)) if env_path.exists() else {}

    for key, raw_val in os.environ.items():
        if _is_valid_secret_value(raw_val):
            merged[key] = raw_val.strip()

    return merged


def resolve_enabled_override(provider_id: str, default_enabled: bool, env_map: Dict[str, str]) -> bool:
    """Check optional PROVIDER_<ID>_ENABLED override in environment."""
    env_key = f"PROVIDER_{provider_id.upper()}_ENABLED"
    raw = env_map.get(env_key)
    if raw is None:
        return default_enabled
    return raw.strip().lower() not in ("0", "false", "no", "off", "disabled")

