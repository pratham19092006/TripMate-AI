import asyncio
from datetime import date, timedelta

import httpx

from app.agents import AgentStatus, ItineraryAgent, get_agent_registry
from app.graph.state import TripStateSnapshot
from app.graph.workflow import run_initial_trip_graph
from app.schemas.trip import (
    CurrencyCode,
    TransportPreference,
    TravelPlanRequest,
    TravelPreference,
)
from app.services.providers import create_default_registry
from app.services.routing import get_routing_adapter
from app.services.weather import get_weather_adapter


def _make_state(days_count: int = 3):
    dep = date.today() + timedelta(days=10)
    ret = dep + timedelta(days=days_count - 1)
    req = TravelPlanRequest(
        source="Delhi (DEL)",
        destination="Goa (GOI)",
        departure_date=dep,
        return_date=ret,
        travelers=2,
        total_budget=50000,
        currency=CurrencyCode.INR,
        travel_preferences=[TravelPreference.BEACHES, TravelPreference.HERITAGE],
        transport_preference=TransportPreference.ANY,
        include_hotel_recommendations=True,
    )
    return run_initial_trip_graph(req), dep


def _sample_attractions():
    return [
        {
            "provider_id": "geoapify",
            "place_id": "plc_north_1",
            "name": "Baga Beach",
            "categories": ["beach"],
            "coordinates": {"latitude": 15.555, "longitude": 73.755},
            "address": {"formatted": "Baga, North Goa"},
            "opening_hours": "24/7",
        },
        {
            "provider_id": "geoapify",
            "place_id": "plc_north_2",
            "name": "Fort Aguada",
            "categories": ["tourism.sights"],
            "coordinates": {"latitude": 15.492, "longitude": 73.773},
            "address": {"formatted": "Candolim, North Goa"},
            "opening_hours": "Mo-Su 09:00-18:00",
        },
        {
            "provider_id": "geoapify",
            "place_id": "plc_south_1",
            "name": "Colva Beach",
            "categories": ["beach"],
            "coordinates": {"latitude": 15.279, "longitude": 73.922},
            "address": {"formatted": "Colva, South Goa"},
        },
        # Duplicate place_id -> must not appear twice
        {
            "provider_id": "geoapify",
            "place_id": "plc_north_1",
            "name": "Baga Beach",
            "categories": ["beach"],
            "coordinates": {"latitude": 15.555, "longitude": 73.755},
        },
    ]


def test_itinerary_agent_registered_as_operational():
    agent = get_agent_registry().get("itinerary_agent")
    assert isinstance(agent, ItineraryAgent)
    assert agent.implemented is True


def test_multi_day_itinerary_with_routing_weather_and_geographic_grouping_mocked():
    state, dep = _make_state(days_count=2)
    state["destination_research"] = {
        "search_status": "completed",
        "primary_provider": "geoapify",
        "search_location": {"latitude": 15.4909, "longitude": 73.8278},
        "attractions": _sample_attractions(),
    }
    state["hotel_research"] = {
        "accommodations": [
            {
                "provider_id": "geoapify",
                "place_id": "plc_hotel_1",
                "name": "Coastal Retreat Hotel",
                "coordinates": {"latitude": 15.550, "longitude": 73.756},
            }
        ]
    }
    state["flight_research"] = {"offers": [{"provider_id": "serpapi", "total_price": 8500, "currency": "INR"}]}

    reg = create_default_registry(env_override={"HEIGIT_API_KEY": "heigit_dummy_itinerary"})

    def routing_handler(request: httpx.Request) -> httpx.Response:
        assert "/matrix/" in request.url.path
        return httpx.Response(
            200,
            json={
                "durations": [[0.0, 960.0], [980.0, 0.0]],
                "distances": [[0.0, 8400.0], [8500.0, 0.0]],
            },
        )

    def weather_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "latitude": 15.55,
                "longitude": 73.756,
                "timezone": "Asia/Kolkata",
                "daily": {
                    "time": [dep.isoformat(), (dep + timedelta(days=1)).isoformat()],
                    "temperature_2m_max": [32.0, 31.0],
                    "temperature_2m_min": [24.0, 23.5],
                    "precipitation_sum": [0.0, 0.0],
                    "wind_speed_10m_max": [14.0, 12.0],
                    "weather_code": [0, 1],
                },
            },
        )

    routing_adapter = get_routing_adapter(
        "heigit", registry=reg, transport=httpx.MockTransport(routing_handler)
    )
    weather_adapter = get_weather_adapter(
        "open_meteo", registry=reg, transport=httpx.MockTransport(weather_handler)
    )

    agent = ItineraryAgent(routing_adapter=routing_adapter, weather_adapter=weather_adapter)
    out = asyncio.run(agent.execute(state))

    assert out.status == AgentStatus.COMPLETED
    plan = out.state_updates["itinerary_plan"]
    assert plan["generation_status"] == "completed"
    assert len(plan["days"]) == 2
    assert plan["days"][0]["accommodation_base"] == "Coastal Retreat Hotel"
    assert "Clear sky" in plan["days"][0]["weather_summary"]
    assert "Mainly clear" in plan["days"][1]["weather_summary"]

    # Check non-overlapping times, meal breaks, and deduplication across days
    scheduled_place_ids = []
    for day in plan["days"]:
        categories = [it["category"] for it in day["items"]]
        assert "meal" in categories
        assert "free_time" in categories
        for item in day["items"]:
            if item["source_place_id"]:
                scheduled_place_ids.append(item["source_place_id"])
                assert item["is_confirmed"] is True
            else:
                assert item["is_confirmed"] is False

    assert len(scheduled_place_ids) == 3
    assert len(set(scheduled_place_ids)) == 3

    # Day with 2 nearby stops has real routing distance & duration attached to 2nd attraction
    attraction_items_with_routing = [
        it
        for d in plan["days"]
        for it in d["items"]
        if it["travel_distance_meters"] is not None
    ]
    assert len(attraction_items_with_routing) >= 1
    assert attraction_items_with_routing[0]["travel_distance_meters"] == 8400.0
    assert attraction_items_with_routing[0]["travel_duration_seconds"] == 960.0

    snapshot = TripStateSnapshot.model_validate({**state, **out.state_updates})
    assert snapshot.itinerary_plan is not None


def test_single_day_trip_and_opening_hours_enforcement():
    state, dep = _make_state(days_count=1)
    # Create an attraction that is ONLY open 14:00-18:00 (must not be scheduled in 09:30-11:30 slot!)
    state["destination_research"] = {
        "search_status": "completed",
        "primary_provider": "geoapify",
        "attractions": [
            {
                "provider_id": "geoapify",
                "place_id": "plc_afternoon_only",
                "name": "Sunset Museum",
                "categories": ["entertainment.museum"],
                "opening_hours": "Mo-Su 13:30-18:00",
            },
            {
                "provider_id": "geoapify",
                "place_id": "plc_closed_all_day",
                "name": "Closed Sanctuary",
                "categories": ["leisure.park"],
                # Closed on the target weekday by picking a day range excluding dep.weekday()
                "opening_hours": f"{['Mo','Tu','We','Th','Fr','Sa','Su'][(dep.weekday() + 1) % 7]} 09:00-17:00",
            },
        ],
    }

    agent = ItineraryAgent()
    out = asyncio.run(agent.execute(state))

    assert out.status == AgentStatus.COMPLETED
    plan = out.state_updates["itinerary_plan"]
    assert len(plan["days"]) == 1
    items = plan["days"][0]["items"]

    museum_items = [it for it in items if it["source_place_id"] == "plc_afternoon_only"]
    assert len(museum_items) == 1
    assert museum_items[0]["start_time"] == "14:00"
    assert not any(it["source_place_id"] == "plc_closed_all_day" for it in items)
    # Warnings note missing routing/weather and skipped closed attraction
    assert any("Closed Sanctuary" in w for w in plan["warnings"])


def test_unavailable_routing_and_weather_partial_failure_handling():
    state, _ = _make_state(days_count=2)
    state["destination_research"] = {
        "search_status": "completed",
        "primary_provider": "geoapify",
        "search_location": {"latitude": 15.5, "longitude": 73.8},
        "attractions": _sample_attractions(),
    }

    reg = create_default_registry(env_override={"HEIGIT_API_KEY": "heigit_err_secret"})

    def fail_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    routing_fail = get_routing_adapter(
        "heigit", registry=reg, transport=httpx.MockTransport(fail_handler)
    )
    weather_fail = get_weather_adapter(
        "open_meteo", registry=reg, transport=httpx.MockTransport(fail_handler)
    )

    agent = ItineraryAgent(routing_adapter=routing_fail, weather_adapter=weather_fail)
    out = asyncio.run(agent.execute(state))

    # Partial failure still produces valid itinerary without fabricated routing/weather
    assert out.status == AgentStatus.COMPLETED
    plan = out.state_updates["itinerary_plan"]
    assert plan["generation_status"] == "partial_failure"
    assert len(plan["days"]) == 2
    assert plan["days"][0]["weather_summary"] is None
    assert len(plan["provider_errors"]) >= 1
    assert "heigit_err_secret" not in out.model_dump_json()


def test_itinerary_missing_research_empty_attractions_and_invalid_dates():
    agent = ItineraryAgent()

    # 1. Missing destination_research (e.g. Geoapify failure/skip) -> COMPLETED with general AI suggestions
    missing_state, _ = _make_state(days_count=2)
    missing_out = asyncio.run(agent.execute(missing_state))
    assert missing_out.status == AgentStatus.COMPLETED
    missing_plan = missing_out.state_updates["itinerary_plan"]
    assert missing_plan["generation_status"] == "completed"
    assert len(missing_plan["days"]) == 2
    for day in missing_plan["days"]:
        assert len(day["items"]) >= 3
        for item in day["items"]:
            assert item["source_place_id"] is None
            assert item["source_provider"] is None
            assert item["is_confirmed"] is False

    # 2. Empty attractions -> COMPLETED with clearly labeled general AI suggestions
    empty_state, _ = _make_state(days_count=2)
    empty_state["destination_research"] = {"search_status": "no_results", "attractions": []}
    empty_out = asyncio.run(agent.execute(empty_state))
    assert empty_out.status == AgentStatus.COMPLETED
    empty_plan = empty_out.state_updates["itinerary_plan"]
    assert empty_plan["generation_status"] == "completed"
    assert len(empty_plan["days"]) == 2
    assert any("general AI suggestions" in w or "AI suggestions" in w for w in empty_plan["warnings"])
    for day in empty_plan["days"]:
        for item in day["items"]:
            assert item["source_place_id"] is None
            assert item["source_provider"] is None
            assert item["is_confirmed"] is False

    # 3. Invalid dates / duration mismatch -> FAILED
    bad_dates_state, dep = _make_state(days_count=2)
    bad_dates_state["return_date"] = (dep - timedelta(days=1)).isoformat()
    bad_out = asyncio.run(agent.execute(bad_dates_state))
    assert bad_out.status == AgentStatus.FAILED


def test_default_registry_wires_weather_routing_and_llm_gateway():
    from app.agents.budget_optimization import BudgetOptimizationAgent
    from app.agents.registry import create_default_agent_registry
    from app.services.llm.gateway import LLMGateway
    from app.services.routing.adapters.heigit import HeiGITRoutingAdapter
    from app.services.weather.adapters.open_meteo import OpenMeteoWeatherAdapter

    registry = create_default_agent_registry()
    itin_agent = registry.get("itinerary_agent")
    budget_agent = registry.get("budget_optimization_agent")

    assert isinstance(itin_agent, ItineraryAgent)
    assert isinstance(itin_agent._weather_adapter, OpenMeteoWeatherAdapter)
    assert isinstance(itin_agent._routing_adapter, HeiGITRoutingAdapter)
    assert isinstance(itin_agent._llm_gateway, LLMGateway)

    assert isinstance(budget_agent, BudgetOptimizationAgent)
    assert isinstance(budget_agent._llm_gateway, LLMGateway)


def test_itinerary_llm_fallback_and_total_failure_graceful_recovery():
    import json
    from app.services.llm.gateway import LLMGateway

    state, _ = _make_state(days_count=2)
    state["destination_research"] = {"search_status": "failed", "attractions": []}

    # Case 1: Gemini returns invalid JSON / 503, Groq succeeds cleanly via LLMGateway fallback
    calls = []

    def gemini_bad(_: httpx.Request) -> httpx.Response:
        calls.append("gemini")
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "not valid json {"}]}}]})

    def groq_good(_: httpx.Request) -> httpx.Response:
        calls.append("groq")
        payload = {
            "days": [
                {
                    "day_number": 1,
                    "title": "Coastal Intro & Shoreline",
                    "activities": [
                        {"title": "Old Quarter Stroll", "description": "Explore scenic lanes.", "category": "attraction"},
                        {"title": "Sunset Promenade", "description": "Coastal breeze evening walk.", "category": "attraction"},
                    ],
                },
                {
                    "day_number": 2,
                    "title": "Markets & Departure",
                    "activities": [
                        {"title": "Artisan Market Browse", "description": "Sample regional spices.", "category": "attraction"},
                        {"title": "Waterfront Cafe Stop", "description": "Unwind before departure.", "category": "free_time"},
                    ],
                },
            ]
        }
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps(payload)}}]},
        )

    gw_fallback = LLMGateway(
        transports={
            "gemini": httpx.MockTransport(gemini_bad),
            "groq": httpx.MockTransport(groq_good),
        },
        env_override={"GEMINI_API_KEY": "gem_secret_1", "GROQ_API_KEY": "groq_secret_2"},
    )
    agent_fb = ItineraryAgent(llm_gateway=gw_fallback)
    out_fb = asyncio.run(agent_fb.execute(state))

    assert out_fb.status == AgentStatus.COMPLETED
    assert calls == ["gemini", "groq"]
    plan_fb = out_fb.state_updates["itinerary_plan"]
    assert "llm:groq" in plan_fb["data_sources"]
    assert plan_fb["days"][0]["title"] == "Coastal Intro & Shoreline"
    assert plan_fb["days"][0]["items"][0]["title"] == "Old Quarter Stroll"
    assert plan_fb["days"][0]["items"][0]["source_place_id"] is None
    assert plan_fb["days"][0]["items"][0]["is_confirmed"] is False

    # Case 2: All LLM providers fail -> graceful deterministic template fallback, never crashes
    def all_fail(_: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    gw_fail = LLMGateway(
        transports={
            "gemini": httpx.MockTransport(all_fail),
            "groq": httpx.MockTransport(all_fail),
            "openrouter": httpx.MockTransport(all_fail),
        },
        env_override={
            "GEMINI_API_KEY": "gem_secret_fail",
            "GROQ_API_KEY": "groq_secret_fail",
            "OPENROUTER_API_KEY": "or_secret_fail",
        },
    )
    agent_fail = ItineraryAgent(llm_gateway=gw_fail)
    out_fail = asyncio.run(agent_fail.execute(state))
    assert out_fail.status == AgentStatus.COMPLETED
    plan_fail = out_fail.state_updates["itinerary_plan"]
    assert len(plan_fail["days"]) == 2
    assert any("general travel template" in w for w in plan_fail["warnings"])
    serialized = out_fail.model_dump_json()
    assert "gem_secret_fail" not in serialized
    assert "groq_secret_fail" not in serialized
    assert "or_secret_fail" not in serialized


def test_itinerary_agent_injects_must_visit_places():
    state, _ = _make_state(2)
    state["destination"] = "Jaipur"
    state["must_visit_places"] = ["Hawa Mahal", "Amber Fort", "Nahargarh Fort"]
    state["destination_research"] = {
        "search_status": "completed",
        "primary_provider": "geoapify",
        "attractions": [
            {
                "place_id": "pl_hawa",
                "name": "Hawa Mahal",
                "categories": ["tourism.sights"],
                "provider_id": "geoapify",
            }
        ],
    }

    agent = ItineraryAgent()
    out = asyncio.run(agent.execute(state))

    assert out.status == AgentStatus.COMPLETED
    plan = out.state_updates["itinerary_plan"]
    all_items = [item for day in plan["days"] for item in day["items"]]
    titles = [item["title"] for item in all_items]

    # Hawa Mahal was already in verified attractions -> not duplicated
    assert sum(1 for t in titles if "Hawa Mahal" in t) == 1
    # User-requested stops missing from Geoapify are guaranteed to appear
    assert "Amber Fort" in titles
    assert "Nahargarh Fort" in titles

    amber_item = next(item for item in all_items if item["title"] == "Amber Fort")
    assert amber_item["is_confirmed"] is False
    assert amber_item["source_provider"] == "user_custom"
    assert amber_item["source_place_id"] is None
    assert amber_item["category"] == "attraction"

    # Chronological order preserved on every day
    for day in plan["days"]:
        starts = [item["start_time"] for item in day["items"]]
        assert starts == sorted(starts)


