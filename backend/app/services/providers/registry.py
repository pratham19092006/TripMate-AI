from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional

from dotenv import dotenv_values

from app.core.config import ROOT_ENV_PATH
from app.services.providers.base import (
    BaseProvider,
    ProviderConfigValidation,
    ProviderPublicSummary,
)
from app.services.providers.config import (
    ProviderCategory,
    ProviderDefinition,
    _is_valid_secret_value,
    load_env_map,
    resolve_enabled_override,
)
from app.services.providers.exceptions import ProviderNotFoundError
from app.services.providers.health import ProviderHealthState
from app.services.providers.resilience import (
    ProviderResilienceConfig,
    ProviderResponseCache,
)


class RegisteredProvider(BaseProvider):
    """Concrete Phase 2.1 registry entry wrapping metadata, credentials, and health state."""


_DEFAULT_PROVIDER_DEFINITIONS: tuple[ProviderDefinition, ...] = (
    # ==========================================
    # FLIGHTS
    # ==========================================
    ProviderDefinition(
        provider_id="serpapi",
        display_name="SerpApi (Google Flights & Hotels)",
        category=ProviderCategory.FLIGHTS,
        secondary_categories=(ProviderCategory.HOTELS_AND_PLACES,),
        required_env_vars=("SERPAPI_API_KEY",),
        priority=10,
        timeout_seconds=12.0,
        capabilities=("flight_search", "fare_comparison", "hotel_search", "live_hotel_pricing"),
    ),
    ProviderDefinition(
        provider_id="duffel",
        display_name="Duffel Flights",
        category=ProviderCategory.FLIGHTS,
        required_env_vars=("DUFFEL_API_TOKEN",),
        priority=20,
        timeout_seconds=12.0,
        capabilities=("flight_offers", "cabin_classes"),
    ),
    ProviderDefinition(
        provider_id="oag",
        display_name="OAG Flight Info",
        category=ProviderCategory.FLIGHTS,
        required_env_vars=("OAG_API_KEY",),
        priority=30,
        timeout_seconds=12.0,
        capabilities=("flight_schedules", "flight_status"),
    ),
    ProviderDefinition(
        provider_id="oag_connections",
        display_name="OAG Connection & Master Data",
        category=ProviderCategory.FLIGHTS,
        required_env_vars=("OAG_CONNECTION_MASTERDATA_API_KEY",),
        priority=35,
        timeout_seconds=12.0,
        capabilities=("flight_connections", "airline_masterdata"),
    ),
    ProviderDefinition(
        provider_id="aviationstack",
        display_name="Aviationstack",
        category=ProviderCategory.FLIGHTS,
        required_env_vars=("AVIATIONSTACK_API_KEY",),
        priority=40,
        timeout_seconds=10.0,
        capabilities=("live_flights", "airline_routes"),
    ),
    ProviderDefinition(
        provider_id="opensky",
        display_name="OpenSky Network",
        category=ProviderCategory.FLIGHTS,
        required_env_vars=("OPENSKY_CLIENT_ID", "OPENSKY_CLIENT_SECRET"),
        priority=50,
        timeout_seconds=10.0,
        capabilities=("live_aircraft_tracking", "airport_arrivals_departures"),
    ),
    # ==========================================
    # TRAINS
    # ==========================================
    ProviderDefinition(
        provider_id="railcore",
        display_name="RailCore",
        category=ProviderCategory.TRAINS,
        required_env_vars=("RAILCORE_API_KEY",),
        priority=10,
        timeout_seconds=10.0,
        capabilities=("train_schedules", "rail_routes"),
    ),
    ProviderDefinition(
        provider_id="railradar",
        display_name="RailRadar",
        category=ProviderCategory.TRAINS,
        required_env_vars=("RAILRADAR_API_KEY",),
        priority=20,
        timeout_seconds=10.0,
        capabilities=("live_train_status", "station_boards"),
    ),
    # ==========================================
    # BUSES & PUBLIC TRANSPORT
    # ==========================================
    ProviderDefinition(
        provider_id="redbus",
        display_name="redBus",
        category=ProviderCategory.BUSES,
        required_env_vars=("REDBUS_API_KEY",),
        priority=10,
        timeout_seconds=10.0,
        capabilities=("bus_routes", "bus_fares"),
    ),
    ProviderDefinition(
        provider_id="apify",
        display_name="Apify Actors",
        category=ProviderCategory.BUSES,
        secondary_categories=(ProviderCategory.HOTELS_AND_PLACES,),
        required_env_vars=("APIFY_API_TOKEN",),
        priority=20,
        timeout_seconds=20.0,
        capabilities=("bus_search_actors", "fallback_bus_scraping", "hotel_search_actors"),
    ),
    ProviderDefinition(
        provider_id="transitland",
        display_name="Transitland",
        category=ProviderCategory.BUSES,
        secondary_categories=(ProviderCategory.PUBLIC_TRANSPORT,),
        required_env_vars=("TRANSITLAND_API_KEY",),
        priority=30,
        timeout_seconds=10.0,
        capabilities=("gtfs_feeds", "local_buses", "public_transit"),
    ),
    # ==========================================
    # HOTELS AND PLACES
    # ==========================================
    ProviderDefinition(
        provider_id="geoapify",
        display_name="Geoapify Places",
        category=ProviderCategory.HOTELS_AND_PLACES,
        required_env_vars=("GEOAPIFY_API_KEY",),
        priority=30,
        timeout_seconds=10.0,
        capabilities=("places_search", "accommodation_pois", "geocoding"),
    ),
    # ==========================================
    # MAPS AND ROUTING
    # ==========================================
    ProviderDefinition(
        provider_id="heigit",
        display_name="HeiGIT (OpenRouteService)",
        category=ProviderCategory.MAPS_AND_ROUTING,
        required_env_vars=("HEIGIT_API_KEY",),
        priority=10,
        timeout_seconds=10.0,
        capabilities=("directions", "isochrones", "distance_matrix"),
    ),
    ProviderDefinition(
        provider_id="openrouteservice",
        display_name="OpenRouteService",
        category=ProviderCategory.MAPS_AND_ROUTING,
        required_env_vars=("OPENROUTESERVICE_API_KEY",),
        priority=20,
        timeout_seconds=10.0,
        capabilities=("directions", "routing"),
        notes="Dedicated key not configured; HEIGIT_API_KEY is available.",
    ),
    # ==========================================
    # WEATHER
    # ==========================================
    ProviderDefinition(
        provider_id="open_meteo",
        display_name="Open-Meteo Forecast",
        category=ProviderCategory.WEATHER,
        requires_credentials=False,
        required_env_vars=(),
        priority=10,
        timeout_seconds=8.0,
        capabilities=("weather_forecast", "historical_weather"),
        notes="Public keyless API; no API key required.",
    ),
    # ==========================================
    # LLM PROVIDERS
    # ==========================================
    ProviderDefinition(
        provider_id="gemini",
        display_name="Google Gemini",
        category=ProviderCategory.LLM,
        required_env_vars=("GEMINI_API_KEY",),
        priority=10,
        timeout_seconds=30.0,
        capabilities=("intent_extraction", "structured_json", "clarification", "trip_modification"),
        notes="Primary cloud LLM provider.",
    ),
    ProviderDefinition(
        provider_id="groq",
        display_name="Groq API",
        category=ProviderCategory.LLM,
        required_env_vars=("GROQ_API_KEY",),
        priority=20,
        timeout_seconds=30.0,
        capabilities=("fast_inference", "structured_json", "fallback_llm"),
        notes="Fallback cloud LLM provider via Groq OpenAI-compatible API; requires GROQ_API_KEY.",
    ),
    ProviderDefinition(
        provider_id="openrouter",
        display_name="OpenRouter",
        category=ProviderCategory.LLM,
        required_env_vars=("OPENROUTER_API_KEY",),
        priority=30,
        timeout_seconds=30.0,
        capabilities=("multi_model_backup", "structured_json", "experimental_llm"),
        notes="Additional backup/experimental cloud LLM provider.",
    ),
)


class ProviderRegistry:
    """Central registry for discovering, validating, and selecting API providers."""

    def __init__(
        self,
        env_path: Path = ROOT_ENV_PATH,
        *,
        resilience_config: Optional[ProviderResilienceConfig] = None,
        response_cache: Optional[ProviderResponseCache] = None,
    ) -> None:
        self._env_path = env_path
        self._providers: Dict[str, BaseProvider] = {}
        self.resilience_config = resilience_config or ProviderResilienceConfig.from_env()
        self.response_cache = response_cache or ProviderResponseCache(
            enabled=self.resilience_config.cache_enabled,
            max_entries=self.resilience_config.cache_max_entries,
        )

    def register(self, provider: BaseProvider) -> None:
        """Register or replace a provider instance by provider_id."""
        if getattr(provider, "_response_cache", None) is None:
            provider._response_cache = self.response_cache
        if getattr(provider, "resilience_config", None) is None:
            provider.resilience_config = self.resilience_config
        self._providers[provider.provider_id] = provider

    def get(self, provider_id: str) -> BaseProvider:
        """Return a registered provider or raise ProviderNotFoundError."""
        provider = self._providers.get(provider_id)
        if provider is None:
            raise ProviderNotFoundError(provider_id)
        return provider

    def list_all(self) -> List[BaseProvider]:
        """Return all registered providers sorted by category and priority."""
        return sorted(
            self._providers.values(),
            key=lambda p: (p.category.value, p.definition.priority, p.provider_id),
        )

    def get_by_category(
        self,
        category: ProviderCategory,
        include_secondary: bool = True,
    ) -> List[BaseProvider]:
        """Return registered providers matching a category, sorted by priority."""
        matches = [
            p
            for p in self._providers.values()
            if p.category == category
            or (include_secondary and category in p.definition.secondary_categories)
        ]
        return sorted(matches, key=lambda p: (p.definition.priority, p.provider_id))

    def get_fallback_candidates(
        self,
        category: ProviderCategory,
        include_secondary: bool = True,
    ) -> List[BaseProvider]:
        """Return priority-ordered providers eligible for live execution and fallback."""
        return [
            p
            for p in self.get_by_category(category, include_secondary=include_secondary)
            if p.is_eligible_for_fallback()
        ]

    def validate_all(self) -> Dict[str, ProviderConfigValidation]:
        """Validate configuration and credential presence for all providers."""
        return {
            provider.provider_id: provider.validate_configuration()
            for provider in self.list_all()
        }

    def get_health_report(self) -> Dict[str, ProviderHealthState]:
        """Return current health status for every registered provider."""
        return {
            provider.provider_id: provider.get_health()
            for provider in self.list_all()
        }

    def summarize(
        self,
        category: Optional[ProviderCategory] = None,
    ) -> List[ProviderPublicSummary]:
        """Return secret-free provider summaries, optionally filtered by category."""
        providers = (
            self.get_by_category(category)
            if category is not None
            else self.list_all()
        )
        return [provider.to_public_summary() for provider in providers]

    def discover_unregistered_env_vars(self) -> List[str]:
        """Return names of populated API-like keys in .env not assigned to any provider."""
        if not self._env_path.exists():
            return []

        claimed_vars = set()
        for provider in self._providers.values():
            claimed_vars.update(provider.definition.required_env_vars)
            claimed_vars.update(provider.definition.optional_env_vars)

        file_keys = dotenv_values(self._env_path, encoding="utf-8")
        unregistered: List[str] = []
        for key, value in file_keys.items():
            if not value or not value.strip():
                continue
            if key in claimed_vars:
                continue
            # Ignore deprecated GROK_API_KEY left in root .env without aliasing it to Groq
            if key == "GROK_API_KEY":
                continue
            if key.startswith(
                (
                    "PROVIDER_",
                    "APP_",
                    "CORS_",
                    "ENVIRONMENT",
                    "FRONTEND_URL",
                    "CLARIFICATION_",
                    "DATABASE_",
                    "TRIPMATE_",
                    "LLM_",
                    "RATE_LIMIT_",
                    "PYTHON_VERSION",
                    "NODE_VERSION",
                    "PORT",
                    "RENDER_",
                    "VITE_",
                    "DEBUG",
                    "LOG_LEVEL",
                    "ENABLE_API_DOCS",
                    "MAX_REQUEST_BODY_BYTES",
                    "GEMINI_MODEL_",
                    "GEMINI_BASE_",
                    "GROQ_MODEL_",
                    "GROQ_BASE_",
                    "OPENROUTER_MODEL_",
                    "OPENROUTER_BASE_",
                )
            ):
                continue
            unregistered.append(key)
        return sorted(unregistered)


def create_default_registry(
    env_path: Path = ROOT_ENV_PATH,
    env_override: Optional[Dict[str, str]] = None,
    resilience_config: Optional[ProviderResilienceConfig] = None,
    response_cache: Optional[ProviderResponseCache] = None,
) -> ProviderRegistry:
    """Build a ProviderRegistry populated with all TripMate AI providers."""
    if env_override is not None:
        env_map = {
            key: val.strip()
            for key, val in env_override.items()
            if _is_valid_secret_value(val)
        }
        resolved_resilience = resilience_config or ProviderResilienceConfig.from_env(env_map=env_map)
    else:
        env_map = load_env_map(env_path)
        resolved_resilience = resilience_config or ProviderResilienceConfig.from_env(env_map=env_map)
    registry = ProviderRegistry(
        env_path=env_path,
        resilience_config=resolved_resilience,
        response_cache=response_cache,
    )

    for base_def in _DEFAULT_PROVIDER_DEFINITIONS:
        enabled = resolve_enabled_override(base_def.provider_id, base_def.enabled, env_map)
        definition = base_def.model_copy(update={"enabled": enabled})

        provider_creds: Dict[str, str] = {}
        for var in (*definition.required_env_vars, *definition.optional_env_vars):
            val = env_map.get(var)
            if val:
                provider_creds[var] = val

        registry.register(
            RegisteredProvider(
                definition=definition,
                credentials=provider_creds,
                circuit_failure_threshold=resolved_resilience.circuit_failure_threshold,
                circuit_cooldown_seconds=resolved_resilience.circuit_cooldown_seconds,
                circuit_max_cooldown_seconds=resolved_resilience.circuit_max_cooldown_seconds,
                resilience_config=resolved_resilience,
                response_cache=registry.response_cache,
            )
        )

    return registry


@lru_cache
def get_provider_registry() -> ProviderRegistry:
    """Return cached singleton ProviderRegistry for the application."""
    return create_default_registry()
