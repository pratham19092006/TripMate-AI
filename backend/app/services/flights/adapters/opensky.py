import time
from typing import Any, Dict, List, Optional

from app.services.flights.base import BaseFlightAdapter
from app.services.flights.models import (
    AircraftStateRecord,
    AircraftTrackingQuery,
    FlightCapability,
    ProviderConnectivityResult,
)
from app.services.providers.base import BaseProvider
from app.services.providers.exceptions import (
    ProviderAuthenticationError,
    ProviderConfigurationError,
    ProviderError,
    ProviderErrorCategory,
)


class OpenSkyFlightAdapter(BaseFlightAdapter):
    """OpenSky Network REST API adapter (OAuth2 client credentials; ADS-B tracking only)."""

    provider_id = "opensky"
    base_url = "https://opensky-network.org/api"
    token_url = (
        "https://auth.opensky-network.org/auth/realms/opensky-network/protocol/openid-connect/token"
    )
    documentation_url = "https://openskynetwork.github.io/opensky-api/rest.html"
    supported_capabilities = (FlightCapability.AIRCRAFT_TRACKING,)

    def __init__(self, provider: BaseProvider, transport=None) -> None:
        super().__init__(provider=provider, transport=transport)
        self._cached_access_token: Optional[str] = None
        self._token_expires_monotonic: float = 0.0

    async def _get_access_token(self) -> str:
        """Obtain or reuse an OAuth2 Bearer access token via client_credentials grant."""
        if self._cached_access_token and time.monotonic() < self._token_expires_monotonic:
            return self._cached_access_token

        client_id = self._get_required_secret("OPENSKY_CLIENT_ID")
        client_secret = self._get_required_secret("OPENSKY_CLIENT_SECRET")

        payload, _, _ = await self._request_json(
            "POST",
            self.token_url,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            form_data={
                "grant_type": "client_credentials",
                "client_id": client_id,
                "client_secret": client_secret,
            },
        )

        if not isinstance(payload, dict) or not payload.get("access_token"):
            err = ProviderAuthenticationError(
                provider_id=self.provider.provider_id,
                message="OpenSky OAuth2 token response missing access_token.",
            )
            self.provider.record_failure(err)
            raise err

        expires_in = int(payload.get("expires_in", 1800))
        self._cached_access_token = str(payload["access_token"])
        self._token_expires_monotonic = time.monotonic() + max(expires_in - 60, 30)
        return self._cached_access_token

    async def verify_connectivity(self) -> ProviderConnectivityResult:
        """Verify OpenSky OAuth2 credentials and REST access via bounded /states/all check."""
        token = await self._get_access_token()
        # Small bounding box (<= 25 sq deg) uses minimum 1 credit per OpenSky docs.
        params = {"lamin": 45.8, "lomin": 5.9, "lamax": 47.8, "lomax": 10.5}

        payload, resp_headers, latency_ms = await self._request_json(
            "GET",
            f"{self.base_url}/states/all",
            params=params,
            headers={"Authorization": f"Bearer {token}"},
        )

        if not isinstance(payload, dict) or "time" not in payload:
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected OpenSky /states/all response format.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        health = self.provider.record_verified_success()
        return ProviderConnectivityResult(
            provider_id=self.provider.provider_id,
            verified_live=True,
            status=health.status,
            endpoint_checked="/states/all (bounded 1-credit check)",
            latency_ms=latency_ms,
            message="OpenSky OAuth2 token exchange and /states/all verified.",
            rate_limit_info=self._extract_rate_limit_headers(resp_headers),
            checked_at=self._now_utc(),
        )

    async def track_aircraft(self, query: AircraftTrackingQuery) -> List[AircraftStateRecord]:
        """Query live ADS-B state vectors (/states/all) or ICAO airport movements."""
        self._require_capability(FlightCapability.AIRCRAFT_TRACKING)
        token = await self._get_access_token()
        headers = {"Authorization": f"Bearer {token}"}

        if query.airport_icao:
            if query.begin_epoch is None or query.end_epoch is None:
                raise ProviderConfigurationError(
                    self.provider.provider_id,
                    "OpenSky airport movement queries require both begin_epoch and end_epoch.",
                )
            endpoint = f"{self.base_url}/flights/{query.direction}"
            payload, _, _ = await self._request_json(
                "GET",
                endpoint,
                params={
                    "airport": query.airport_icao,
                    "begin": query.begin_epoch,
                    "end": query.end_epoch,
                },
                headers=headers,
            )
            if not isinstance(payload, list):
                err = ProviderError(
                    provider_id=self.provider.provider_id,
                    message="Unexpected OpenSky airport flights payload.",
                    category=ProviderErrorCategory.INVALID_RESPONSE,
                )
                self.provider.record_failure(err)
                raise err

            self.provider.record_verified_success()
            return [
                AircraftStateRecord(
                    provider_id=self.provider.provider_id,
                    icao24=str(item.get("icao24", "")),
                    callsign=item.get("callsign").strip() if isinstance(item.get("callsign"), str) else None,
                    last_contact_epoch=item.get("lastSeen"),
                    est_departure_airport_icao=item.get("estDepartureAirport"),
                    est_arrival_airport_icao=item.get("estArrivalAirport"),
                )
                for item in payload
            ]

        params: Dict[str, Any] = {}
        if query.icao24:
            params["icao24"] = query.icao24.lower()
        if query.bbox:
            lamin, lomin, lamax, lomax = query.bbox
            params.update({"lamin": lamin, "lomin": lomin, "lamax": lamax, "lomax": lomax})

        payload, _, _ = await self._request_json(
            "GET",
            f"{self.base_url}/states/all",
            params=params,
            headers=headers,
        )
        if not isinstance(payload, dict):
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected OpenSky /states/all payload.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        self.provider.record_verified_success()
        records: List[AircraftStateRecord] = []
        for vec in payload.get("states") or []:
            if not isinstance(vec, list) or len(vec) < 10:
                continue
            callsign = vec[1].strip() if isinstance(vec[1], str) else None
            records.append(
                AircraftStateRecord(
                    provider_id=self.provider.provider_id,
                    icao24=str(vec[0]),
                    callsign=callsign or None,
                    origin_country=vec[2],
                    last_contact_epoch=vec[4],
                    longitude=vec[5],
                    latitude=vec[6],
                    baro_altitude_m=vec[7],
                    on_ground=vec[8],
                    velocity_mps=vec[9],
                )
            )
        return records

