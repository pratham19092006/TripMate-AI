import asyncio
from datetime import date, datetime, timedelta, timezone

from app.agents import AgentStatus, ValidationConsistencyAgent, get_agent_registry
from app.graph.state import TripStateSnapshot
from app.graph.workflow import run_initial_trip_graph
from app.schemas.trip import (
    CurrencyCode,
    TransportPreference,
    TravelPlanRequest,
    TravelPreference,
)


def _fresh_ts() -> str:
    return datetime.now(timezone.utc).isoformat()


def _valid_complete_state():
    dep = date(2026, 12, 14)  # Monday
    ret = date(2026, 12, 16)  # Wednesday (3 days)
    req = TravelPlanRequest(
        source="Delhi (DEL)",
        destination="Goa (GOI)",
        departure_date=dep,
        return_date=ret,
        travelers=2,
        total_budget=40000.0,
        currency=CurrencyCode.INR,
        travel_preferences=[TravelPreference.BEACHES],
        transport_preference=TransportPreference.ANY,
        include_hotel_recommendations=True,
    )
    state = run_initial_trip_graph(req)
    ts = _fresh_ts()

    state["flight_research"] = {
        "search_status": "completed",
        "primary_provider": "serpapi",
        "origin_iata": "DEL",
        "destination_iata": "GOI",
        "searched_at": ts,
        "offers": [
            {
                "provider_id": "serpapi",
                "total_price": 12000.0,
                "currency": "INR",
                "segments": [
                    {
                        "carrier": "AI",
                        "flight_number": "AI-881",
                        "origin_iata": "DEL",
                        "destination_iata": "GOI",
                        "departure_time": "2026-12-14T08:00:00+05:30",
                    }
                ],
            }
        ],
    }
    state["train_research"] = {
        "search_status": "completed",
        "primary_provider": "railcore",
        "origin_station": "NDLS",
        "destination_station": "MAO",
        "journey_date": "2026-12-14",
        "searched_at": ts,
        "fares": [],
    }
    state["bus_research"] = {
        "search_status": "completed",
        "primary_provider": "apify",
        "origin": "Delhi",
        "destination": "Goa",
        "travel_date": "2026-12-14",
        "searched_at": ts,
        "intercity_trips": [
            {
                "provider_id": "apify",
                "operator": {"provider_id": "apify", "operator_name": "InterCity"},
                "schedule": {"provider_id": "apify", "origin": "Delhi", "destination": "Goa"},
                "fare": {"provider_id": "apify", "fare_amount": 2000.0, "currency": "INR"},
            }
        ],
    }
    state["hotel_research"] = {
        "search_status": "completed",
        "primary_provider": "geoapify",
        "destination": "Goa",
        "searched_at": ts,
        "supports_live_pricing": False,
        "supports_live_availability": False,
        "attribution": "© OpenStreetMap contributors / Geoapify",
        "accommodations": [
            {
                "provider_id": "geoapify",
                "place_id": "hotel_1",
                "name": "Palm Resort Goa",
                "supports_live_pricing": False,
                "supports_live_availability": False,
                "is_bookable": False,
            }
        ],
    }
    state["destination_research"] = {
        "search_status": "completed",
        "primary_provider": "geoapify",
        "destination": "Goa",
        "searched_at": ts,
        "attribution": "© OpenStreetMap contributors / Geoapify",
        "attractions": [
            {
                "provider_id": "geoapify",
                "place_id": "attr_1",
                "name": "Baga Beach",
                "opening_hours": "Mo-Su 06:00-22:00",
                "coordinates": {"latitude": 15.5553, "longitude": 73.7517},
            },
            {
                "provider_id": "geoapify",
                "place_id": "attr_2",
                "name": "Aguada Fort",
                "opening_hours": "Mo-Su 09:00-18:00",
                "coordinates": {"latitude": 15.4922, "longitude": 73.7736},
            },
        ],
    }
    state["itinerary_plan"] = {
        "generation_status": "completed",
        "generated_at": ts,
        "days": [
            {
                "day_number": 1,
                "date": "2026-12-14",
                "title": "Day 1",
                "items": [
                    {
                        "title": "Baga Beach",
                        "category": "attraction",
                        "description": "Coastal beach visit",
                        "start_time": "09:00",
                        "end_time": "11:00",
                        "duration_minutes": 120,
                        "source_place_id": "attr_1",
                    },
                    {
                        "title": "Aguada Fort",
                        "category": "attraction",
                        "description": "Historic coastal fort",
                        "start_time": "12:00",
                        "end_time": "14:00",
                        "duration_minutes": 120,
                        "source_place_id": "attr_2",
                    },
                ],
            }
        ],
    }
    state["budget_estimate"] = {
        "calculation_status": "completed",
        "calculated_at": ts,
        "currency": "INR",
        "total_estimated": 12000.0,
        "within_budget": True,
        "budget_delta": 28000.0,
        "per_person_estimated": 6000.0,
        "categories": [
            {
                "category": "flights",
                "estimated_amount": 12000.0,
                "currency": "INR",
                "source_provider": "serpapi",
            }
        ],
        "missing_cost_categories": [],
        "unconverted_totals": {},
    }
    state["agent_statuses"] = {
        aid: {
            **rec,
            "status": (
                "pending"
                if aid in ("validation_consistency_agent", "final_response_agent")
                else "completed"
            ),
        }
        for aid, rec in state.get("agent_statuses", {}).items()
    }
    return state


def test_validation_agent_registered_as_operational():
    agent = get_agent_registry().get("validation_consistency_agent")
    assert isinstance(agent, ValidationConsistencyAgent)
    assert agent.implemented is True


def test_valid_complete_trip_passes_all_checks_without_mutation():
    state = _valid_complete_state()
    original_itinerary = state["itinerary_plan"].copy()

    agent = ValidationConsistencyAgent()
    out = asyncio.run(agent.execute(state))

    assert out.status == AgentStatus.COMPLETED
    report = out.state_updates["validation_report"]
    assert report["overall_status"] == "valid"
    assert report["is_consistent"] is True
    assert report["ready_for_final_response"] is True
    assert len(report["checks_passed"]) == 8
    assert report["errors"] == []
    assert report["warnings"] == []
    assert state["itinerary_plan"] == original_itinerary

    snapshot = TripStateSnapshot.model_validate({**state, **out.state_updates})
    assert snapshot.validation_report.overall_status == "valid"


def test_invalid_dates_duration_and_transport_mismatches_invalidate_trip():
    state = _valid_complete_state()
    state["trip_duration_days"] = 9  # mismatch against 3-day range
    state["flight_research"]["origin_iata"] = "BOM"
    state["flight_research"]["offers"][0]["segments"][0]["departure_time"] = "2027-01-01T10:00:00Z"
    state["train_research"]["destination_station"] = "CSMT"
    state["train_research"]["journey_date"] = "2026-12-25"
    state["bus_research"]["intercity_trips"].append(
        {"provider_id": "transitland", "operator": {"provider_id": "transitland"}}
    )

    out = asyncio.run(ValidationConsistencyAgent().execute(state))
    assert out.status == AgentStatus.COMPLETED
    report = out.state_updates["validation_report"]

    assert report["overall_status"] == "invalid"
    assert report["is_consistent"] is False
    assert report["ready_for_final_response"] is False
    check_ids = {f["check_id"] for f in report["errors"]}
    assert {
        "trip_request_duration",
        "flight_route_mismatch",
        "flight_date_mismatch",
        "train_route_mismatch",
        "train_date_mismatch",
        "bus_capability_violation",
    }.issubset(check_ids)
    assert "flight_research_agent" in report["affected_agents"]
    assert "train_research_agent" in report["affected_agents"]
    assert "bus_research_agent" in report["affected_agents"]


def test_itinerary_overlaps_duplicates_invalid_refs_dates_and_opening_hours():
    state = _valid_complete_state()
    state["itinerary_plan"]["days"] = [
        {
            "day_number": 1,
            "date": "2026-12-20",  # out of trip range
            "title": "Day 1",
            "items": [
                {
                    "title": "Aguada Fort Late",
                    "start_time": "20:00",  # outside Mo-Su 09:00-18:00
                    "end_time": "21:30",
                    "source_place_id": "attr_2",
                },
                {
                    "title": "Overlap Unknown",
                    "start_time": "21:00",  # overlaps 20:00-21:30
                    "end_time": "22:00",
                    "source_place_id": "unknown_place",
                },
                {
                    "title": "Duplicate Aguada",
                    "start_time": "22:00",
                    "end_time": "23:00",
                    "source_place_id": "attr_2",
                },
            ],
        },
        {"day_number": 2, "date": "2026-12-15", "items": []},
        {"day_number": 3, "date": "2026-12-16", "items": []},
        {"day_number": 4, "date": "2026-12-17", "items": []},  # exceeds 3 days
    ]

    out = asyncio.run(ValidationConsistencyAgent().execute(state))
    report = out.state_updates["validation_report"]

    assert report["overall_status"] == "invalid"
    error_ids = {f["check_id"] for f in report["errors"]}
    assert {
        "itinerary_duration_exceeded",
        "itinerary_date_out_of_range",
        "itinerary_outside_opening_hours",
        "itinerary_time_overlap",
        "itinerary_invalid_reference",
        "itinerary_duplicate_activity",
    }.issubset(error_ids)


def test_budget_arithmetic_currency_and_per_person_validation():
    state = _valid_complete_state()
    state["budget_estimate"].update(
        {
            "currency": "USD",
            "total_estimated": 99999.0,  # does not equal category sum 12000
            "budget_delta": 1.0,
            "per_person_estimated": 1.0,
            "missing_cost_categories": ["accommodation", "activities"],
        }
    )

    out = asyncio.run(ValidationConsistencyAgent().execute(state))
    report = out.state_updates["validation_report"]

    assert report["overall_status"] == "invalid"
    error_ids = {f["check_id"] for f in report["errors"]}
    warning_ids = {f["check_id"] for f in report["warnings"]}
    assert {
        "budget_currency_mismatch",
        "budget_arithmetic_mismatch",
        "budget_category_currency_mismatch",
        "budget_delta_mismatch",
        "budget_per_person_mismatch",
    }.issubset(error_ids)
    assert "budget_incomplete_categories" in warning_ids


def test_geoapify_booking_or_live_pricing_claim_is_critical():
    state = _valid_complete_state()
    state["hotel_research"]["supports_live_pricing"] = True
    state["hotel_research"]["accommodations"][0]["is_bookable"] = True

    out = asyncio.run(ValidationConsistencyAgent().execute(state))
    report = out.state_updates["validation_report"]

    assert report["overall_status"] == "invalid"
    assert report["ready_for_final_response"] is False
    critical_ids = {
        f["check_id"] for f in report["errors"] if f["severity"] == "critical"
    }
    assert "unsupported_hotel_booking_claim" in critical_ids
    assert "unsupported_property_booking_claim" in critical_ids


def test_missing_or_stale_timestamps_produce_non_blocking_warnings():
    state = _valid_complete_state()
    stale_ts = (datetime.now(timezone.utc) - timedelta(hours=36)).isoformat()
    state["flight_research"]["searched_at"] = stale_ts
    del state["hotel_research"]["searched_at"]

    out = asyncio.run(ValidationConsistencyAgent().execute(state))
    report = out.state_updates["validation_report"]

    assert report["overall_status"] == "valid_with_warnings"
    assert report["is_consistent"] is True
    assert report["ready_for_final_response"] is True
    warning_ids = {f["check_id"] for f in report["warnings"]}
    assert "stale_data_flight_research" in warning_ids
    assert "missing_timestamp_hotel_research" in warning_ids


def test_agent_execution_statuses_skipped_partial_and_core_failure():
    state = _valid_complete_state()
    state["agent_statuses"] = {
        "hotel_research_agent": {"status": "skipped", "message": "User opted out"},
        "bus_research_agent": {"status": "failed", "error": "Provider timeout"},
    }

    # Optional skip -> info, partial transport failure with other transport intact -> warning
    out_warn = asyncio.run(ValidationConsistencyAgent().execute(state))
    rep_warn = out_warn.state_updates["validation_report"]
    assert rep_warn["overall_status"] == "valid_with_warnings"
    assert rep_warn["is_consistent"] is True
    assert any(f["check_id"] == "agent_skipped_hotel_research_agent" for f in rep_warn["info"])
    assert any(
        f["check_id"] == "agent_partial_failure_bus_research_agent"
        for f in rep_warn["warnings"]
    )

    # Core synthesis agent failure -> critical and invalid
    state["agent_statuses"]["itinerary_agent"] = {
        "status": "failed",
        "error": "No itinerary days produced",
    }
    out_fail = asyncio.run(ValidationConsistencyAgent().execute(state))
    rep_fail = out_fail.state_updates["validation_report"]
    assert rep_fail["overall_status"] == "invalid"
    assert rep_fail["is_consistent"] is False
    assert any(
        f["check_id"] == "agent_failed_itinerary_agent" and f["severity"] == "critical"
        for f in rep_fail["errors"]
    )


def test_missing_required_trip_state_fails_gracefully():
    out = asyncio.run(ValidationConsistencyAgent().execute({"request_id": "r1"}))
    assert out.status == AgentStatus.FAILED
    assert out.state_updates == {}
