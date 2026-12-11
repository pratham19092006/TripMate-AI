import asyncio
from datetime import date, timedelta

import httpx

from app.agents import AgentStatus, DestinationActivitiesAgent, get_agent_registry
from app.agents.destination_activities import map_preferences_to_geoapify_categories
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
        env_override={"GEOAPIFY_API_KEY": "geo_dummy_dest_secret"}
    )


def _base_state(
    *,
    destination: str = "Goa (GOI)",
    prefs=None,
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
        travel_preferences=prefs
        or [TravelPreference.BEACHES, TravelPreference.HERITAGE, TravelPreference.LOCAL_FOOD],
        transport_preference=TransportPreference.ANY,
        include_hotel_recommendations=True,
    )
    state = run_initial_trip_graph(req)
    if with_coords:
        state["destination_lat"] = 15.4909
        state["destination_lon"] = 73.8278
    return state


def test_destination_agent_registered_as_operational_in_default_registry():
    agent = get_agent_registry().get("destination_activities_agent")
    assert isinstance(agent, DestinationActivitiesAgent)
    assert agent.implemented is True


def test_preference_to_category_mapping():
    cats = map_preferences_to_geoapify_categories(
        ["Beaches", "Heritage & Culture", "Shopping", "Nightlife"]
    )
    assert "beach" in cats
    assert "tourism.sights" in cats
    assert "entertainment.museum" in cats
    assert "commercial.shopping_mall" in cats
    assert "adult.nightclub" in cats

    # Unrecognized / empty preferences fall back to default sightseeing/park categories
    fallback = map_preferences_to_geoapify_categories([])
    assert "tourism.attraction" in fallback


def test_attraction_discovery_dedup_ranking_limits_and_snapshot_mocked():
    reg = _geoapify_registry()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["apiKey"] == "geo_dummy_dest_secret"
        if request.url.path == "/v2/places":
            cats = request.url.params["categories"]
            assert "beach" in cats
            assert "tourism.sights" in cats
            assert "catering.restaurant" in cats
            return httpx.Response(
                200,
                json={
                    "type": "FeatureCollection",
                    "features": [
                        # 1. Duplicate ID -> second copy should be removed
                        {
                            "type": "Feature",
                            "geometry": {"type": "Point", "coordinates": [73.773, 15.492]},
                            "properties": {
                                "place_id": "plc_fort",
                                "name": "Fort Aguada",
                                "categories": ["tourism.sights"],
                                "formatted": "Fort Aguada, Candolim, Goa",
                                "distance": 5200.0,
                                "datasource": {"attribution": "© OpenStreetMap contributors"},
                            },
                        },
                        {
                            "type": "Feature",
                            "geometry": {"type": "Point", "coordinates": [73.773, 15.492]},
                            "properties": {
                                "place_id": "plc_fort",
                                "name": "Fort Aguada",
                                "categories": ["tourism.sights"],
                                "distance": 5200.0,
                            },
                        },
                        # 2. Higher category overlap + closer -> should rank #1
                        {
                            "type": "Feature",
                            "geometry": {"type": "Point", "coordinates": [73.755, 15.555]},
                            "properties": {
                                "place_id": "plc_baga",
                                "name": "Baga Beach",
                                "categories": ["beach", "beach.beach_resort"],
                                "formatted": "Baga Beach, North Goa",
                                "distance": 2100.0,
                            },
                        },
                        # 3. Outside radius (10000m) -> should be filtered out
                        {
                            "type": "Feature",
                            "geometry": {"type": "Point", "coordinates": [73.99, 15.01]},
                            "properties": {
                                "place_id": "plc_far",
                                "name": "Distant Beach",
                                "categories": ["beach"],
                                "distance": 25000.0,
                            },
                        },
                    ],
                },
            )
        if request.url.path == "/v2/place-details":
            pid = request.url.params["id"]
            if pid == "plc_baga":
                return httpx.Response(
                    200,
                    json={
                        "type": "FeatureCollection",
                        "features": [
                            {
                                "type": "Feature",
                                "geometry": {"type": "Point", "coordinates": [73.755, 15.555]},
                                "properties": {
                                    "place_id": "plc_baga",
                                    "opening_hours": "Mo-Su 00:00-24:00",
                                },
                            }
                        ],
                    },
                )
            return httpx.Response(
                200,
                json={
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "geometry": {"type": "Point", "coordinates": [73.773, 15.492]},
                            "properties": {"place_id": pid},
                        }
                    ],
                },
            )
        return httpx.Response(404)

    agent = DestinationActivitiesAgent(provider_registry=reg, transport=httpx.MockTransport(handler))
    state = _base_state(with_coords=True)
    state["destination_results_limit"] = 2
    out = asyncio.run(agent.execute(state))

    assert out.status == AgentStatus.COMPLETED
    dr = out.state_updates["destination_research"]
    assert dr["search_status"] == "completed"
    assert dr["destination"] == "Goa"
    assert dr["primary_provider"] == "geoapify"
    assert dr["attribution"] == "© OpenStreetMap contributors"
    assert len(dr["attractions"]) == 2
    # Baga Beach matched two requested categories ("beach", "beach.beach_resort") and is closer
    assert dr["attractions"][0]["name"] == "Baga Beach"
    assert dr["attractions"][0]["opening_hours"] == "Mo-Su 00:00-24:00"
    assert dr["attractions"][0]["retrieved_at"] is not None
    # Fort Aguada missing contact/facilities stays None
    assert dr["attractions"][1]["name"] == "Fort Aguada"
    assert dr["attractions"][1]["contact"] is None

    snapshot = TripStateSnapshot.model_validate({**state, **out.state_updates})
    assert snapshot.destination_research is not None
    assert "geo_dummy_dest_secret" not in out.model_dump_json()


def test_destination_geocoding_and_reuse_from_hotel_research_state_mocked():
    reg = _geoapify_registry()
    called_paths = []

    def handler(request: httpx.Request) -> httpx.Response:
        called_paths.append(request.url.path)
        if request.url.path == "/v1/geocode/search":
            return httpx.Response(
                200,
                json={
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "geometry": {"type": "Point", "coordinates": [73.8278, 15.4909]},
                            "properties": {"place_id": "plc_goa", "formatted": "Goa, India"},
                        }
                    ],
                },
            )
        if request.url.path == "/v2/places":
            return httpx.Response(200, json={"type": "FeatureCollection", "features": []})
        return httpx.Response(404)

    agent = DestinationActivitiesAgent(provider_registry=reg, transport=httpx.MockTransport(handler))

    # Case A: No coordinates anywhere -> geocodes once cleanly, then places search (with category broaden if empty)
    out_geo = asyncio.run(agent.execute(_base_state(with_coords=False)))
    assert out_geo.status == AgentStatus.COMPLETED
    assert called_paths[0] == "/v1/geocode/search"
    assert called_paths.count("/v1/geocode/search") == 1
    assert len(called_paths) >= 2 and all(p == "/v2/places" for p in called_paths[1:])
    assert out_geo.state_updates["destination_research"]["search_status"] == "no_results"

    # Case B: hotel_research.search_location already in state -> skips redundant geocode
    called_paths.clear()
    agent_reuse = DestinationActivitiesAgent(
        provider_registry=_geoapify_registry(),
        transport=httpx.MockTransport(handler),
    )
    state_with_hotel = _base_state(with_coords=False)
    state_with_hotel["hotel_research"] = {
        "search_location": {"latitude": 15.4909, "longitude": 73.8278},
        "attribution": "© OpenStreetMap contributors",
    }
    out_reuse = asyncio.run(agent_reuse.execute(state_with_hotel))
    assert out_reuse.status == AgentStatus.COMPLETED
    assert "/v1/geocode/search" not in called_paths
    assert called_paths and all(p == "/v2/places" for p in called_paths)


def test_destination_agent_skip_missing_credentials_and_errors():
    agent = DestinationActivitiesAgent(provider_registry=_geoapify_registry())

    skip_state = _base_state()
    skip_state["include_destination_activities"] = False
    skip_out = asyncio.run(agent.execute(skip_state))
    assert skip_out.status == AgentStatus.SKIPPED
    assert skip_out.state_updates == {}

    empty_agent = DestinationActivitiesAgent(provider_registry=create_default_registry(env_override={}))
    no_creds_out = asyncio.run(empty_agent.execute(_base_state()))
    assert no_creds_out.status == AgentStatus.FAILED
    assert no_creds_out.state_updates["destination_research"]["search_status"] == "failed"

    def rate_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"retry-after": "5"})

    rl_agent = DestinationActivitiesAgent(
        provider_registry=_geoapify_registry(),
        transport=httpx.MockTransport(rate_handler),
    )
    rl_out = asyncio.run(rl_agent.execute(_base_state()))
    assert rl_out.status == AgentStatus.FAILED
    assert rl_out.state_updates["destination_research"]["provider_errors"][0]["category"] == "rate_limit"
    assert "geo_dummy_dest_secret" not in rl_out.model_dump_json()


def test_destination_fallback_categories_and_safe_media_extraction():
    called_categories = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v2/places":
            cats = request.url.params.get("categories", "")
            called_categories.append(cats)
            if "adult.nightclub" in cats:
                return httpx.Response(200, json={"type": "FeatureCollection", "features": []})
            return httpx.Response(
                200,
                json={
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "geometry": {"type": "Point", "coordinates": [73.76, 15.55]},
                            "properties": {
                                "place_id": "plc_museum_1",
                                "name": "City Heritage Museum",
                                "categories": ["entertainment.museum"],
                                "wiki_and_media": {"image": "https://commons.example.org/museum.jpg"},
                                "accommodation": {"stars": 4},
                            },
                        }
                    ],
                },
            )
        return httpx.Response(404)

    agent = DestinationActivitiesAgent(
        provider_registry=_geoapify_registry(),
        transport=httpx.MockTransport(handler),
        max_details_to_enrich=0,
    )
    state = _base_state(with_coords=True)
    state["travel_preferences"] = ["Nightlife"]
    out = asyncio.run(agent.execute(state))

    assert out.status == AgentStatus.COMPLETED
    dr = out.state_updates["destination_research"]
    assert len(called_categories) == 2
    assert dr["attractions"][0]["name"] == "City Heritage Museum"
    assert dr["attractions"][0]["image_url"] == "https://commons.example.org/museum.jpg"
    assert any("Broadened attraction categories" in w for w in dr["warnings"])


def test_geoapify_numeric_phone_and_malformed_feature_do_not_crash_activities_agent() -> None:
    """Numeric Geoapify phone values are coerced to strings and malformed features do not crash the agent."""
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v2/places":
            return httpx.Response(
                200,
                json={
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "properties": {
                                "place_id": "geo_1",
                                "name": "Gateway Monument",
                                "categories": ["tourism.sights"],
                                "lat": 18.922,
                                "lon": 72.834,
                                "contact": {"phone": 1800229930},
                                "opening_hours": 24,
                            }
                        },
                        {
                            "properties": {
                                "place_id": "geo_bad",
                                "name": "Corrupt Coords Place",
                                "categories": ["tourism.sights"],
                                "lat": "not-a-float",
                                "lon": 72.8,
                            }
                        },
                    ],
                },
            )
        return httpx.Response(404)

    agent = DestinationActivitiesAgent(
        provider_registry=_geoapify_registry(),
        transport=httpx.MockTransport(handler),
        max_details_to_enrich=0,
    )
    out = asyncio.run(agent.execute(_base_state(with_coords=True)))
    assert out.status == AgentStatus.COMPLETED
    dr = out.state_updates["destination_research"]
    assert len(dr["attractions"]) >= 1
    assert dr["attractions"][0]["name"] == "Gateway Monument"
    assert dr["attractions"][0]["contact"]["phone"] == "1800229930"
    assert dr["attractions"][0]["opening_hours"] == "24"


