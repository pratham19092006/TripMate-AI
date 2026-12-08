from typing import Any, Dict, List

from app.services.providers.exceptions import ProviderError, ProviderErrorCategory
from app.services.routing.base import BaseRoutingAdapter
from app.services.routing.models import (
    DirectionsQuery,
    DistanceMatrixResult,
    GeoCoordinate,
    GeocodeQuery,
    GeocodeResult,
    MatrixQuery,
    RouteResult,
    RouteStep,
    RoutingCapability,
    RoutingConnectivityResult,
)


class OpenRouteServiceBaseAdapter(BaseRoutingAdapter):
    """Shared OpenRouteService v2 client base used by HeiGIT and OpenRouteService adapters."""

    api_key_env_var: str
    geocode_url: str = "https://api.openrouteservice.org/geocode/search"

    def _build_headers(self) -> Dict[str, str]:
        api_key = self._get_required_secret(self.api_key_env_var)
        return {
            "Authorization": api_key,
            "Accept": "application/json, application/geo+json",
            "Content-Type": "application/json",
        }

    async def verify_connectivity(self) -> RoutingConnectivityResult:
        """Verify ORS/HeiGIT key via minimal GET /v2/directions/driving-car/geojson probe."""
        headers = self._build_headers()
        payload, resp_headers, latency_ms = await self._request_json(
            "GET",
            f"{self.base_url}/directions/driving-car/geojson",
            params={"start": "8.681495,49.41461", "end": "8.687872,49.420318"},
            headers=headers,
        )

        if (
            not isinstance(payload, dict)
            or payload.get("type") != "FeatureCollection"
            or not isinstance(payload.get("features"), list)
        ):
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected OpenRouteService GeoJSON response.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        health = self.provider.record_verified_success()
        return RoutingConnectivityResult(
            provider_id=self.provider.provider_id,
            verified_live=True,
            status=health.status,
            endpoint_checked="/v2/directions/driving-car/geojson",
            latency_ms=latency_ms,
            message=f"{self.provider.display_name} directions API verified.",
            rate_limit_info=self._extract_rate_limit_headers(resp_headers),
            checked_at=self._now_utc(),
        )

    async def get_directions(self, query: DirectionsQuery) -> RouteResult:
        """Compute route geometry, distance, duration, and steps via POST /directions/{profile}/geojson."""
        self._require_capability(RoutingCapability.DIRECTIONS)
        headers = self._build_headers()
        body: Dict[str, Any] = {
            "coordinates": [[wp.longitude, wp.latitude] for wp in query.waypoints],
        }
        if query.preference:
            body["preference"] = query.preference

        resilience_cfg = getattr(self.provider, "resilience_config", None)
        routing_ttl = resilience_cfg.cache_routing_ttl_seconds if resilience_cfg else 1800.0
        payload, _, _ = await self._request_json(
            "POST",
            f"{self.base_url}/directions/{query.profile.value}/geojson",
            headers=headers,
            json_body=body,
            cache_ttl_seconds=routing_ttl,
            cacheable=True,
        )

        features = payload.get("features") if isinstance(payload, dict) else None
        if not isinstance(features, list) or not features:
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Routing response did not return any route features.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        self.provider.record_verified_success()
        feature = features[0]
        props = feature.get("properties") or {}
        summary = props.get("summary") or {}
        geom = feature.get("geometry") or {}
        raw_coords = geom.get("coordinates") or []

        geometry_coords = [
            GeoCoordinate(latitude=float(c[1]), longitude=float(c[0]))
            for c in raw_coords
            if isinstance(c, list) and len(c) >= 2
        ]

        steps: List[RouteStep] = []
        for seg in props.get("segments") or []:
            for st in seg.get("steps") or []:
                steps.append(
                    RouteStep(
                        instruction=str(st.get("instruction") or ""),
                        distance_meters=float(st.get("distance", 0.0)),
                        duration_seconds=float(st.get("duration", 0.0)),
                        name=st.get("name"),
                    )
                )

        return RouteResult(
            provider_id=self.provider.provider_id,
            profile=query.profile,
            distance_meters=float(summary.get("distance", 0.0)),
            duration_seconds=float(summary.get("duration", 0.0)),
            geometry_coordinates=geometry_coords,
            bbox=feature.get("bbox") or payload.get("bbox"),
            steps=steps,
        )

    async def get_distance_matrix(self, query: MatrixQuery) -> DistanceMatrixResult:
        """Compute distance/duration matrix via POST /matrix/{profile}."""
        self._require_capability(RoutingCapability.DISTANCE_MATRIX)
        headers = self._build_headers()
        body: Dict[str, Any] = {
            "locations": [[loc.longitude, loc.latitude] for loc in query.locations],
            "metrics": query.metrics,
        }
        if query.sources is not None:
            body["sources"] = query.sources
        if query.destinations is not None:
            body["destinations"] = query.destinations

        resilience_cfg = getattr(self.provider, "resilience_config", None)
        routing_ttl = resilience_cfg.cache_routing_ttl_seconds if resilience_cfg else 1800.0
        payload, _, _ = await self._request_json(
            "POST",
            f"{self.base_url}/matrix/{query.profile.value}",
            headers=headers,
            json_body=body,
            cache_ttl_seconds=routing_ttl,
            cacheable=True,
        )

        if not isinstance(payload, dict):
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected matrix payload format.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        self.provider.record_verified_success()
        return DistanceMatrixResult(
            provider_id=self.provider.provider_id,
            profile=query.profile,
            durations_seconds=payload.get("durations") or [],
            distances_meters=payload.get("distances") or [],
        )

    async def geocode(self, query: GeocodeQuery) -> List[GeocodeResult]:
        """Forward geocode via OpenRouteService Pelias /geocode/search endpoint."""
        self._require_capability(RoutingCapability.GEOCODING)
        api_key = self._get_required_secret(self.api_key_env_var)
        resilience_cfg = getattr(self.provider, "resilience_config", None)
        geocode_ttl = resilience_cfg.cache_geocode_ttl_seconds if resilience_cfg else 3600.0
        payload, _, _ = await self._request_json(
            "GET",
            self.geocode_url,
            params={"api_key": api_key, "text": query.text, "size": query.limit},
            cache_ttl_seconds=geocode_ttl,
        )
        features = payload.get("features") if isinstance(payload, dict) else None
        if not isinstance(features, list):
            err = ProviderError(
                provider_id=self.provider.provider_id,
                message="Unexpected geocoding payload format.",
                category=ProviderErrorCategory.INVALID_RESPONSE,
            )
            self.provider.record_failure(err)
            raise err

        self.provider.record_verified_success()
        results: List[GeocodeResult] = []
        for feat in features:
            props = feat.get("properties") or {}
            coords = (feat.get("geometry") or {}).get("coordinates") or []
            if len(coords) < 2:
                continue
            results.append(
                GeocodeResult(
                    provider_id=self.provider.provider_id,
                    label=str(props.get("label") or props.get("name") or ""),
                    name=props.get("name"),
                    country=props.get("country"),
                    coordinates=GeoCoordinate(latitude=float(coords[1]), longitude=float(coords[0])),
                )
            )
        return results

