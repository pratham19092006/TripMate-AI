from typing import Any, Dict, List

from app.services.buses.base import BaseBusAdapter
from app.services.buses.models import (
    BusCapability,
    BusConnectivityResult,
    BusOperatorInfo,
    GtfsRealtimeFeedRecord,
    PublicTransitDepartureRecord,
    PublicTransitQuery,
    PublicTransitRouteRecord,
    PublicTransitStopRecord,
)
from app.services.providers.exceptions import (
    ProviderConfigurationError,
    ProviderError,
    ProviderErrorCategory,
)


class TransitlandBusAdapter(BaseBusAdapter):
    """Transitland v2 REST API adapter (GTFS/GTFS-RT public transit only; no ticketing)."""

    provider_id = "transitland"
    base_url = "https://transit.land/api/v2/rest"
    documentation_url = "https://www.transit.land/documentation/datastore/api-endpoints"
    supported_capabilities = (
        BusCapability.ROUTES_AND_SCHEDULES,
        BusCapability.BUS_OPERATORS,
        BusCapability.PUBLIC_TRANSIT_GTFS,
    )

    def _build_headers(self) -> Dict[str, str]:
        api_key = self._get_required_secret("TRANSITLAND_API_KEY")
        return {
            "apikey": api_key,
            "Accept": "application/json",
        }

    async def verify_connectivity(self) -> BusConnectivityResult:
        """Verify TRANSITLAND_API_KEY via minimal GET /agencies?limit=1 check."""
        headers = self._build_headers()
        payload, resp_headers, latency_ms = await self._request_json(
            "GET",
            f"{self.base_url}/agencies",
            params={"limit": 1},
            headers=headers,
        )

        if not isinstance(payload, dict) or "agencies" not in payload:
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected Transitland /agencies response structure.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        health = self.provider.record_verified_success()
        return BusConnectivityResult(
            provider_id=self.provider.provider_id,
            verified_live=True,
            status=health.status,
            endpoint_checked="/api/v2/rest/agencies?limit=1",
            latency_ms=latency_ms,
            message="Transitland v2 REST API connectivity verified.",
            rate_limit_info=self._extract_rate_limit_headers(resp_headers),
            checked_at=self._now_utc(),
        )

    async def search_operators(self, name_query: str = "", limit: int = 20) -> List[BusOperatorInfo]:
        """Search public transit agencies via GET /agencies."""
        self._require_capability(BusCapability.BUS_OPERATORS)
        headers = self._build_headers()
        params: Dict[str, Any] = {"limit": limit}
        if name_query.strip():
            params["agency_name"] = name_query.strip()

        payload, _, _ = await self._request_json(
            "GET",
            f"{self.base_url}/agencies",
            params=params,
            headers=headers,
        )
        agencies = payload.get("agencies", []) if isinstance(payload, dict) else []
        self.provider.record_verified_success()

        return [
            BusOperatorInfo(
                provider_id=self.provider.provider_id,
                operator_id=a.get("onestop_id") or a.get("agency_id"),
                operator_name=str(a.get("agency_name") or a.get("name") or "Unknown Agency"),
            )
            for a in agencies
        ]

    async def search_public_transit_routes(
        self, query: PublicTransitQuery
    ) -> List[PublicTransitRouteRecord]:
        """Search GTFS transit routes via GET /routes (default route_type=3 for bus)."""
        self._require_capability(BusCapability.PUBLIC_TRANSIT_GTFS)
        headers = self._build_headers()
        params: Dict[str, Any] = {"limit": query.limit}
        if query.route_type is not None:
            params["route_type"] = query.route_type
        if query.latitude is not None and query.longitude is not None:
            params.update({"lat": query.latitude, "lon": query.longitude, "radius": query.radius_meters})

        payload, _, _ = await self._request_json(
            "GET",
            f"{self.base_url}/routes",
            params=params,
            headers=headers,
        )
        routes = payload.get("routes", []) if isinstance(payload, dict) else []
        self.provider.record_verified_success()

        records: List[PublicTransitRouteRecord] = []
        for r in routes:
            agency = r.get("agency") or {}
            records.append(
                PublicTransitRouteRecord(
                    provider_id=self.provider.provider_id,
                    onestop_id=str(r.get("onestop_id") or ""),
                    route_short_name=r.get("route_short_name"),
                    route_long_name=r.get("route_long_name"),
                    route_type=r.get("route_type"),
                    operator_onestop_id=agency.get("onestop_id") or r.get("operator_onestop_id"),
                    operator_name=agency.get("agency_name"),
                )
            )
        return records

    async def search_public_transit_stops(
        self, query: PublicTransitQuery
    ) -> List[PublicTransitStopRecord]:
        """Search GTFS transit stops via GET /stops."""
        self._require_capability(BusCapability.PUBLIC_TRANSIT_GTFS)
        headers = self._build_headers()
        params: Dict[str, Any] = {"limit": query.limit}
        if query.latitude is not None and query.longitude is not None:
            params.update({"lat": query.latitude, "lon": query.longitude, "radius": query.radius_meters})

        payload, _, _ = await self._request_json(
            "GET",
            f"{self.base_url}/stops",
            params=params,
            headers=headers,
        )
        stops = payload.get("stops", []) if isinstance(payload, dict) else []
        self.provider.record_verified_success()

        records: List[PublicTransitStopRecord] = []
        for s in stops:
            geom = s.get("geometry") or {}
            coords = geom.get("coordinates") if isinstance(geom, dict) else None
            lon = coords[0] if isinstance(coords, list) and len(coords) >= 2 else None
            lat = coords[1] if isinstance(coords, list) and len(coords) >= 2 else None
            serving = [
                str(rs.get("route_onestop_id"))
                for rs in (s.get("routes_serving_stop") or [])
                if isinstance(rs, dict) and rs.get("route_onestop_id")
            ]
            records.append(
                PublicTransitStopRecord(
                    provider_id=self.provider.provider_id,
                    onestop_id=str(s.get("onestop_id") or ""),
                    stop_name=str(s.get("stop_name") or s.get("name") or ""),
                    latitude=lat,
                    longitude=lon,
                    serving_route_ids=serving,
                )
            )
        return records

    async def get_stop_departures(
        self, query: PublicTransitQuery
    ) -> List[PublicTransitDepartureRecord]:
        """Fetch scheduled & real-time departures via GET /stops/{stop_key}/departures."""
        self._require_capability(BusCapability.PUBLIC_TRANSIT_GTFS)
        if not query.stop_key:
            raise ProviderConfigurationError(
                self.provider.provider_id,
                "Transitland stop departures require stop_key (stop Onestop ID).",
            )

        headers = self._build_headers()
        payload, _, _ = await self._request_json(
            "GET",
            f"{self.base_url}/stops/{query.stop_key}/departures",
            params={"next": query.next_seconds, "limit": query.limit},
            headers=headers,
        )

        stops = payload.get("stops", []) if isinstance(payload, dict) else []
        raw_deps = (
            stops[0].get("departures", [])
            if stops and isinstance(stops[0], dict)
            else (payload.get("departures", []) if isinstance(payload, dict) else [])
        )
        self.provider.record_verified_success()

        records: List[PublicTransitDepartureRecord] = []
        for dep in raw_deps:
            trip = dep.get("trip") or {}
            route = trip.get("route") or dep.get("route") or {}
            agency = route.get("agency") or dep.get("agency") or {}
            dep_time = dep.get("departure") or {}
            records.append(
                PublicTransitDepartureRecord(
                    provider_id=self.provider.provider_id,
                    stop_onestop_id=query.stop_key,
                    route_onestop_id=route.get("onestop_id"),
                    route_short_name=route.get("route_short_name"),
                    agency_name=agency.get("agency_name"),
                    scheduled_departure=dep_time.get("scheduled") if isinstance(dep_time, dict) else dep.get("departure_time"),
                    estimated_departure=dep_time.get("estimated") if isinstance(dep_time, dict) else None,
                    delay_seconds=dep_time.get("delay") if isinstance(dep_time, dict) else None,
                )
            )
        return records

    async def list_gtfs_rt_feeds(self, limit: int = 20) -> List[GtfsRealtimeFeedRecord]:
        """Discover GTFS-Realtime feeds via GET /feeds?spec=gtfs-rt."""
        self._require_capability(BusCapability.PUBLIC_TRANSIT_GTFS)
        headers = self._build_headers()
        payload, _, _ = await self._request_json(
            "GET",
            f"{self.base_url}/feeds",
            params={"spec": "gtfs-rt", "limit": limit},
            headers=headers,
        )
        feeds = payload.get("feeds", []) if isinstance(payload, dict) else []
        self.provider.record_verified_success()

        records: List[GtfsRealtimeFeedRecord] = []
        for f in feeds:
            urls = f.get("urls") or {}
            auth = f.get("authorization") or {}
            records.append(
                GtfsRealtimeFeedRecord(
                    provider_id=self.provider.provider_id,
                    onestop_id=str(f.get("onestop_id") or ""),
                    spec=str(f.get("spec") or "gtfs-rt"),
                    feed_url=urls.get("realtime_vehicle_positions") or urls.get("static_current"),
                    authorization_type=auth.get("type"),
                )
            )
        return records

