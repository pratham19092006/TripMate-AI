from functools import lru_cache
import json
from pathlib import Path
from typing import Annotated, List, Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


ROOT_ENV_PATH = Path(__file__).resolve().parents[3] / ".env"
DEFAULT_DATABASE_PATH = Path(__file__).resolve().parents[2] / "data" / "tripmate.db"
DEFAULT_DATABASE_URL = f"sqlite:///{DEFAULT_DATABASE_PATH.as_posix()}"
DEFAULT_GEMINI_MODEL_ID = "gemini-2.5-flash"
DEFAULT_GROQ_MODEL_ID = "llama-3.3-70b-versatile"
DEFAULT_OPENROUTER_MODEL_ID = "meta-llama/llama-3.3-70b-instruct"
DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_GROQ_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_LLM_SAFETY_MARGIN_TOKENS = 512
DEFAULT_OPENROUTER_CONTEXT_WINDOW = 131_072
DEFAULT_GEMINI_CONTEXT_WINDOW = 1_048_576
DEFAULT_GROQ_CONTEXT_WINDOW = 131_072


def normalize_origin_url(raw: Optional[str]) -> Optional[str]:
    """Normalize a configured frontend URL or Render hostname into an origin URL."""
    if raw is None:
        return None
    cleaned = raw.strip().rstrip("/")
    if not cleaned:
        return None
    if cleaned.startswith(("http://", "https://")):
        return cleaned
    scheme = "http://" if cleaned.startswith(("localhost", "127.0.0.1")) else "https://"
    return f"{scheme}{cleaned}"


class Settings(BaseSettings):
    """Application settings loaded from the canonical root .env file and process env."""

    app_name: str = "TripMate AI API"
    app_version: str = "0.1.0"
    environment: str = "development"
    debug: bool = Field(default=False)
    log_level: str = Field(default="INFO")
    enable_api_docs: Optional[bool] = Field(default=None)
    max_request_body_bytes: int = Field(default=1_048_576, ge=1024, le=50_000_000)

    def is_production(self) -> bool:
        return self.environment.strip().lower() == "production"

    def is_debug_enabled(self) -> bool:
        """Disable debug mode unconditionally in production."""
        return False if self.is_production() else bool(self.debug)

    def effective_log_level(self) -> str:
        level = (self.log_level or "INFO").strip().upper()
        if level not in ("CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"):
            level = "INFO"
        if self.is_production() and level == "DEBUG":
            return "INFO"
        return level

    def effective_docs_enabled(self) -> bool:
        if self.enable_api_docs is None:
            return not self.is_production()
        return bool(self.enable_api_docs)
    cors_origins: Annotated[List[str], NoDecode] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]
    frontend_url: Optional[str] = Field(default=None)
    cors_origin_regex: Optional[str] = Field(default=None)

    @field_validator("cors_origins", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: object) -> List[str]:
        if value is None:
            return []
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return []
            if stripped.startswith("["):
                parsed = json.loads(stripped)
                if isinstance(parsed, list):
                    raw_items = [str(item) for item in parsed]
                else:
                    raise ValueError("CORS_ORIGINS JSON must be an array of origin strings.")
            else:
                raw_items = stripped.split(",")
        elif isinstance(value, (list, tuple, set)):
            raw_items = [str(item) for item in value]
        else:
            raise ValueError("CORS_ORIGINS must be a comma-separated string or JSON list.")

        normalized: List[str] = []
        seen = set()
        for item in raw_items:
            origin = normalize_origin_url(item)
            if origin and origin not in seen:
                seen.add(origin)
                normalized.append(origin)
        return normalized

    @field_validator("frontend_url", mode="before")
    @classmethod
    def clean_frontend_url(cls, value: object) -> Optional[str]:
        if value is None:
            return None
        return normalize_origin_url(str(value))

    @field_validator("cors_origin_regex", mode="before")
    @classmethod
    def clean_cors_origin_regex(cls, value: object) -> Optional[str]:
        if value is None:
            return None
        cleaned = str(value).strip()
        return cleaned or None

    def get_effective_cors_origins(self) -> List[str]:
        """Return deduplicated CORS origins combining CORS_ORIGINS and FRONTEND_URL."""
        origins: List[str] = []
        seen = set()
        for candidate in [*self.cors_origins, *( [self.frontend_url] if self.frontend_url else [] )]:
            normalized = normalize_origin_url(candidate)
            if normalized and normalized not in seen:
                seen.add(normalized)
                origins.append(normalized)
        return origins

    # Cloud LLM Providers: Google Gemini (primary) -> Groq (fallback) -> OpenRouter (backup)
    gemini_api_key: Optional[str] = Field(default=None)
    gemini_model_id: str = Field(default=DEFAULT_GEMINI_MODEL_ID)
    gemini_base_url: str = Field(default=DEFAULT_GEMINI_BASE_URL)
    groq_api_key: Optional[str] = Field(default=None)
    groq_model_id: str = Field(default=DEFAULT_GROQ_MODEL_ID)
    groq_base_url: str = Field(default=DEFAULT_GROQ_BASE_URL)
    openrouter_api_key: Optional[str] = Field(default=None)
    openrouter_model_id: str = Field(default=DEFAULT_OPENROUTER_MODEL_ID)
    openrouter_base_url: str = Field(default=DEFAULT_OPENROUTER_BASE_URL)
    llm_timeout_seconds: float = Field(default=30.0, gt=0.0, le=120.0)
    llm_connect_timeout_seconds: float = Field(default=5.0, gt=0.0, le=60.0)
    llm_max_retries: int = Field(default=0, ge=0, le=5)
    llm_safety_margin_tokens: int = Field(default=DEFAULT_LLM_SAFETY_MARGIN_TOKENS, ge=0, le=50_000)
    llm_max_input_tokens: Optional[int] = Field(default=None, ge=1)
    openrouter_context_window: int = Field(default=DEFAULT_OPENROUTER_CONTEXT_WINDOW, ge=1)
    gemini_context_window: int = Field(default=DEFAULT_GEMINI_CONTEXT_WINDOW, ge=1)
    groq_context_window: int = Field(default=DEFAULT_GROQ_CONTEXT_WINDOW, ge=1)

    @field_validator("llm_max_input_tokens", mode="before")
    @classmethod
    def _empty_max_input_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value
    provider_connect_timeout_seconds: float = Field(default=5.0, gt=0.0, le=60.0)
    provider_max_retry_wait_seconds: float = Field(default=5.0, ge=0.0, le=120.0)
    provider_circuit_failure_threshold: int = Field(default=3, ge=1, le=20)
    provider_circuit_cooldown_seconds: int = Field(default=60, ge=1, le=3600)
    provider_cache_enabled: bool = Field(default=True)
    rate_limit_enabled: bool = Field(default=True)
    rate_limit_plan_requests: int = Field(default=30, ge=1)
    rate_limit_plan_window_seconds: int = Field(default=60, ge=1)
    rate_limit_llm_requests: int = Field(default=60, ge=1)
    rate_limit_llm_window_seconds: int = Field(default=60, ge=1)
    rate_limit_recommendations_requests: int = Field(default=60, ge=1)
    rate_limit_recommendations_window_seconds: int = Field(default=60, ge=1)
    rate_limit_default_requests: int = Field(default=240, ge=1)
    rate_limit_default_window_seconds: int = Field(default=60, ge=1)
    clarification_session_ttl_seconds: float = Field(default=1800.0, gt=0.0, le=86400.0)
    database_url: str = Field(default=DEFAULT_DATABASE_URL)

    model_config = SettingsConfigDict(
        env_file=str(ROOT_ENV_PATH),
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()

