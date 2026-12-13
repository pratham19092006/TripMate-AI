from typing import Any, Dict, List, Optional

from app.services.buses.base import BaseBusAdapter
from app.services.buses.models import (
    BoardingPoint,
    BusCapability,
    BusConnectivityResult,
    BusFareRecord,
    BusOperatorInfo,
    BusScheduleRecord,
    BusSeatAvailability,
    IntercityBusSearchQuery,
    IntercityBusTrip,
)
from app.services.providers.base import BaseProvider
from app.services.providers.exceptions import (
    ProviderConfigurationError,
    ProviderError,
    ProviderErrorCategory,
)


class ApifyBusAdapter(BaseBusAdapter):
    """Apify API v2 actor-execution adapter (requires an explicit bus scraper actor ID)."""

    provider_id = "apify"
    base_url = "https://api.apify.com/v2"
    documentation_url = "https://docs.apify.com/api/v2"
    supported_capabilities = (
        BusCapability.INTERCITY_BUS_SEARCH,
        BusCapability.ROUTES_AND_SCHEDULES,
        BusCapability.SEAT_AVAILABILITY,
        BusCapability.FARES_AND_PRICING,
        BusCapability.BUS_OPERATORS,
    )

    def __init__(
        self,
        provider: BaseProvider,
        transport=None,
        default_actor_id: Optional[str] = None,
    ) -> None:
        super().__init__(provider=provider, transport=transport)
        self.default_actor_id = default_actor_id

    def _build_headers(self) -> Dict[str, str]:
        token = self._get_required_secret("APIFY_API_TOKEN")
        return {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    async def verify_connectivity(self) -> BusConnectivityResult:
        """Verify APIFY_API_TOKEN via GET /v2/users/me without running any actor."""
        headers = self._build_headers()
        payload, resp_headers, latency_ms = await self._request_json(
            "GET",
            f"{self.base_url}/users/me",
            headers=headers,
        )

        if not isinstance(payload, dict) or "data" not in payload:
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected Apify /v2/users/me response structure.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        health = self.provider.record_verified_success()
        rate_info = self._extract_rate_limit_headers(resp_headers)
        user_data = payload.get("data") or {}
        if isinstance(user_data, dict):
            plan = user_data.get("plan")
            if isinstance(plan, dict) and plan.get("id"):
                rate_info["plan_id"] = plan["id"]

        return BusConnectivityResult(
            provider_id=self.provider.provider_id,
            verified_live=True,
            status=health.status,
            endpoint_checked="/v2/users/me",
            latency_ms=latency_ms,
            message="Apify API v2 token verified via /v2/users/me (no bus actor executed).",
            rate_limit_info=rate_info,
            checked_at=self._now_utc(),
        )

    async def search_intercity_buses(
        self, query: IntercityBusSearchQuery
    ) -> List[IntercityBusTrip]:
        """Run a configured Apify bus actor synchronously and normalize dataset items."""
        self._require_capability(BusCapability.INTERCITY_BUS_SEARCH)
        actor_id = query.actor_id or self.default_actor_id
        if not actor_id:
            raise ProviderConfigurationError(
                self.provider.provider_id,
                "Apify is an actor execution platform and requires an explicit Store actor_id (for example, a verified redBus actor) before bus search can run.",
            )

        headers = self._build_headers()
        actor_input: Dict[str, Any] = {
            "market": query.market,
            "origin": query.origin,
            "destination": query.destination,
            "travelDate": query.travel_date.isoformat(),
            "maxItems": query.max_items,
        }

        payload, _, _ = await self._request_json(
            "POST",
            f"{self.base_url}/acts/{actor_id}/run-sync-get-dataset-items",
            headers=headers,
            json_body=actor_input,
        )

        if not isinstance(payload, list):
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected Apify dataset items response (expected list).",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        self.provider.record_verified_success()
        trips: List[IntercityBusTrip] = []
        for idx, item in enumerate(payload):
            if not isinstance(item, dict):
                continue
            trip_id = str(item.get("tripId") or item.get("id") or f"apify_{idx}")
            operator = BusOperatorInfo(
                provider_id=self.provider.provider_id,
                operator_name=str(item.get("operator") or "Unknown Operator"),
                rating=item.get("rating"),
                review_count=item.get("reviewCount"),
            )
            boarding = [
                BoardingPoint(location=str(bp.get("location", "")), time=bp.get("time"))
                for bp in (item.get("boardingPoints") or [])
                if isinstance(bp, dict)
            ]
            dropping = [
                BoardingPoint(location=str(dp.get("location", "")), time=dp.get("time"))
                for dp in (item.get("droppingPoints") or [])
                if isinstance(dp, dict)
            ]
            schedule = BusScheduleRecord(
                provider_id=self.provider.provider_id,
                trip_id=trip_id,
                bus_type=item.get("busType"),
                origin=str(item.get("source") or query.origin),
                destination=str(item.get("destination") or query.destination),
                departure_time=item.get("departureTime"),
                arrival_time=item.get("arrivalTime"),
                duration=item.get("duration"),
                boarding_points=boarding,
                dropping_points=dropping,
                amenities=list(item.get("amenities") or []),
            )

            seats_raw = item.get("seatsAvailable")
            availability = (
                BusSeatAvailability(
                    provider_id=self.provider.provider_id,
                    trip_id=trip_id,
                    seats_available=int(seats_raw),
                    # Scraped listings are not authorized live SeatSeller inventory.
                    availability_status="UNKNOWN",
                    is_live_confirmed=False,
                )
                if seats_raw is not None
                else None
            )

            fare_raw = item.get("fare")
            fare = (
                BusFareRecord(
                    provider_id=self.provider.provider_id,
                    trip_id=trip_id,
                    fare_amount=float(fare_raw),
                    currency=str(item.get("currency") or "INR"),
                    cancellation_policy=item.get("cancellationPolicy"),
                )
                if fare_raw is not None
                else None
            )

            trips.append(
                IntercityBusTrip(
                    provider_id=self.provider.provider_id,
                    operator=operator,
                    schedule=schedule,
                    availability=availability,
                    fare=fare,
                )
            )
        return trips

