import asyncio
from datetime import date, timedelta

from app.agents import AgentStatus, BudgetOptimizationAgent, get_agent_registry
from app.graph.state import TripStateSnapshot
from app.graph.workflow import run_initial_trip_graph
from app.schemas.trip import (
    CurrencyCode,
    TransportPreference,
    TravelPlanRequest,
    TravelPreference,
)


def _base_state(budget: float = 50000.0, travelers: int = 2, days: int = 5):
    dep = date.today() + timedelta(days=10)
    ret = dep + timedelta(days=days - 1)
    req = TravelPlanRequest(
        source="Delhi (DEL)",
        destination="Goa (GOI)",
        departure_date=dep,
        return_date=ret,
        travelers=travelers,
        total_budget=budget,
        currency=CurrencyCode.INR,
        travel_preferences=[TravelPreference.BEACHES],
        transport_preference=TransportPreference.ANY,
        include_hotel_recommendations=True,
    )
    return run_initial_trip_graph(req)


def test_budget_agent_registered_as_operational():
    agent = get_agent_registry().get("budget_optimization_agent")
    assert isinstance(agent, BudgetOptimizationAgent)
    assert agent.implemented is True


def test_flight_train_bus_costs_missing_hotel_activity_prices_and_savings():
    state = _base_state(budget=50000.0, travelers=2, days=5)
    state["flight_research"] = {
        "search_status": "completed",
        "primary_provider": "serpapi",
        "offers": [{"provider_id": "serpapi", "total_price": 12000.0, "currency": "INR"}],
    }
    state["train_research"] = {
        "search_status": "completed",
        "primary_provider": "railcore",
        "fares": [
            {
                "provider_id": "railcore",
                "train_number": "12432",
                "travel_class": "3A",
                "total_fare": 2500.0,
                "currency": "INR",
            }
        ],
    }
    state["bus_research"] = {
        "search_status": "completed",
        "primary_provider": "apify",
        "intercity_trips": [
            {
                "provider_id": "apify",
                "operator": {"provider_id": "apify", "operator_name": "TestBus"},
                "schedule": {"provider_id": "apify", "origin": "Delhi", "destination": "Goa"},
                "fare": {"provider_id": "apify", "fare_amount": 1800.0, "currency": "INR"},
            }
        ],
    }
    # Geoapify properties with NO hotel/activity prices -> must stay unknown / 0.0
    state["hotel_research"] = {
        "search_status": "completed",
        "primary_provider": "geoapify",
        "accommodations": [{"provider_id": "geoapify", "place_id": "h1", "name": "Palm Resort"}],
    }
    state["destination_research"] = {
        "search_status": "completed",
        "primary_provider": "geoapify",
        "attractions": [{"provider_id": "geoapify", "place_id": "a1", "name": "Baga Beach"}],
    }
    state["itinerary_plan"] = {
        "generation_status": "completed",
        "days": [
            {
                "day_number": 1,
                "title": "Day 1",
                "items": [
                    {
                        "title": "Baga Beach",
                        "category": "attraction",
                        "description": "Visit",
                        "start_time": "09:30",
                        "end_time": "11:30",
                        "duration_minutes": 120,
                        "travel_distance_meters": 32000.0,
                    }
                ],
            }
        ],
    }

    agent = BudgetOptimizationAgent()
    out = asyncio.run(agent.execute(state))

    assert out.status == AgentStatus.COMPLETED
    be = out.state_updates["budget_estimate"]
    assert be["calculation_status"] == "completed"
    # Cheapest transport is bus (1800 * 2 = 3600 INR) vs flight (12000 INR)
    assert be["total_estimated"] == 3600.0
    assert be["per_person_estimated"] == 1800.0
    assert be["daily_estimated"] == 720.0
    # Insufficient pricing (hotel, activities, local_travel missing) -> within_budget must NOT be True
    assert be["within_budget"] is None
    assert be["budget_delta"] == 46400.0
    assert be["budget_fit_status"] == "incomplete_pricing"
    assert set(be["missing_cost_categories"]) == {"accommodation", "activities", "local_travel"}

    cats = {c["category"]: c for c in be["categories"]}
    assert cats["transport"]["status"] == "quoted"
    assert cats["transport"]["estimated_amount"] == 3600.0
    assert cats["accommodation"]["status"] == "unknown"
    assert cats["accommodation"]["estimated_amount"] == 0.0

    # Verifiable transport savings: 12000 - 3600 = 8400 INR
    transport_recs = [r for r in be["recommendations"] if r["category"] == "transport"]
    assert len(transport_recs) == 1
    assert transport_recs[0]["potential_savings"] == 8400.0
    assert any(r["category"] == "itinerary" for r in be["recommendations"])

    snapshot = TripStateSnapshot.model_validate({**state, **out.state_updates})
    assert snapshot.budget_estimate is not None


def test_multiple_currencies_converted_vs_unconverted_preserved():
    state = _base_state(budget=60000.0, travelers=2, days=4)
    state["flight_research"] = {
        "search_status": "completed",
        "offers": [{"provider_id": "duffel", "total_price": 450.0, "currency": "GBP"}],
    }

    # Case 1: No exchange rate -> preserved in unconverted_totals, no misleading 0 INR total
    agent_no_rate = BudgetOptimizationAgent()
    out1 = asyncio.run(agent_no_rate.execute(state))
    assert out1.status == AgentStatus.COMPLETED
    be1 = out1.state_updates["budget_estimate"]
    assert be1["calculation_status"] == "partial_failure"
    assert be1["total_estimated"] is None
    assert be1["within_budget"] is None
    assert be1["unconverted_totals"] == {"GBP": 450.0}
    assert any("GBP -> INR" in w for w in be1["warnings"])

    # Case 2: Explicit exchange rate provided -> converted accurately
    state["exchange_rates"] = {"GBP_INR": 105.0}
    out2 = asyncio.run(agent_no_rate.execute(state))
    be2 = out2.state_updates["budget_estimate"]
    assert be2["total_estimated"] == 47250.0
    assert be2["unconverted_totals"] == {}
    assert be2["conversions_applied"][0]["rate"] == 105.0


def test_over_budget_complete_pricing_and_partial_upstream_failure():
    state = _base_state(budget=20000.0, travelers=2, days=3)
    state["flight_research"] = {
        "search_status": "partial_failure",
        "offers": [{"provider_id": "serpapi", "total_price": 15000.0, "currency": "INR"}],
    }
    state["hotel_research"] = {
        "search_status": "completed",
        "accommodations": [
            {"provider_id": "partner", "name": "Hotel A", "price_per_night": 4000.0, "currency": "INR"}
        ],
    }
    state["destination_research"] = {
        "search_status": "completed",
        "attractions": [{"provider_id": "partner", "name": "Fort", "ticket_price": 500.0, "currency": "INR"}],
    }
    state["local_travel_estimate"] = {"amount": 1000.0, "currency": "INR"}
    state["additional_expenses"] = [{"label": "Meals", "amount": 2000.0, "currency": "INR"}]

    agent = BudgetOptimizationAgent()
    out = asyncio.run(agent.execute(state))
    be = out.state_updates["budget_estimate"]

    # 15000 flight + (4000 * 2 nights = 8000 hotel) + (500 * 2 pax = 1000 act) + 1000 local + 2000 other = 27000
    assert be["total_estimated"] == 27000.0
    assert be["within_budget"] is False
    assert be["budget_delta"] == -7000.0
    assert be["budget_fit_status"] == "over_budget"
    assert be["calculation_status"] == "partial_failure"
    assert be["missing_cost_categories"] == []
    assert any(r["category"] == "budget" for r in be["recommendations"])


def test_invalid_monetary_values_rejected_cleanly():
    agent = BudgetOptimizationAgent()

    bad_budget = _base_state()
    bad_budget["total_budget"] = -500
    assert asyncio.run(agent.execute(bad_budget)).status == AgentStatus.FAILED

    bad_exp = _base_state()
    bad_exp["additional_expenses"] = [{"label": "Invalid", "amount": -10}]
    assert asyncio.run(agent.execute(bad_exp)).status == AgentStatus.FAILED

    bad_rate = _base_state()
    bad_rate["flight_research"] = {"offers": [{"provider_id": "duffel", "total_price": 100, "currency": "USD"}]}
    bad_rate["exchange_rates"] = {"USD_INR": 0}
    assert asyncio.run(agent.execute(bad_rate)).status == AgentStatus.FAILED


def test_budget_without_user_budget_and_all_unknown_prices():
    from app.agents.final_response import FinalResponseAgent
    from app.agents.validation_consistency import ValidationConsistencyAgent

    # Case 1: total_budget=None AND all provider prices unknown -> total_estimated=None (no misleading 0)
    state_unknown = _base_state()
    state_unknown["total_budget"] = None
    state_unknown["source"] = "Delhi"
    state_unknown["destination"] = "Goa"
    state_unknown["departure_date"] = "2026-12-20"
    state_unknown["return_date"] = "2026-12-22"
    state_unknown["trip_duration_days"] = 3
    state_unknown["travel_preferences"] = ["Beaches"]
    state_unknown["transport_preference"] = "any"
    state_unknown["include_hotel_recommendations"] = True
    state_unknown["request_id"] = "trip_no_budget_unknown"

    agent = BudgetOptimizationAgent()
    out1 = asyncio.run(agent.execute(state_unknown))
    assert out1.status == AgentStatus.COMPLETED
    be1 = out1.state_updates["budget_estimate"]
    assert be1["user_budget"] is None
    assert be1["total_estimated"] is None
    assert be1["per_person_estimated"] is None
    assert be1["daily_estimated"] is None
    assert be1["budget_delta"] is None
    assert be1["within_budget"] is None
    assert be1["budget_fit_status"] == "no_budget_set"
    assert be1["quoted_total"] == 0.0
    assert be1["estimated_guidance_total"] == 0.0

    # ValidationConsistencyAgent & FinalResponseAgent handle total_budget=None and total_estimated=None
    state_with_budget = {**state_unknown, **out1.state_updates}
    val_out = asyncio.run(ValidationConsistencyAgent().execute(state_with_budget))
    assert val_out.status == AgentStatus.COMPLETED
    final_out = asyncio.run(
        FinalResponseAgent().execute({**state_with_budget, **val_out.state_updates, "status": "completed"})
    )
    assert final_out.status == AgentStatus.COMPLETED
    assert final_out.state_updates["final_response"]["budget"]["total_estimated"] is None

    # Case 2: total_budget=None with quoted flight + explicit local estimate -> separates quoted vs estimated
    state_mixed = dict(state_unknown)
    state_mixed["flight_research"] = {
        "search_status": "completed",
        "offers": [{"provider_id": "serpapi", "total_price": 9000.0, "currency": "INR"}],
    }
    state_mixed["local_travel_estimate"] = {"amount": 1500.0, "currency": "INR"}
    out2 = asyncio.run(agent.execute(state_mixed))
    be2 = out2.state_updates["budget_estimate"]
    assert be2["user_budget"] is None
    assert be2["quoted_total"] == 9000.0
    assert be2["estimated_guidance_total"] == 1500.0
    assert be2["total_estimated"] == 10500.0
    assert be2["within_budget"] is None
    assert be2["budget_fit_status"] == "incomplete_pricing"
    cats = {c["category"]: c for c in be2["categories"]}
    assert cats["transport"]["status"] == "quoted"
    assert cats["local_travel"]["status"] == "estimated"
    assert cats["accommodation"]["status"] == "unknown"


def test_budget_llm_gateway_fallback_and_failure_isolation():
    import json
    import httpx
    from app.services.llm.gateway import LLMGateway

    state = _base_state(budget=40000.0, travelers=2, days=3)
    state["flight_research"] = {
        "offers": [{"provider_id": "serpapi", "total_price": 12000.0, "currency": "INR"}]
    }

    def gemini_503(_: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    def groq_ok(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "guidance_summary": "Transport is quoted; compare hotel cancellation flexibility early.",
                                    "recommendations": [
                                        {
                                            "category": "accommodation",
                                            "title": "Compare refundable stays",
                                            "description": "Book stays near transit hubs to minimize daily cab rides.",
                                        }
                                    ],
                                }
                            )
                        }
                    }
                ]
            },
        )

    gw = LLMGateway(
        transports={"gemini": httpx.MockTransport(gemini_503), "groq": httpx.MockTransport(groq_ok)},
        env_override={"GEMINI_API_KEY": "gem_b_1", "GROQ_API_KEY": "groq_b_2"},
    )
    agent = BudgetOptimizationAgent(llm_gateway=gw)
    out = asyncio.run(agent.execute(state))
    assert out.status == AgentStatus.COMPLETED
    be = out.state_updates["budget_estimate"]
    # Python deterministic math remains exact
    assert be["total_estimated"] == 12000.0
    assert be["quoted_total"] == 12000.0
    assert be["llm_guidance"] == "Transport is quoted; compare hotel cancellation flexibility early."
    assert any(r["title"] == "Compare refundable stays" and r["potential_savings"] is None for r in be["recommendations"])
    assert "llm:groq" in be["source_references"]

    # Total LLM failure -> deterministic math still completes with zero crash
    gw_broken = LLMGateway(
        transports={"gemini": httpx.MockTransport(gemini_503)},
        env_override={"GEMINI_API_KEY": "gem_b_fail"},
    )
    out_broken = asyncio.run(BudgetOptimizationAgent(llm_gateway=gw_broken).execute(state))
    assert out_broken.status == AgentStatus.COMPLETED
    assert out_broken.state_updates["budget_estimate"]["total_estimated"] == 12000.0
    assert "gem_b_fail" not in out_broken.model_dump_json()


def test_budget_agent_combines_outbound_and_return_transport_fares():
    state = _base_state(budget=60000.0, travelers=2)
    state["flight_research"] = {
        "search_status": "completed",
        "primary_provider": "serpapi",
        "offers": [
            {"provider_id": "serpapi", "offer_id": "out_1", "total_price": 17826.0, "currency": "INR"},
            {"provider_id": "serpapi", "offer_id": "out_2", "total_price": 21500.0, "currency": "INR"},
        ],
        "return_offers": [
            {"provider_id": "serpapi", "offer_id": "ret_1", "total_price": 15700.0, "currency": "INR"},
            {"provider_id": "serpapi", "offer_id": "ret_2", "total_price": 19200.0, "currency": "INR"},
        ],
    }

    out = asyncio.run(BudgetOptimizationAgent().execute(state))
    assert out.status == AgentStatus.COMPLETED
    be = out.state_updates["budget_estimate"]
    # Best outbound (17826) + best return (15700) = 33526
    assert be["quoted_total"] == 33526.0
    assert be["total_estimated"] == 33526.0
    assert be["per_person_estimated"] == 16763.0
    assert be["budget_delta"] == 26474.0
    # Hotel/activity/local_travel quotes are absent -> stays honest (None / incomplete_pricing)
    assert be["within_budget"] is None
    assert be["budget_fit_status"] == "incomplete_pricing"
    transport_cat = next(c for c in be["categories"] if c["category"] == "transport")
    assert transport_cat["estimated_amount"] == 33526.0
    assert "Outbound" in transport_cat["notes"] and "Return" in transport_cat["notes"]


def test_budget_agent_prefers_available_train_over_cheaper_not_available_train():
    state = _base_state(budget=25000.0, travelers=2)
    state["train_research"] = {
        "search_status": "completed",
        "primary_provider": "railcore",
        "availability": [
            {"provider_id": "railcore", "train_number": "12001", "travel_class": "SL", "status": "NOT AVAILABLE", "availability_text": "NOT AVAILABLE"},
            {"provider_id": "railcore", "train_number": "12432", "travel_class": "3A", "status": "AVAILABLE", "availability_text": "AVAILABLE-0018"},
        ],
        "fares": [
            {"provider_id": "railcore", "train_number": "12001", "travel_class": "SL", "total_fare": 550.0, "currency": "INR"},
            {"provider_id": "railcore", "train_number": "12432", "travel_class": "3A", "total_fare": 1800.0, "currency": "INR"},
        ],
        "return_availability": [
            {"provider_id": "railcore", "train_number": "12002", "travel_class": "SL", "status": "REGRET", "availability_text": "REGRET/NO ROOM"},
            {"provider_id": "railcore", "train_number": "12431", "travel_class": "3A", "status": "AVAILABLE", "availability_text": "AVAILABLE-0010"},
        ],
        "return_fares": [
            {"provider_id": "railcore", "train_number": "12002", "travel_class": "SL", "total_fare": 500.0, "currency": "INR"},
            {"provider_id": "railcore", "train_number": "12431", "travel_class": "3A", "total_fare": 1650.0, "currency": "INR"},
        ],
    }

    out = asyncio.run(BudgetOptimizationAgent().execute(state))
    assert out.status == AgentStatus.COMPLETED
    be = out.state_updates["budget_estimate"]
    # Must NOT stick on 550+500 unavailable minimum; picks available 1800*2 + 1650*2 = 6900
    assert be["quoted_total"] == 6900.0
    assert be["total_estimated"] == 6900.0
    transport_cat = next(c for c in be["categories"] if c["category"] == "transport")
    assert transport_cat["estimated_amount"] == 6900.0
