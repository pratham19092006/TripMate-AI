import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import re
from typing import Any, Callable, Dict

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.routes import profiles as profiles_routes
from app.api.routes import trips as trips_routes
from app.core.config import DEFAULT_GEMINI_BASE_URL, DEFAULT_GEMINI_MODEL_ID
from app.main import app
from app.schemas.profile import (
    AccommodationPreferences,
    BudgetRange,
    TravelProfileResponse,
    TravelStyle,
    TripPace,
    UserTravelProfile,
)
from app.schemas.trip import CurrencyCode, TransportPreference, TravelPreference
from app.services.clarification_store import InMemoryClarificationSessionStore
from app.services.llm import (
    ClarificationService,
    GeminiLLMAdapter,
    LLMGateway,
    LLMProviderConfig,
)
from app.services.profile_store import InMemoryTravelProfileStore, get_travel_profile_store


class _MutableClock:
    def __init__(self, initial: datetime | None = None) -> None:
        self.current = initial or datetime(2026, 12, 7, 15, 0, 0, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self.current

    def advance(self, **kwargs: Any) -> datetime:
        self.current = self.current + timedelta(**kwargs)
        return self.current


@pytest.fixture
def isolated_profile_env():
    app.dependency_overrides.clear()
    clock = _MutableClock()
    profile_store = InMemoryTravelProfileStore(now_fn=clock.now)
    clarification_store = InMemoryClarificationSessionStore(ttl_seconds=600.0, now_fn=clock.now)

    app.dependency_overrides[profiles_routes.get_profile_store_dep] = lambda: profile_store
    app.dependency_overrides[trips_routes.get_profile_store_dep] = lambda: profile_store
    app.dependency_overrides[trips_routes.get_clarification_store_dep] = lambda: clarification_store

    with TestClient(app) as client:
        yield client, profile_store, clarification_store, clock

    app.dependency_overrides.clear()
    profile_store.clear()
    clarification_store.clear()
    get_travel_profile_store().clear()


def _field(
    status: str,
    value: Any = None,
    *,
    raw_text: str | None = None,
    notes: str | None = None,
) -> Dict[str, Any]:
    return {
        "status": status,
        "value": value,
        "raw_text": raw_text,
        "confidence": 0.95 if status == "extracted" else None,
        "notes": notes,
    }


def _mock_gemini_response(payload: Any) -> httpx.Response:
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    return httpx.Response(
        200,
        json={
            "candidates": [
                {
                    "content": {
                        "parts": [{"text": raw}],
                    }
                }
            ]
        },
    )


def test_1_create_empty_profile_does_not_invent_preferences(isolated_profile_env):
    client, _, _, _ = isolated_profile_env

    resp = client.post("/api/profiles", json={})
    assert resp.status_code == 201
    body = resp.json()

    assert body["has_saved_preferences"] is False
    profile = body["profile"]
    assert profile["profile_id"].startswith("prof_")
    assert profile["display_name"] is None
    assert profile["preferred_travel_types"] == []
    assert profile["preferred_destinations"] == []
    assert profile["budget_range"] is None
    assert profile["preferred_currency"] is None
    assert profile["preferred_transport_modes"] == []
    assert profile["accommodation_preferences"] == {
        "preferred_types": [],
        "preferred_amenities": [],
        "include_hotel_recommendations": None,
        "notes": None,
    }
    assert profile["interests_and_activities"] == []
    assert profile["dietary_preferences"] == []
    assert profile["accessibility_preferences"] == []
    assert profile["preferred_trip_pace"] is None
    assert profile["travel_style"] is None
    assert profile["version"] == 1


def test_2_create_retrieve_and_duplicate_profile_id_conflict(isolated_profile_env):
    client, _, _, _ = isolated_profile_env

    payload = {
        "profile_id": "traveler_meera",
        "display_name": "Meera Nair",
        "preferred_travel_types": ["beaches", "Local Food"],
        "preferred_destinations": ["Goa", "Gokarna", "goa"],
        "budget_range": {"min_amount": 15000, "max_amount": 45000},
        "preferred_currency": "inr",
        "preferred_transport_modes": ["TRAIN", "flight"],
        "accommodation_preferences": {
            "preferred_types": ["Boutique Hotel"],
            "preferred_amenities": ["Breakfast included", "Wi-Fi"],
            "include_hotel_recommendations": True,
            "notes": "Prefer quiet streets",
        },
        "interests_and_activities": ["Seafood", "Sunset walks"],
        "dietary_preferences": ["Pescatarian"],
        "accessibility_preferences": ["Ground floor room"],
        "preferred_trip_pace": "relaxed",
        "travel_style": "mid-range",
    }

    create_resp = client.post("/api/profiles", json=payload)
    assert create_resp.status_code == 201
    created = create_resp.json()
    assert created["has_saved_preferences"] is True
    assert created["profile"]["preferred_travel_types"] == ["Beaches", "Local Food"]
    assert created["profile"]["preferred_destinations"] == ["Goa", "Gokarna"]
    assert created["profile"]["preferred_currency"] == "INR"
    assert created["profile"]["preferred_transport_modes"] == ["train", "flight"]
    assert created["profile"]["travel_style"] == "mid_range"

    get_resp = client.get("/api/profiles/traveler_meera")
    assert get_resp.status_code == 200
    assert get_resp.json()["profile"] == created["profile"]

    dup_resp = client.post("/api/profiles", json={"profile_id": "traveler_meera"})
    assert dup_resp.status_code == 409
    assert "already exists" in dup_resp.json()["message"]

    missing_resp = client.get("/api/profiles/nonexistent_user")
    assert missing_resp.status_code == 404


def test_3_partial_patch_preserves_untouched_fields_and_increments_version(isolated_profile_env):
    client, _, _, clock = isolated_profile_env

    client.post(
        "/api/profiles",
        json={
            "profile_id": "traveler_kabir",
            "display_name": "Kabir",
            "preferred_travel_types": ["Adventure", "Nature & Wildlife"],
            "preferred_destinations": ["Leh"],
            "budget_range": {"min_amount": 20000, "max_amount": 60000},
            "preferred_currency": "INR",
            "preferred_transport_modes": ["flight"],
            "accommodation_preferences": {
                "preferred_types": ["Homestay"],
                "preferred_amenities": ["Heated rooms"],
                "include_hotel_recommendations": True,
                "notes": "Mountain view if available",
            },
            "dietary_preferences": ["Vegetarian"],
            "preferred_trip_pace": "balanced",
            "travel_style": "backpacking",
        },
    )

    clock.advance(minutes=15)
    patch_resp = client.patch(
        "/api/profiles/traveler_kabir",
        json={
            "preferred_destinations": ["Leh", "Spiti Valley"],
            "budget_range": {"max_amount": 75000},
            "accommodation_preferences": {"notes": "Near town center"},
        },
    )
    assert patch_resp.status_code == 200
    updated = patch_resp.json()["profile"]

    # Updated fields
    assert updated["preferred_destinations"] == ["Leh", "Spiti Valley"]
    assert updated["budget_range"] == {"min_amount": 20000.0, "max_amount": 75000.0}
    assert updated["accommodation_preferences"]["notes"] == "Near town center"
    assert updated["version"] == 2
    assert updated["updated_at"] != updated["created_at"]

    # Untouched fields preserved intact
    assert updated["display_name"] == "Kabir"
    assert updated["preferred_travel_types"] == ["Adventure", "Nature & Wildlife"]
    assert updated["preferred_currency"] == "INR"
    assert updated["preferred_transport_modes"] == ["flight"]
    assert updated["accommodation_preferences"]["preferred_types"] == ["Homestay"]
    assert updated["accommodation_preferences"]["preferred_amenities"] == ["Heated rooms"]
    assert updated["accommodation_preferences"]["include_hotel_recommendations"] is True
    assert updated["dietary_preferences"] == ["Vegetarian"]
    assert updated["preferred_trip_pace"] == "balanced"
    assert updated["travel_style"] == "backpacking"


def test_4_validation_rejects_invalid_updates_without_mutating_store(isolated_profile_env):
    client, store, _, _ = isolated_profile_env

    client.post(
        "/api/profiles",
        json={
            "profile_id": "traveler_valid",
            "budget_range": {"min_amount": 25000, "max_amount": 50000},
            "preferred_currency": "USD",
        },
    )

    # Merged budget_range invariant violation (new max 10000 < existing min 25000)
    bad_patch = client.patch(
        "/api/profiles/traveler_valid",
        json={"budget_range": {"max_amount": 10000}},
    )
    assert bad_patch.status_code == 422
    assert "Maximum budget" in bad_patch.json()["message"]

    # Empty patch rejected
    empty_patch = client.patch("/api/profiles/traveler_valid", json={})
    assert empty_patch.status_code == 422

    # Invalid ID rejected
    bad_id = client.get("/api/profiles/invalid id!!")
    assert bad_id.status_code == 422

    # Verify stored profile was NOT mutated
    persisted = store.get("traveler_valid")
    assert persisted is not None
    assert persisted.version == 1
    assert persisted.budget_range == BudgetRange(min_amount=25000.0, max_amount=50000.0)


def test_5_repository_deep_copy_isolation_and_delete(isolated_profile_env):
    client, store, _, _ = isolated_profile_env

    res = client.post(
        "/api/profiles",
        json={
            "profile_id": "repo_check",
            "preferred_destinations": ["Kyoto"],
        },
    )
    assert res.status_code == 201

    fetched = store.get("repo_check")
    assert fetched is not None
    fetched.preferred_destinations.append("Mutated Outside Store")

    fresh = store.get("repo_check")
    assert fresh is not None
    assert fresh.preferred_destinations == ["Kyoto"]

    del_resp = client.delete("/api/profiles/repo_check")
    assert del_resp.status_code == 200
    assert del_resp.json()["deleted"] is True

    assert client.get("/api/profiles/repo_check").status_code == 404


def test_6_profile_metadata_options_endpoint(isolated_profile_env):
    client, _, _, _ = isolated_profile_env

    resp = client.get("/api/profiles/metadata/options")
    assert resp.status_code == 200
    data = resp.json()
    assert data["currencies"] == [c.value for c in CurrencyCode]
    assert data["travel_preferences"] == [p.value for p in TravelPreference]
    assert [item["value"] for item in data["trip_paces"]] == [p.value for p in TripPace]
    assert [item["value"] for item in data["travel_styles"]] == [s.value for s in TravelStyle]


def test_7_intent_preview_applies_optional_profile_and_prioritizes_explicit_request(
    isolated_profile_env,
):
    client, _, _, _ = isolated_profile_env

    client.post(
        "/api/profiles",
        json={
            "profile_id": "pref_holder",
            "preferred_travel_types": ["Beaches", "Local Food"],
            "preferred_currency": "USD",
            "preferred_transport_modes": ["train"],
            "accommodation_preferences": {
                "preferred_types": ["Boutique Hotel"],
                "include_hotel_recommendations": False,
            },
            "interests_and_activities": ["Local markets", "Beachfront cafes"],
            "dietary_preferences": ["Vegetarian"],
            "accessibility_preferences": ["Step-free access"],
            "preferred_trip_pace": "relaxed",
            "travel_style": "mid_range",
        },
    )

    dep = (date.today() + timedelta(days=20)).isoformat()
    ret = (date.today() + timedelta(days=23)).isoformat()

    # Case A: current request leaves currency, transport, preferences, hotels unspecified -> profile fills them
    preview_a = client.post(
        "/api/trips/intent/preview",
        json={
            "profile_id": "pref_holder",
            "intent": {
                "source": _field("extracted", "Mumbai"),
                "destination": _field("extracted", "Goa"),
                "departure_date": _field("extracted", dep),
                "return_date": _field("extracted", ret),
                "trip_duration_days": _field("missing"),
                "travelers": _field("extracted", 2),
                "total_budget": _field("extracted", 1200),
                "currency": _field("unspecified"),
                "transport_preference": _field("unspecified"),
                "include_hotel_recommendations": _field("unspecified"),
                "travel_preferences": _field("unspecified"),
                "interests_and_activities": _field("unspecified"),
                "accommodation_preferences": _field("unspecified"),
                "constraints": _field("unspecified"),
            },
        },
    )
    assert preview_a.status_code == 200
    body_a = preview_a.json()
    assert body_a["ready"] is True
    assert body_a["travel_request"]["currency"] == "USD"
    assert body_a["travel_request"]["transport_preference"] == "train"
    assert body_a["travel_request"]["travel_preferences"] == ["Beaches", "Local Food"]
    assert body_a["travel_request"]["include_hotel_recommendations"] is False
    assert body_a["preserved_context"]["profile_id"] == "pref_holder"
    assert set(body_a["preserved_context"]["profile_applied_fields"]) == {
        "currency",
        "transport_preference",
        "travel_preferences",
        "include_hotel_recommendations",
        "interests_and_activities",
        "accommodation_preferences",
    }
    assert body_a["preserved_context"]["dietary_preferences"] == ["Vegetarian"]
    assert body_a["preserved_context"]["accessibility_preferences"] == ["Step-free access"]
    assert body_a["preserved_context"]["preferred_trip_pace"] == "relaxed"
    assert body_a["preserved_context"]["travel_style"] == "mid_range"

    # Case B: current request explicitly specifies EUR, flight, Adventure, hotels=True -> overrides profile
    preview_b = client.post(
        "/api/trips/intent/preview",
        json={
            "profile_id": "pref_holder",
            "intent": {
                "source": _field("extracted", "Mumbai"),
                "destination": _field("extracted", "Goa"),
                "departure_date": _field("extracted", dep),
                "return_date": _field("extracted", ret),
                "trip_duration_days": _field("missing"),
                "travelers": _field("extracted", 2),
                "total_budget": _field("extracted", 45000),
                "currency": _field("extracted", "EUR"),
                "transport_preference": _field("extracted", "flight"),
                "include_hotel_recommendations": _field("extracted", True),
                "travel_preferences": _field("extracted", ["Adventure"]),
                "interests_and_activities": _field("extracted", ["Scuba diving"]),
                "accommodation_preferences": _field("unspecified"),
                "constraints": _field("unspecified"),
            },
        },
    )
    assert preview_b.status_code == 200
    body_b = preview_b.json()
    assert body_b["ready"] is True
    assert body_b["travel_request"]["currency"] == "EUR"
    assert body_b["travel_request"]["transport_preference"] == "flight"
    assert body_b["travel_request"]["travel_preferences"] == ["Adventure"]
    assert body_b["travel_request"]["include_hotel_recommendations"] is True
    assert body_b["preserved_context"]["interests_and_activities"] == ["Scuba diving"]
    assert body_b["preserved_context"]["profile_applied_fields"] == ["accommodation_preferences"]

    # Case C: unresolved transport mention in current request must NOT be silently overwritten
    preview_c = client.post(
        "/api/trips/intent/preview",
        json={
            "profile_id": "pref_holder",
            "intent": {
                "source": _field("extracted", "Mumbai"),
                "destination": _field("extracted", "Goa"),
                "departure_date": _field("extracted", dep),
                "return_date": _field("extracted", ret),
                "trip_duration_days": _field("missing"),
                "travelers": _field("extracted", 2),
                "total_budget": _field("extracted", 1200),
                "currency": _field("unspecified"),
                "transport_preference": _field(
                    "unresolved", raw_text="fastest way", notes="Ambiguous transport"
                ),
                "include_hotel_recommendations": _field("unspecified"),
                "travel_preferences": _field("unspecified"),
                "interests_and_activities": _field("unspecified"),
                "accommodation_preferences": _field("unspecified"),
                "constraints": _field("unspecified"),
            },
        },
    )
    assert preview_c.status_code == 200
    body_c = preview_c.json()
    assert "transport_preference" in body_c["unresolved_fields"]
    assert "transport_preference" not in body_c["preserved_context"]["profile_applied_fields"]

    # Case D: missing profile_id returns 404
    missing_prof = client.post(
        "/api/trips/intent/preview",
        json={
            "profile_id": "unknown_profile",
            "intent": {
                "source": _field("extracted", "Mumbai"),
                "destination": _field("extracted", "Goa"),
                "departure_date": _field("extracted", dep),
                "return_date": _field("extracted", ret),
                "trip_duration_days": _field("missing"),
                "travelers": _field("extracted", 2),
                "total_budget": _field("extracted", 1200),
            },
        },
    )
    assert missing_prof.status_code == 404


def test_8_clarification_session_with_profile_and_explicit_followup_override(
    isolated_profile_env,
):
    client, profile_store, clarification_store, _ = isolated_profile_env

    client.post(
        "/api/profiles",
        json={
            "profile_id": "clarify_user",
            "preferred_currency": "USD",
            "preferred_travel_types": ["Beaches"],
            "dietary_preferences": ["Vegan"],
            "preferred_trip_pace": "relaxed",
        },
    )

    dep = (date.today() + timedelta(days=25)).isoformat()
    ret = (date.today() + timedelta(days=28)).isoformat()
    calls = {"count": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            return _mock_gemini_response(
                {
                    "source": _field("extracted", "Delhi"),
                    "destination": _field("extracted", "Goa"),
                    "departure_date": _field("extracted", dep),
                    "return_date": _field("extracted", ret),
                    "trip_duration_days": _field("missing"),
                    "travelers": _field("extracted", 2),
                    "total_budget": _field("missing"),
                    "currency": _field("unspecified"),
                    "transport_preference": _field("unspecified"),
                    "include_hotel_recommendations": _field("unspecified"),
                    "travel_preferences": _field("unspecified"),
                    "interests_and_activities": _field("unspecified"),
                    "accommodation_preferences": _field("unspecified"),
                    "constraints": _field("unspecified"),
                }
            )
        return _mock_gemini_response(
            {
                "total_budget": _field("extracted", 2500),
                "currency": _field("extracted", "EUR"),
                "travel_preferences": _field("extracted", ["Heritage & Culture"]),
            }
        )

    adapter = GeminiLLMAdapter(
        LLMProviderConfig(
            provider_id="gemini",
            api_key="gem_test_profile",
            base_url=DEFAULT_GEMINI_BASE_URL,
            model_id=DEFAULT_GEMINI_MODEL_ID,
            timeout_seconds=15.0,
        ),
        transport=httpx.MockTransport(handler),
    )
    service = ClarificationService(
        gateway=LLMGateway(adapters=[adapter]),
        session_store=clarification_store,
        profile_store=profile_store,
    )
    app.dependency_overrides[trips_routes.get_clarification_service] = lambda: service

    start_resp = client.post(
        "/api/trips/clarification",
        json={
            "query": f"Plan a trip from Delhi to Goa for 2 travelers from {dep} to {ret}.",
            "profile_id": "clarify_user",
        },
    )
    assert start_resp.status_code == 201
    start_data = start_resp.json()
    assert start_data["profile_id"] == "clarify_user"
    # Profile defaults populated missing travel_preferences and currency; optional total_budget stays None
    assert start_data["accumulated_intent"]["travel_preferences"]["value"] == ["Beaches"]
    assert start_data["accumulated_intent"]["currency"]["value"] == "USD"
    assert start_data["ready"] is True
    assert start_data["missing_required_fields"] == []
    assert start_data["travel_request"]["total_budget"] is None
    assert start_data["preserved_context"]["dietary_preferences"] == ["Vegan"]

    # User provides budget AND explicitly overrides currency & travel_preferences
    reply_resp = client.post(
        f"/api/trips/clarification/{start_data['session_id']}/reply",
        json={"answer": "Budget is 2500 EUR and switch to Heritage & Culture."},
    )
    assert reply_resp.status_code == 200
    reply_data = reply_resp.json()
    assert reply_data["ready"] is True
    assert reply_data["travel_request"]["total_budget"] == 2500.0
    assert reply_data["travel_request"]["currency"] == "EUR"
    assert reply_data["travel_request"]["travel_preferences"] == ["Heritage & Culture"]
    assert reply_data["preserved_context"]["dietary_preferences"] == ["Vegan"]


def test_9_profile_backend_to_typescript_contract_parity():
    repo_root = Path(__file__).resolve().parents[2]
    ts_path = repo_root / "frontend" / "src" / "types" / "trip.ts"
    ts_source = ts_path.read_text(encoding="utf-8")

    model_to_interface = {
        UserTravelProfile: "UserTravelProfile",
        BudgetRange: "BudgetRange",
        AccommodationPreferences: "AccommodationPreferences",
        TravelProfileResponse: "TravelProfileResponse",
    }
    for model_cls, ts_name in model_to_interface.items():
        pattern = re.compile(rf"export interface {ts_name}\s*\{{(.*?)\n\}}", re.DOTALL)
        match = pattern.search(ts_source)
        assert match is not None, f"Missing TypeScript interface {ts_name}"
        ts_fields = set(re.findall(r"^\s*([A-Za-z0-9_]+)\??:", match.group(1), re.MULTILINE))
        py_fields = set(model_cls.model_fields.keys())
        missing = py_fields - ts_fields
        assert not missing, f"Fields missing in TypeScript interface {ts_name}: {missing}"
