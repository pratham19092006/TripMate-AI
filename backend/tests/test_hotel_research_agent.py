import asyncio
from datetime import date, timedelta

import httpx

from app.agents import AgentStatus, HotelResearchAgent, get_agent_registry
from app.graph.state import TripStateSnapshot
from app.graph.workflow import run_initial_trip_graph
from app.schemas.trip import (
    CurrencyCode,
    TransportPreference,
    TravelPlanRequest,
    TravelPreference,
)
from app.services.providers import create_default_registry


def _geoapify_registry():
    return create_default_registry(
        env_override={"GEOAPIFY_API_KEY": "geo_dummy_hotel_secret"}
    )


def _base_state(
    *,
    destination: str = "Goa (GOI)",
    include_hotels: bool = True,
    with_coords: bool = True,
):
    dep = date.today() + timedelta(days=10)
    ret = dep + timedelta(days=4)
    req = TravelPlanRequest(
        source="Delhi (DEL)",
        destination=destination,
        departure_date=dep,
        return_date=ret,
        travelers=2,
        total_budget=50000,
        currency=CurrencyCode.INR,
        travel_preferences=[TravelPreference.BEACHES],
        transport_preference=TransportPreference.ANY,
        include_hotel_recommendations=include_hotels,
    )
    state = run_initial_trip_graph(req)
    if with_coords:
        state["destination_lat"] = 15.555
        state["destination_lon"] = 73.755
    return state


def test_hotel_agent_registered_as_operational_in_default_registry():
    agent = get_agent_registry().get("hotel_research_agent")
    assert isinstance(agent, HotelResearchAgent)
    assert agent.implemented is True


def test_hotel_discovery_with_details_missing_optional_fields_and_snapshot_mocked():
    reg = _geoapify_registry()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["apiKey"] == "geo_dummy_hotel_secret"
        if request.url.path == "/v2/places":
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
                                "name": "Palm Grove Resort",
                                "categories": ["accommodation", "accommodation.hotel"],
                                "city": "Calangute",
                                "state": "Goa",
                                "country": "India",
                                "formatted": "Palm Grove Resort, Calangute, Goa, India",
                                "lon": 73.756,
                                "lat": 15.556,
                                "distance": 140.0,
                                "datasource": {
                                    "sourcename": "openstreetmap",
                                    "attribution": "© OpenStreetMap contributors",
                                },
                            },
                        },
                        {
                            "type": "Feature",
                            "geometry": {"type": "Point", "coordinates": [73.760, 15.560]},
                            "properties": {
                                "place_id": "plc_hotel_2",
                                "name": "Minimal Guest House",
                                "categories": ["accommodation", "accommodation.guest_house"],
                            },
                        },
                    ],
                },
            )
        if request.url.path == "/v2/place-details":
            pid = request.url.params["id"]
            if pid == "plc_hotel_1":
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
                                    "website": "https://palmgrove.example",
                                    "opening_hours": "24/7",
                                    "contact": {"phone": "+91-832-1111111"},
                                    "facilities": {"internet_access": True, "wheelchair": True},
                                },
                            }
                        ],
                    },
                )
            # Second property has no contact/hours/facilities -> must stay None
            return httpx.Response(
                200,
                json={
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "geometry": {"type": "Point", "coordinates": [73.760, 15.560]},
                            "properties": {"place_id": "plc_hotel_2"},
                        }
                    ],
                },
            )
        return httpx.Response(404)

    agent = HotelResearchAgent(provider_registry=reg, transport=httpx.MockTransport(handler))
    state = _base_state(with_coords=True)
    out = asyncio.run(agent.execute(state))

    assert out.status == AgentStatus.COMPLETED
    hr = out.state_updates["hotel_research"]
    assert hr["search_status"] == "completed"
    assert hr["destination"] == "Goa"
    assert hr["primary_provider"] == "geoapify"
    assert hr["attribution"] == "© OpenStreetMap contributors"
    assert hr["supports_live_pricing"] is False
    assert hr["supports_live_availability"] is False
    assert len(hr["accommodations"]) == 2

    first = hr["accommodations"][0]
    assert first["name"] == "Palm Grove Resort"
    assert first["contact"]["website"] == "https://palmgrove.example"
    assert first["facilities"]["internet_access"] is True
    assert first["supports_live_pricing"] is False
    assert first["supports_live_availability"] is False
    assert first["is_bookable"] is False
    assert first["retrieved_at"] is not None

    # Optional fields remain None when not returned by Geoapify
    second = hr["accommodations"][1]
    assert second["contact"] is None
    assert second["opening_hours"] is None
    assert second["facilities"] is None

    snapshot = TripStateSnapshot.model_validate({**state, **out.state_updates})
    assert snapshot.hotel_research is not None

    assert "geo_dummy_hotel_secret" not in out.model_dump_json()


def test_location_based_search_geocodes_destination_when_coords_absent_mocked():
    reg = _geoapify_registry()
    called_paths = []

    def handler(request: httpx.Request) -> httpx.Response:
        called_paths.append(request.url.path)
        if request.url.path == "/v1/geocode/search":
            assert request.url.params["text"] == "Goa"
            return httpx.Response(
                200,
                json={
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "geometry": {"type": "Point", "coordinates": [73.8278, 15.4909]},
                            "properties": {
                                "place_id": "plc_goa",
                                "formatted": "Goa, India",
                                "datasource": {"attribution": "© OpenStreetMap contributors"},
                            },
                        }
                    ],
                },
            )
        if request.url.path == "/v2/places":
            assert "circle:73.8278,15.4909," in request.url.params["filter"]
            return httpx.Response(200, json={"type": "FeatureCollection", "features": []})
        return httpx.Response(404)

    agent = HotelResearchAgent(provider_registry=reg, transport=httpx.MockTransport(handler))
    out = asyncio.run(agent.execute(_base_state(with_coords=False)))

    assert out.status == AgentStatus.COMPLETED
    assert called_paths[0] == "/v1/geocode/search"
    assert called_paths.count("/v1/geocode/search") == 1
    assert all(p == "/v2/places" for p in called_paths[1:])
    hr = out.state_updates["hotel_research"]
    assert hr["search_status"] == "no_results"
    assert hr["search_location"]["latitude"] == 15.4909
    assert hr["accommodations"] == []


def test_hotel_agent_skip_missing_credentials_and_provider_errors():
    agent = HotelResearchAgent(provider_registry=_geoapify_registry())

    # 1. Skip when include_hotel_recommendations is false
    skip_out = asyncio.run(agent.execute(_base_state(include_hotels=False)))
    assert skip_out.status == AgentStatus.SKIPPED
    assert skip_out.state_updates == {}

    # 2. Missing Geoapify credentials -> FAILED
    empty_agent = HotelResearchAgent(provider_registry=create_default_registry(env_override={}))
    no_creds_out = asyncio.run(empty_agent.execute(_base_state()))
    assert no_creds_out.status == AgentStatus.FAILED
    assert no_creds_out.state_updates["hotel_research"]["search_status"] == "failed"

    # 3. Rate limit error -> FAILED with redacted provider_errors
    def rate_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"retry-after": "10"})

    rl_agent = HotelResearchAgent(
        provider_registry=_geoapify_registry(),
        transport=httpx.MockTransport(rate_handler),
    )
    rl_out = asyncio.run(rl_agent.execute(_base_state()))
    assert rl_out.status == AgentStatus.FAILED
    hr = rl_out.state_updates["hotel_research"]
    assert hr["search_status"] == "failed"
    assert hr["provider_errors"][0]["category"] == "rate_limit"
    assert "geo_dummy_hotel_secret" not in rl_out.model_dump_json()

    # 4. Timeout error -> FAILED
    def timeout_handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout")

    to_agent = HotelResearchAgent(
        provider_registry=_geoapify_registry(),
        transport=httpx.MockTransport(timeout_handler),
    )
    to_out = asyncio.run(to_agent.execute(_base_state()))
    assert to_out.status == AgentStatus.FAILED
    assert to_out.state_updates["hotel_research"]["provider_errors"][0]["category"] == "timeout"


def test_hotel_agent_serpapi_primary_pricing_and_fallback_to_geoapify():
    reg = create_default_registry(
        env_override={
            "SERPAPI_API_KEY": "serp_hotel_secret",
            "APIFY_API_TOKEN": "apify_hotel_secret",
            "GEOAPIFY_API_KEY": "geo_hotel_secret",
        }
    )

    # 1. SerpApi primary succeeds with live pricing, rating, amenities, images, and link
    def serpapi_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "serpapi.com":
            assert request.url.params["engine"] == "google_hotels"
            assert request.url.params["currency"] == "INR"
            assert request.url.params["gl"] == "in"
            assert request.url.params["hl"] == "en"
            return httpx.Response(
                200,
                json={
                    "properties": [
                        {
                            "name": "Taj Resort Goa",
                            "type": "hotel",
                            "property_token": "tok_taj",
                            "gps_coordinates": {"latitude": 15.4909, "longitude": 73.8278},
                            "rate_per_night": {"extracted_lowest": 8500},
                            "total_rate": {"extracted_lowest": 34000},
                            "overall_rating": 4.7,
                            "reviews": 1240,
                            "extracted_hotel_class": 5,
                            "amenities": ["Free Wi-Fi", "Pool", "Breakfast"],
                            "images": [{"thumbnail": "https://img.example.com/taj.jpg"}],
                            "link": "https://hotels.example.com/taj-goa",
                        }
                    ]
                },
            )
        return httpx.Response(404)

    agent = HotelResearchAgent(provider_registry=reg, transport=httpx.MockTransport(serpapi_handler))
    out = asyncio.run(agent.execute(_base_state()))
    assert out.status == AgentStatus.COMPLETED
    hr = out.state_updates["hotel_research"]
    assert hr["primary_provider"] == "serpapi"
    assert hr["supports_live_pricing"] is True
    assert hr["accommodations"][0]["name"] == "Taj Resort Goa"
    assert hr["accommodations"][0]["price_per_night"] == 8500.0
    assert hr["accommodations"][0]["total_price"] == 34000.0
    assert hr["accommodations"][0]["rating"] == 4.7
    assert hr["accommodations"][0]["reviews"] == 1240

    # 2. SerpApi fails (429) -> Apify skipped (no APIFY_HOTEL_ACTOR_ID) -> Geoapify discovery fallback
    def fallback_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "serpapi.com":
            return httpx.Response(429, headers={"retry-after": "5"})
        if request.url.host == "api.geoapify.com" and request.url.path == "/v2/places":
            assert "named" in request.url.params.get("conditions", "")
            return httpx.Response(
                200,
                json={
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "properties": {
                                "place_id": "510a3a3630c9595340598c0658ada7ac3c40f001",
                                "categories": ["accommodation.hotel", "building"],
                                "lat": 15.5,
                                "lon": 73.8,
                            }
                        },
                        {
                            "properties": {
                                "place_id": "geo_h2",
                                "name": "Sea Breeze Inn",
                                "categories": ["accommodation.guest_house", "building"],
                                "lat": 15.51,
                                "lon": 73.81,
                            }
                        },
                    ],
                },
            )
        return httpx.Response(404)

    fb_agent = HotelResearchAgent(provider_registry=reg, transport=httpx.MockTransport(fallback_handler))
    fb_out = asyncio.run(fb_agent.execute(_base_state()))
    assert fb_out.status == AgentStatus.COMPLETED
    fb_hr = fb_out.state_updates["hotel_research"]
    assert fb_hr["primary_provider"] == "geoapify"
    assert fb_hr["supports_live_pricing"] is False
    # Unnamed Geoapify feature was dropped; only named hotel remains without "building" tag
    assert len(fb_hr["accommodations"]) == 1
    assert fb_hr["accommodations"][0]["name"] == "Sea Breeze Inn"
    assert fb_hr["accommodations"][0]["categories"] == ["accommodation.guest_house"]
    assert fb_hr["accommodations"][0]["price_per_night"] is None

    # 3. SerpApi hotel missing address reverse-geocodes via Geoapify & sorts lowest price first (unpriced last)
    def reverse_geo_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "serpapi.com":
            return httpx.Response(
                200,
                json={
                    "properties": [
                        {"name": "Unpriced Inn", "gps_coordinates": {"latitude": 15.50, "longitude": 73.83}},
                        {"name": "Budget Stay", "rate_per_night": {"extracted_lowest": 2500}, "gps_coordinates": {"latitude": 15.51, "longitude": 73.84}},
                    ]
                },
            )
        if request.url.host == "api.geoapify.com" and request.url.path == "/v1/geocode/reverse":
            return httpx.Response(
                200,
                json={
                    "type": "FeatureCollection",
                    "features": [
                        {"properties": {"place_id": "rev1", "formatted": "Calangute, Goa", "lat": 15.51, "lon": 73.84}}
                    ],
                },
            )
        return httpx.Response(404)

    reg_rev = create_default_registry(
        env_override={
            "SERPAPI_API_KEY": "serp_hotel_secret",
            "GEOAPIFY_API_KEY": "geo_hotel_secret",
        }
    )
    rev_agent = HotelResearchAgent(provider_registry=reg_rev, transport=httpx.MockTransport(reverse_geo_handler))
    rev_out = asyncio.run(rev_agent.execute(_base_state()))
    assert rev_out.status == AgentStatus.COMPLETED
    rev_accoms = rev_out.state_updates["hotel_research"]["accommodations"]
    assert [a["name"] for a in rev_accoms] == ["Budget Stay", "Unpriced Inn"]
    assert rev_accoms[0]["address"]["formatted"] == "Calangute, Goa"
    assert rev_accoms[0]["distance_meters"] is not None

