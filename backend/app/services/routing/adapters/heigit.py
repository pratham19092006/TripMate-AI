from app.services.routing.adapters.ors_common import OpenRouteServiceBaseAdapter
from app.services.routing.models import RoutingCapability


class HeiGITRoutingAdapter(OpenRouteServiceBaseAdapter):
    """HeiGIT OpenRouteService API v2 adapter using HEIGIT_API_KEY."""

    provider_id = "heigit"
    api_key_env_var = "HEIGIT_API_KEY"
    base_url = "https://api.heigit.org/openrouteservice/v2"
    documentation_url = "https://openrouteservice.org/dev/#/api-docs"
    supported_capabilities = (
        RoutingCapability.DIRECTIONS,
        RoutingCapability.DISTANCE_MATRIX,
        RoutingCapability.GEOCODING,
    )

