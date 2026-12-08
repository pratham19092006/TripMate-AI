from typing import Tuple

from app.services.buses.base import BaseBusAdapter
from app.services.buses.models import BusCapability, BusConnectivityResult
from app.services.providers.exceptions import ProviderConfigurationError


class RedBusBusAdapter(BaseBusAdapter):
    """redBus SeatSeller Partner API adapter (closed B2B partner integration)."""

    provider_id = "redbus"
    base_url = ""  # Closed partner API; base URL and version depend on SeatSeller onboarding.
    documentation_url = "https://www.seatseller.in"
    supported_capabilities: Tuple[BusCapability, ...] = ()

    async def verify_connectivity(self) -> BusConnectivityResult:
        """Fail explicitly until approved SeatSeller partner credentials & endpoint docs exist."""
        self._ensure_ready()
        raw_key = self._get_required_secret("REDBUS_API_KEY")

        if raw_key.startswith("apify_api_"):
            err = ProviderConfigurationError(
                self.provider.provider_id,
                "REDBUS_API_KEY holds an Apify token rather than direct redBus SeatSeller partner credentials; use ApifyBusAdapter for actor-based lookups.",
            )
            self.provider.record_failure(err)
            raise err

        err = ProviderConfigurationError(
            self.provider.provider_id,
            "redBus SeatSeller is a closed B2B partner API; partner-approved base URL, OAuth/API credentials, and endpoint documentation are required before live verification.",
        )
        self.provider.record_failure(err)
        raise err

