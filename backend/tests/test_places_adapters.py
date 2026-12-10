import asyncio

import httpx
import pytest
from pydantic import ValidationError

from app.services.places import (
    AccommodationSearchQuery,
    AttractionSearchQuery,
    PlaceDetailsQuery,
    PlaceSearchQuery,
    PlacesCapability,
    get_places_adapter,
)
from app.services.providers import (
    ProviderAuthenticationError,
    ProviderError,
    ProviderErrorCategory,
    ProviderRateLimitError,
    ProviderStatus,
    ProviderTimeoutError,
    create_default_registry,
)


def _registry_with_geoapify_secret():
    return create_default_registry(
        env_override={"GEOAPIFY_API_KEY": "geo_dummy_secret_key"}
    )


def test_geoapify_connectivity_accommodations_attractions_and_details_mocked():
    reg = _registry_with_geoapify_secret()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["apiKey"] == "geo_dummy_secret_key"
        path = request.url.path

        if path == "/v2/places":
            cats = request.url.params["categories"]
            if request.url.params.get("limit") == "1" and cats == "tourism.sights":
                return httpx.Response(200, json={"type": "FeatureCollection", "features": []})

            if "accommodation.hotel" in cats:
                # Geoapify uses lon,lat order for circle filter & proximity bias
                assert request.url.params["filter"] == "circle:73.755,15.555,5000"
                assert request.url.params["bias"] == "proximity:73.755,15.555"
                assert request.url.params["offset"] == "10"
                return httpx.Response(
                    200,
                    json={
                        "type": "FeatureCollection",
                        "features": [
                            {
                                "type": "Feature",
                                "geometry": {"type": "Point", "coordinates": [73.756, 15.556]},
                                "properties": {
                                    "place_id": "plc_hotel_1",
                                    "name": "Coastal Retreat Hotel",
                                    "categories": ["accommodation", "accommodation.hotel"],
                                    "city": "Calangute",
                                    "state": "Goa",
                                    "country": "India",
                                    "country_code": "in",
                                    "formatted": "Coastal Retreat Hotel, Calangute, Goa, India",
                                    "lon": 73.756,
                                    "lat": 15.556,
                                    "distance": 120.5,
                                    "datasource": {
                                        "sourcename": "openstreetmap",
                                        "attribution": "© OpenStreetMap contributors",
                                    },
                                },
                            }
                        ],
                    },
                )

            if "tourism.attraction" in cats:
                assert request.url.params["name"] == "Fort"
                assert request.url.params["conditions"] == "wheelchair.yes"
                return httpx.Response(
                    200,
                    json={
                        "type": "FeatureCollection",
                        "features": [
                            {
                                "type": "Feature",
                                "geometry": {"type": "Point", "coordinates": [73.773, 15.492]},
                                "properties": {
                                    "place_id": "plc_attr_1",
                                    "name": "Fort Aguada",
                                    "categories": ["tourism", "tourism.attraction", "tourism.sights"],
                                    "city": "Candolim",
                                    "country": "India",
                                },
                            }
                        ],
                    },
                )

        if path == "/v2/place-details":
            assert request.url.params["id"] == "plc_hotel_1"
            assert request.url.params["features"] == "details"
            return httpx.Response(
                200,
                json={
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "geometry": {"type": "Point", "coordinates": [73.756, 15.556]},
                            "properties": {
                                "place_id": "plc_hotel_1",
                                "name": "Coastal Retreat Hotel",
                                "website": "https://coastalretreat.example",
                                "opening_hours": "24/7",
                                "contact": {"phone": "+91-832-0000000"},
                                "facilities": {"internet_access": True, "wheelchair": True},
                            },
                        }
                    ],
                },
            )
        return httpx.Response(404)

    adapter = get_places_adapter("geoapify", registry=reg, transport=httpx.MockTransport(handler))
    assert adapter.provider.get_health().status == ProviderStatus.CONFIGURED_UNVERIFIED

    conn = asyncio.run(adapter.verify_connectivity())
    assert conn.verified_live is True
    assert conn.status == ProviderStatus.HEALTHY
    assert "geo_dummy_secret_key" not in conn.model_dump_json()

    hotels = asyncio.run(
        adapter.search_accommodations(
            AccommodationSearchQuery(
                latitude=15.555,
                longitude=73.755,
                radius_meters=5000,
                limit=10,
                offset=10,
            )
        )
    )
    assert len(hotels) == 1
    assert hotels[0].place_id == "plc_hotel_1"
    assert hotels[0].supports_live_pricing is False
    assert hotels[0].supports_live_availability is False
    # Absent fields are preserved as None (never fabricated)
    assert hotels[0].contact is None
    assert hotels[0].opening_hours is None

    attractions = asyncio.run(
        adapter.search_attractions(
            AttractionSearchQuery(
                latitude=15.492,
                longitude=73.773,
                name_filter="Fort",
                conditions=["wheelchair.yes"],
            )
        )
    )
    assert len(attractions) == 1
    assert attractions[0].name == "Fort Aguada"
    assert attractions[0].coordinates is not None
    assert attractions[0].coordinates.latitude == 15.492

    details = asyncio.run(adapter.get_place_details(PlaceDetailsQuery(place_id="plc_hotel_1")))
    assert details is not None
    assert details.contact is not None
    assert details.contact.website == "https://coastalretreat.example"
    assert details.facilities is not None
    assert details.facilities.internet_access is True


def test_geoapify_does_not_claim_live_hotel_rates_or_availability():
    reg = _registry_with_geoapify_secret()
    adapter = get_places_adapter("geoapify", registry=reg)

    assert adapter.supports(PlacesCapability.ACCOMMODATION_DISCOVERY) is True
    assert adapter.supports(PlacesCapability.LIVE_ROOM_AVAILABILITY) is False
    assert adapter.supports(PlacesCapability.LIVE_HOTEL_PRICING) is False

    with pytest.raises(ProviderError) as avail_exc:
        asyncio.run(adapter.check_live_room_availability("plc_hotel_1"))
    assert avail_exc.value.category == ProviderErrorCategory.NOT_IMPLEMENTED

    with pytest.raises(ProviderError) as rate_exc:
        asyncio.run(adapter.get_live_hotel_rates("plc_hotel_1"))
    assert rate_exc.value.category == ProviderErrorCategory.NOT_IMPLEMENTED


def test_places_query_validation_and_http_error_mapping():
    with pytest.raises(ValidationError):
        PlaceSearchQuery(categories=["tourism.sights"], latitude=15.5)

    with pytest.raises(ValidationError):
        PlaceSearchQuery(categories=["tourism.sights"])

    reg = _registry_with_geoapify_secret()

    def auth_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(401)

    unauth = get_places_adapter("geoapify", registry=reg, transport=httpx.MockTransport(auth_handler))
    with pytest.raises(ProviderAuthenticationError):
        asyncio.run(unauth.verify_connectivity())
    assert unauth.provider.get_health().verified_live is False

    def rate_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"retry-after": "2"})

    rl = get_places_adapter(
        "geoapify",
        registry=_registry_with_geoapify_secret(),
        transport=httpx.MockTransport(rate_handler),
    )
    with pytest.raises(ProviderRateLimitError) as rl_exc:
        asyncio.run(rl.verify_connectivity())
    assert rl_exc.value.metadata["retry_after_seconds"] == 2.0

    def timeout_handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    to = get_places_adapter(
        "geoapify",
        registry=_registry_with_geoapify_secret(),
        transport=httpx.MockTransport(timeout_handler),
    )
    with pytest.raises(ProviderTimeoutError):
        asyncio.run(to.verify_connectivity())
    assert to.provider.get_health().verified_live is False


def test_serpapi_hotels_sqlite_cache_and_geoapify_unnamed_filter(tmp_path):
    from app.services.places.adapters.serpapi_hotels import SerpApiHotelsAdapter
    from app.services.places.models import AccommodationSearchQuery

    reg = create_default_registry(
        env_override={"SERPAPI_API_KEY": "serp_cache_secret", "GEOAPIFY_API_KEY": "geo_filter_secret"}
    )
    calls = 0

    def serp_handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={
                "properties": [
                    {"name": "", "rate_per_night": {"extracted_lowest": 1000}},
                    {
                        "name": "Cached Palace Hotel",
                        "gps_coordinates": {"latitude": 28.61, "longitude": 77.21},
                        "rate_per_night": {"extracted_lowest": 4200},
                        "total_rate": {"extracted_lowest": 8400},
                    },
                ]
            },
        )

    db_file = str(tmp_path / "hotel_cache.db")
    adapter = SerpApiHotelsAdapter(
        provider=reg.get("serpapi"),
        transport=httpx.MockTransport(serp_handler),
        cache_db_path=db_file,
    )
    q = AccommodationSearchQuery(
        city="Delhi",
        check_in_date="2026-12-20",
        check_out_date="2026-12-22",
        adults=2,
        currency="INR",
    )
    res1 = asyncio.run(adapter.search_accommodations(q))
    res2 = asyncio.run(adapter.search_accommodations(q))
    assert calls == 1  # Second identical query served from 6-hour SQLite cache
    assert len(res1) == 1
    assert res1[0].name == "Cached Palace Hotel"
    assert res2[0].price_per_night == 4200.0

    # Geoapify drops unnamed features, strips "natural"/"building", and sends conditions=named + lon,lat order
    def geo_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params.get("conditions") == "named"
        assert request.url.params.get("filter") == "circle:77.209,28.6139,8000"
        return httpx.Response(
            200,
            json={
                "type": "FeatureCollection",
                "features": [
                    {"properties": {"place_id": "510a3a3630c9595340598c06", "categories": ["natural"], "lat": 28.6, "lon": 77.2}},
                    {"properties": {"place_id": "p2", "name": "Lodhi Gardens", "categories": ["leisure.park", "natural"], "lat": 28.59, "lon": 77.22}},
                ],
            },
        )

    geo = get_places_adapter("geoapify", registry=reg, transport=httpx.MockTransport(geo_handler))
    places = asyncio.run(
        geo.search_places(
            PlaceSearchQuery(
                categories=["leisure.park"],
                latitude=28.6139,
                longitude=77.209,
                radius_meters=8000,
                conditions=["named"],
            )
        )
    )
    assert len(places) == 1
    assert places[0].name == "Lodhi Gardens"
    assert places[0].categories == ["leisure.park"]

