from app.services.routing.adapters.ors_common import OpenRouteServiceBaseAdapter
from app.services.routing.models import RoutingCapability


class OpenRouteServiceRoutingAdapter(OpenRouteServiceBaseAdapter):
    """OpenRouteService Cloud API v2 adapter using OPENROUTESERVICE_API_KEY."""

    provider_id = "openrouteservice"
    api_key_env_var = "OPENROUTESERVICE_API_KEY"
    base_url = "https://api.openrouteservice.org/v2"
    documentation_url = "https://openrouteservice.org/dev/#/api-docs"
    supported_capabilities = (
        RoutingCapability.DIRECTIONS,
        RoutingCapability.DISTANCE_MATRIX,
        RoutingCapability.GEOCODING,
    )

