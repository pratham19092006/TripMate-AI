from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import re
from typing import Any, Dict

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.routes import recommendations as rec_routes
from app.main import app
from app.schemas.recommendations import (
    AccommodationRecommendation,
    ActivityRecommendation,
    DestinationRecommendation,
    EffectiveRecommendationContext,
    RecommendationResponse,
    RecommendationSufficiency,
    ScoreFactor,
    StyleBudgetSuitability,
)
from app.schemas.trip import (
    CurrencyCode,
    TransportPreference,
    TravelPlanRequest,
    TravelPlanResponse,
    TravelPreference,
    WorkflowStepStatus,
)
from app.services.profile_store import InMemoryTravelProfileStore
from app.services.providers import ProviderRegistry, create_default_registry
from app.services.recommendations import PersonalizedRecommendationService
from app.services.trip_store import InMemoryTripStore, StoredTripRecord


def _build_geoapify_registry(api_key: str | None = "geo_test_secret_123") -> ProviderRegistry:
    env = {"GEOAPIFY_API_KEY": api_key} if api_key else {}
    return create_default_registry(env_override=env)


def _mock_geoapify_transport(
    *,
    fail_places: bool = False,
    fail_geocode: bool = False,
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/v1/geocode/search" in url:
            if fail_geocode:
                return httpx.Response(503, json={"message": "Geocode service temporarily down"})
            return httpx.Response(
                200,
                json={
                    "features": [
                        {
                            "properties": {
                                "place_id": "geo_city_goa",
                                "lat": 15.2993,
                                "lon": 74.124,
                                "formatted": "Goa, India",
                                "datasource": {
                                    "sourcename": "openstreetmap",
                                    "attribution": "© OpenStreetMap contributors",
                                },
                            }
                        }
                    ]
                },
            )

        if "/v2/places" in url:
            if fail_places:
                return httpx.Response(500, json={"message": "Places failure apiKey=geo_test_secret_123"})
            cats_param = request.url.params.get("categories", "")
            if "accommodation." in cats_param:
                return httpx.Response(
                    200,
                    json={
                        "features": [
                            {
                                "properties": {
                                    "place_id": "acc_boutique_1",
                                    "name": "Palm Boutique Hotel Goa",
                                    "categories": ["accommodation.hotel"],
                                    "formatted": "Calangute Road, Goa",
                                    "lat": 15.305,
                                    "lon": 74.128,
                                    "distance": 1200,
                                    "website": "https://palmboutique.example.com",
                                    "facilities": {
                                        "internet_access": True,
                                        "wheelchair": True,
                                    },
                                    "datasource": {
                                        "sourcename": "openstreetmap",
                                        "attribution": "© OpenStreetMap contributors",
                                    },
                                }
                            },
                            {
                                "properties": {
                                    "place_id": "acc_hostel_2",
                                    "name": "Backpacker Nest Hostel",
                                    "categories": ["accommodation.hostel"],
                                    "formatted": "Anjuna, Goa",
                                    "lat": 15.31,
                                    "lon": 74.13,
                                    "distance": 4500,
                                }
                            },
                        ]
                    },
                )

            return httpx.Response(
                200,
                json={
                    "features": [
                        {
                            "properties": {
                                "place_id": "poi_beach_1",
                                "name": "Palolem Sunset Beach & Seafood Cafe",
                                "categories": ["beach", "catering.cafe"],
                                "formatted": "South Goa, India",
                                "lat": 15.301,
                                "lon": 74.126,
                                "distance": 950,
                                "opening_hours": "06:00-22:00",
                                "facilities": {"wheelchair": True},
                                "datasource": {
                                    "sourcename": "openstreetmap",
                                    "attribution": "© OpenStreetMap contributors",
                                },
                            }
                        },
                        {
                            "properties": {
                                "place_id": "poi_fort_2",
                                "name": "Chapora Cliff Fort",
                                "categories": ["tourism.sights"],
                                "formatted": "North Goa, India",
                                "lat": 15.33,
                                "lon": 74.15,
                                "distance": 5100,
                            }
                        },
                    ]
                },
            )

        return httpx.Response(404)

    return httpx.MockTransport(handler)


@pytest.fixture
def rec_env():
    app.dependency_overrides.clear()
    profile_store = InMemoryTravelProfileStore()
    trip_store = InMemoryTripStore()
    app.dependency_overrides[rec_routes.get_rec_profile_store_dep] = lambda: profile_store
    app.dependency_overrides[rec_routes.get_rec_trip_store_dep] = lambda: trip_store
    yield profile_store, trip_store
    app.dependency_overrides.clear()
    profile_store.clear()
    trip_store.clear()


def test_1_deterministic_scoring_places_accommodations_and_suitability(rec_env):
    profile_store, trip_store = rec_env
    from app.schemas.profile import TravelProfileCreateRequest

    profile_store.create(
        TravelProfileCreateRequest(
            profile_id="rec_alice",
            display_name="Alice",
            preferred_travel_types=["Beaches", "Local Food"],
            preferred_destinations=["Goa"],
            budget_range={"min_amount": 20000, "max_amount": 60000},
            preferred_currency="INR",
            preferred_transport_modes=["flight"],
            accommodation_preferences={
                "preferred_types": ["Boutique Hotel"],
                "preferred_amenities": ["Wi-Fi"],
                "include_hotel_recommendations": True,
            },
            interests_and_activities=["Seafood", "Sunset"],
            dietary_preferences=["Vegetarian"],
            accessibility_preferences=["Step-free access"],
            preferred_trip_pace="relaxed",
            travel_style="mid_range",
        )
    )

    service = PersonalizedRecommendationService(
        profile_store=profile_store,
        trip_store=trip_store,
        provider_registry=_build_geoapify_registry(),
        transport=_mock_geoapify_transport(),
    )
    app.dependency_overrides[rec_routes.get_recommendation_service] = lambda: service

    with TestClient(app) as client:
        resp = client.get("/api/recommendations/profile/rec_alice")

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "completed"
    assert body["active_destination"] == "Goa"
    assert body["sufficiency"]["sufficient_for_personalization"] is True

    # Goa ranks #1 deterministically with high match score and breakdown
    top_dest = body["destinations"][0]
    assert top_dest["destination"] == "Goa"
    assert top_dest["match_score"] >= 80
    assert "Beaches" in top_dest["matched_preferences"]
    assert any(f["factor"] == "preferred_destination" for f in top_dest["score_breakdown"])

    # Real-world Geoapify activities scored deterministically with no fabricated prices/ratings
    assert len(body["activities"]) == 2
    top_act = body["activities"][0]
    assert top_act["name"] == "Palolem Sunset Beach & Seafood Cafe"
    assert top_act["provider_id"] == "geoapify"
    assert top_act["match_score"] > body["activities"][1]["match_score"]
    assert top_act["data_kind"] == "static_reference"

    # Real-world Geoapify accommodations scored strictly non-bookable without pricing
    assert len(body["accommodations"]) == 2
    top_hotel = body["accommodations"][0]
    assert top_hotel["name"] == "Palm Boutique Hotel Goa"
    assert top_hotel["is_bookable"] is False
    assert top_hotel["price_available"] is False
    assert top_hotel["supports_live_pricing"] is False
    assert top_hotel["match_score"] > body["accommodations"][1]["match_score"]

    # Suitability assessment preserves dietary + accessibility + style + budget
    suit = body["suitability_assessment"]
    assert suit["status"] == "aligned"
    assert suit["compatibility_score"] == 80
    assert any("Vegetarian" in n for n in suit["dietary_and_accessibility_notes"])
    assert any("Step-free access" in n for n in suit["dietary_and_accessibility_notes"])
    assert {s["domain"] for s in body["provider_sources"]} == {
        "destinations",
        "destination_activities",
        "accommodations",
    }


def test_2_explicit_request_overrides_conflicting_saved_profile_preferences(rec_env):
    profile_store, trip_store = rec_env
    from app.schemas.profile import TravelProfileCreateRequest

    profile_store.create(
        TravelProfileCreateRequest(
            profile_id="rec_override_user",
            preferred_travel_types=["Beaches", "Relaxation"],
            preferred_destinations=["Goa"],
            budget_range={"min_amount": 30000, "max_amount": 60000},
            preferred_currency="INR",
            preferred_transport_modes=["bus"],
            travel_style="budget",
            preferred_trip_pace="relaxed",
        )
    )

    service = PersonalizedRecommendationService(
        profile_store=profile_store,
        trip_store=trip_store,
        provider_registry=_build_geoapify_registry(),
        transport=_mock_geoapify_transport(),
    )
    app.dependency_overrides[rec_routes.get_recommendation_service] = lambda: service

    with TestClient(app) as client:
        resp = client.post(
            "/api/recommendations",
            json={
                "profile_id": "rec_override_user",
                "destination": "Kyoto",
                "travel_preferences": ["Heritage & Culture", "Sightseeing"],
                "budget_amount": 15000,
                "currency": "EUR",
                "transport_preference": "train",
                "travel_style": "luxury",
                "preferred_trip_pace": "packed",
            },
        )

    assert resp.status_code == 200
    body = resp.json()
    ctx = body["effective_context"]
    assert ctx["active_destination"] == "Kyoto"
    assert ctx["travel_preferences"] == ["Heritage & Culture", "Sightseeing"]
    assert ctx["currency"] == "EUR"
    assert ctx["transport_modes"] == ["train"]
    assert ctx["travel_style"] == "luxury"
    assert ctx["preferred_trip_pace"] == "packed"
    assert len(ctx["applied_overrides"]) >= 4
    assert body["destinations"][0]["destination"] == "Kyoto"
    # Budget 15,000 is below saved min 30,000 -> caution suitability flag
    assert body["suitability_assessment"]["status"] == "caution"


def test_3_trip_history_marks_previously_visited_destinations(rec_env):
    profile_store, trip_store = rec_env
    from app.schemas.profile import TravelProfileCreateRequest

    profile_store.create(
        TravelProfileCreateRequest(
            profile_id="hist_traveler",
            preferred_travel_types=["Beaches", "Relaxation", "Local Food", "Adventure"],
            preferred_trip_pace="relaxed",
            travel_style="mid_range",
        )
    )

    dep = date.today() + timedelta(days=10)
    ret = dep + timedelta(days=3)
    req = TravelPlanRequest(
        source="Delhi",
        destination="Goa (GOI)",
        departure_date=dep,
        return_date=ret,
        travelers=2,
        total_budget=40000,
        currency=CurrencyCode.INR,
        travel_preferences=[TravelPreference.BEACHES],
        transport_preference=TransportPreference.FLIGHT,
        include_hotel_recommendations=True,
    )
    now = datetime.now(timezone.utc)
    trip_store.save(
        StoredTripRecord(
            request_id="trip_visited_goa",
            profile_id="hist_traveler",
            created_at=now,
            updated_at=now,
            status="completed",
            phase="phase_5_completed",
            next_route="final",
            response=TravelPlanResponse(
                request_id="trip_visited_goa",
                profile_id="hist_traveler",
                status="completed",
                phase="phase_5_completed",
                message="Completed Goa trip",
                created_at=now,
                trip_duration_days=4,
                normalized_request=req,
                next_route="final",
                workflow_steps=[
                    WorkflowStepStatus(id="request_validation", label="Valid", status="completed")
                ],
            ),
        )
    )

    service = PersonalizedRecommendationService(
        profile_store=profile_store,
        trip_store=trip_store,
        provider_registry=_build_geoapify_registry(api_key=None),
    )
    app.dependency_overrides[rec_routes.get_recommendation_service] = lambda: service

    with TestClient(app) as client:
        resp = client.post(
            "/api/recommendations",
            json={"profile_id": "hist_traveler"},
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["sufficiency"]["has_trip_history"] is True
    assert body["effective_context"]["visited_destinations"] == ["Goa"]
    by_name = {d["destination"]: d for d in body["destinations"]}
    assert by_name["Goa"]["previously_visited"] is True
    assert by_name["Bali"]["previously_visited"] is False
    # Bali (unvisited matching all 4 tags) ranks strictly higher than Goa (-5 visited novelty penalty)
    assert body["destinations"][0]["destination"] == "Bali"


def test_4_insufficient_data_returns_honest_empty_recommendations(rec_env):
    profile_store, trip_store = rec_env
    from app.schemas.profile import TravelProfileCreateRequest

    profile_store.create(TravelProfileCreateRequest(profile_id="blank_user"))
    service = PersonalizedRecommendationService(
        profile_store=profile_store,
        trip_store=trip_store,
        provider_registry=_build_geoapify_registry(),
        transport=_mock_geoapify_transport(),
    )
    app.dependency_overrides[rec_routes.get_recommendation_service] = lambda: service

    with TestClient(app) as client:
        empty_req = client.post("/api/recommendations", json={})
        blank_prof = client.get("/api/recommendations/profile/blank_user")

    for resp in (empty_req, blank_prof):
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "insufficient_data"
        assert body["sufficiency"]["sufficient_for_personalization"] is False
        assert body["destinations"] == []
        assert body["activities"] == []
        assert body["accommodations"] == []
        assert body["suitability_assessment"]["status"] == "insufficient_data"
        assert len(body["insufficient_data_reasons"]) >= 1


def test_5_provider_failure_and_unconfigured_degrade_without_fabrication(rec_env):
    profile_store, trip_store = rec_env
    from app.schemas.profile import TravelProfileCreateRequest

    profile_store.create(
        TravelProfileCreateRequest(
            profile_id="resilient_user",
            preferred_travel_types=["Beaches"],
            preferred_destinations=["Goa"],
        )
    )

    # Case A: Geoapify Places HTTP 500 error (must redact key & never fabricate places)
    failing_service = PersonalizedRecommendationService(
        profile_store=profile_store,
        trip_store=trip_store,
        provider_registry=_build_geoapify_registry(),
        transport=_mock_geoapify_transport(fail_places=True),
    )
    app.dependency_overrides[rec_routes.get_recommendation_service] = lambda: failing_service

    with TestClient(app) as client:
        res_a = client.get("/api/recommendations/profile/resilient_user")
    assert res_a.status_code == 200
    body_a = res_a.json()
    assert body_a["status"] == "partial"
    assert len(body_a["destinations"]) >= 1
    assert body_a["activities"] == []
    assert body_a["accommodations"] == []
    assert any(s["status"] == "failed" for s in body_a["provider_sources"])
    assert "geo_test_secret_123" not in str(body_a)

    # Case B: Unconfigured Geoapify provider
    unconfigured_service = PersonalizedRecommendationService(
        profile_store=profile_store,
        trip_store=trip_store,
        provider_registry=_build_geoapify_registry(api_key=None),
    )
    app.dependency_overrides[rec_routes.get_recommendation_service] = lambda: unconfigured_service

    with TestClient(app) as client:
        res_b = client.get("/api/recommendations/profile/resilient_user")
    assert res_b.status_code == 200
    body_b = res_b.json()
    assert body_b["status"] == "partial"
    assert len(body_b["destinations"]) >= 1
    assert body_b["activities"] == []
    assert any(s["data_kind"] == "unavailable" for s in body_b["provider_sources"])


def test_6_missing_profile_404_ownership_403_and_ts_contract_parity(rec_env):
    profile_store, trip_store = rec_env
    from app.schemas.profile import TravelProfileCreateRequest

    profile_store.create(TravelProfileCreateRequest(profile_id="owner_a"))
    profile_store.create(TravelProfileCreateRequest(profile_id="owner_b"))

    dep = date.today() + timedelta(days=5)
    ret = dep + timedelta(days=2)
    req = TravelPlanRequest(
        source="Mumbai",
        destination="Goa",
        departure_date=dep,
        return_date=ret,
        travelers=2,
        total_budget=30000,
        currency=CurrencyCode.INR,
        travel_preferences=[TravelPreference.BEACHES],
        transport_preference=TransportPreference.FLIGHT,
    )
    now = datetime.now(timezone.utc)
    trip_store.save(
        StoredTripRecord(
            request_id="trip_a_only",
            profile_id="owner_a",
            created_at=now,
            updated_at=now,
            status="completed",
            phase="phase_5_completed",
            next_route="final",
            response=TravelPlanResponse(
                request_id="trip_a_only",
                profile_id="owner_a",
                status="completed",
                phase="phase_5_completed",
                message="Done",
                created_at=now,
                trip_duration_days=3,
                normalized_request=req,
                next_route="final",
                workflow_steps=[
                    WorkflowStepStatus(id="request_validation", label="Valid", status="completed")
                ],
            ),
        )
    )

    with TestClient(app) as client:
        assert client.get("/api/recommendations/profile/no_such_user").status_code == 404
        assert (
            client.post(
                "/api/recommendations",
                json={"profile_id": "owner_b", "request_id": "trip_a_only"},
            ).status_code
            == 403
        )

    # Contract parity verification against frontend/src/types/trip.ts
    repo_root = Path(__file__).resolve().parents[2]
    ts_source = (repo_root / "frontend" / "src" / "types" / "trip.ts").read_text(encoding="utf-8")

    model_to_ts = {
        ScoreFactor: "ScoreFactor",
        RecommendationSufficiency: "RecommendationSufficiency",
        EffectiveRecommendationContext: "EffectiveRecommendationContext",
        DestinationRecommendation: "DestinationRecommendation",
        ActivityRecommendation: "ActivityRecommendation",
        AccommodationRecommendation: "AccommodationRecommendation",
        StyleBudgetSuitability: "StyleBudgetSuitability",
        RecommendationResponse: "RecommendationResponse",
    }
    for model_cls, ts_name in model_to_ts.items():
        match = re.search(rf"export interface {ts_name}\s*\{{(.*?)\n\}}", ts_source, re.DOTALL)
        assert match is not None, f"Missing TypeScript interface {ts_name}"
        ts_fields = set(re.findall(r"^\s*([A-Za-z0-9_]+)\??:", match.group(1), re.MULTILINE))
        py_fields = set(model_cls.model_fields.keys())
        missing = py_fields - ts_fields
        assert not missing, f"Fields missing in TypeScript interface {ts_name}: {missing}"


def test_destination_only_query_for_custom_unlisted_destination(rec_env):
    profile_store, trip_store = rec_env
    service = PersonalizedRecommendationService(
        profile_store=profile_store,
        trip_store=trip_store,
        provider_registry=_build_geoapify_registry(api_key=None),
    )
    app.dependency_overrides[rec_routes.get_recommendation_service] = lambda: service

    with TestClient(app) as client:
        res = client.post("/api/recommendations", json={"destination": "Aizawl Sanctuary"})
    assert res.status_code == 200
    body = res.json()
    assert body["active_destination"] == "Aizawl Sanctuary"
    assert body["status"] == "partial"
    assert len(body["destinations"]) == 1
    assert body["destinations"][0]["destination"] == "Aizawl Sanctuary"
    assert "Current Selection" in body["destinations"][0]["suitability_tags"]

