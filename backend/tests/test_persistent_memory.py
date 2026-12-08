import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agents.base import BaseAgent
from app.agents.registry import AgentRegistry
from app.api.routes import profiles as profiles_routes
from app.api.routes import trips as trips_routes
from app.core.config import DEFAULT_GEMINI_BASE_URL, DEFAULT_GEMINI_MODEL_ID
from app.graph import FINAL_RESPONSE_NODE_ID, OPERATIONAL_AGENT_NODE_IDS
from app.main import app
from app.services.clarification_store import SQLiteClarificationSessionStore
from app.services.db import (
    CURRENT_SCHEMA_VERSION,
    DatabasePersistenceError,
    SQLiteDatabase,
)
from app.services.llm import (
    ClarificationService,
    GeminiLLMAdapter,
    LLMGateway,
    LLMProviderConfig,
)
from app.services.profile_store import SQLiteTravelProfileStore
from app.services.trip_store import SQLiteTripStore


class _MutableClock:
    def __init__(self, initial: datetime | None = None) -> None:
        self.current = initial or datetime(2026, 12, 7, 16, 0, 0, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self.current

    def advance(self, **kwargs: Any) -> datetime:
        self.current = self.current + timedelta(**kwargs)
        return self.current


class _DeterministicTestAgent(BaseAgent):
    def __init__(self, agent_id: str, state_updates_fn=None) -> None:
        self.agent_id = agent_id
        self.display_name = f"Stub {agent_id}"
        self.description = f"Deterministic test stub for {agent_id}"
        self.implemented = True
        self._state_updates_fn = state_updates_fn

    async def _run(self, state: Dict[str, Any]) -> Dict[str, Any]:
        return self._state_updates_fn(state) if self._state_updates_fn else {}


def _build_stub_registry() -> AgentRegistry:
    registry = AgentRegistry()

    def _flight_updates(state: Dict[str, Any]) -> Dict[str, Any]:
        dep = state["departure_date"]
        return {
            "flight_research": {
                "search_status": "completed",
                "primary_provider": "serpapi",
                "origin_iata": "DEL",
                "destination_iata": "GOI",
                "searched_at": datetime.now(timezone.utc).isoformat(),
                "offers": [
                    {
                        "provider_id": "serpapi",
                        "total_price": 9500.0,
                        "currency": state["currency"],
                        "segments": [
                            {
                                "carrier": "6E",
                                "flight_number": "6E-512",
                                "origin_iata": "DEL",
                                "destination_iata": "GOI",
                                "departure_time": f"{dep}T09:00:00+05:30",
                                "arrival_time": f"{dep}T11:30:00+05:30",
                                "duration_minutes": 150,
                            }
                        ],
                    }
                ],
            }
        }

    def _hotel_updates(state: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "hotel_research": {
                "search_status": "completed",
                "primary_provider": "geoapify",
                "supports_live_pricing": False,
                "supports_live_availability": False,
                "places": [
                    {
                        "provider_id": "geoapify",
                        "name": f"Harbor Inn {state['destination']}",
                        "category": "hotel",
                        "address": f"Central Avenue, {state['destination']}",
                    }
                ],
            }
        }

    def _activities_updates(state: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "destination_research": {
                "search_status": "completed",
                "primary_provider": "geoapify",
                "places": [
                    {
                        "provider_id": "geoapify",
                        "name": f"{state['destination']} Old Quarter Walk",
                        "category": "sightseeing",
                        "address": state["destination"],
                    }
                ],
            }
        }

    def _itinerary_updates(state: Dict[str, Any]) -> Dict[str, Any]:
        dep = date.fromisoformat(state["departure_date"])
        ret = date.fromisoformat(state["return_date"])
        dur = (ret - dep).days + 1
        return {
            "itinerary_plan": {
                "status": "available",
                "trip_duration_days": dur,
                "days": [
                    {
                        "day_number": 1,
                        "date": state["departure_date"],
                        "title": f"Arrival in {state['destination']}",
                        "activities": [f"Explore {state['destination']}"],
                        "items": [],
                    }
                ],
                "notes": [],
            }
        }

    def _budget_updates(state: Dict[str, Any]) -> Dict[str, Any]:
        raw_budget = state.get("total_budget")
        return {
            "budget_estimate": {
                "status": "available",
                "currency": state["currency"],
                "user_budget": raw_budget,
                "total_estimated": 9500.0,
                "per_person_estimated": 9500.0 / max(int(state["travelers"]), 1),
                "budget_delta": (float(raw_budget) - 9500.0) if raw_budget is not None else None,
                "budget_fit_status": "within_budget" if raw_budget is not None else "no_budget_set",
            }
        }

    def _final_updates(state: Dict[str, Any]) -> Dict[str, Any]:
        dep = date.fromisoformat(state["departure_date"])
        ret = date.fromisoformat(state["return_date"])
        dur = (ret - dep).days + 1
        return {
            "final_response": {
                "request_id": state["request_id"],
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "workflow_status": "completed",
                "validation_status": "valid",
                "is_consistent": True,
                "booking_completed": False,
                "summary_text": f"Trip from {state['source']} to {state['destination']} ({dur} days).",
                "trip_summary": {
                    "request_id": state["request_id"],
                    "source": state["source"],
                    "destination": state["destination"],
                    "departure_date": state["departure_date"],
                    "return_date": state["return_date"],
                    "trip_duration_days": dur,
                    "travelers": state["travelers"],
                    "total_budget": state["total_budget"],
                    "currency": state["currency"],
                    "travel_preferences": state["travel_preferences"],
                    "transport_preference": state["transport_preference"],
                    "include_hotel_recommendations": state["include_hotel_recommendations"],
                    "highlights": [state["destination"]],
                },
                "transport": {
                    "status": "available",
                    "flights_status": "available",
                    "trains_status": "skipped",
                    "buses_status": "skipped",
                    "options": [],
                    "alternatives_count": 1,
                    "notes": [],
                },
                "hotels": {
                    "status": "available",
                    "supports_live_pricing": False,
                    "supports_live_availability": False,
                    "accommodations": [],
                    "total_found": 1,
                    "attribution": None,
                    "notes": [],
                },
                "destination_activities": {
                    "status": "available",
                    "destination": state["destination"],
                    "activities": [],
                    "total_found": 1,
                    "attribution": None,
                    "notes": [],
                },
                "itinerary": {
                    "status": "available",
                    "trip_duration_days": dur,
                    "days": [],
                    "notes": [],
                },
                "budget": {
                    "status": "available",
                    "currency": state["currency"],
                    "user_budget": state.get("total_budget"),
                    "total_estimated": 9500.0,
                    "per_person_estimated": 9500.0,
                    "budget_delta": (
                        (float(state["total_budget"]) - 9500.0)
                        if state.get("total_budget") is not None
                        else None
                    ),
                    "budget_fit_status": (
                        "within_budget" if state.get("total_budget") is not None else "no_budget_set"
                    ),
                    "unconverted_totals": {},
                    "categories": [],
                    "missing_cost_categories": [],
                    "recommendations": [],
                    "notes": [],
                },
                "warnings": [],
                "unavailable_sections": [],
                "provider_sources": [],
                "external_links": [],
            }
        }

    update_map = {
        "flight_research_agent": _flight_updates,
        "hotel_research_agent": _hotel_updates,
        "destination_activities_agent": _activities_updates,
        "itinerary_agent": _itinerary_updates,
        "budget_optimization_agent": _budget_updates,
    }
    for aid in OPERATIONAL_AGENT_NODE_IDS:
        registry.register(_DeterministicTestAgent(aid, update_map.get(aid)))
    registry.register(_DeterministicTestAgent(FINAL_RESPONSE_NODE_ID, _final_updates))
    return registry


def _wire_sqlite_app(
    db: SQLiteDatabase,
    clock: _MutableClock,
    *,
    clarification_service: ClarificationService | None = None,
):
    profile_store = SQLiteTravelProfileStore(db, now_fn=clock.now)
    trip_store = SQLiteTripStore(db)
    clarification_store = SQLiteClarificationSessionStore(
        db, ttl_seconds=600.0, now_fn=clock.now
    )
    stub_registry = _build_stub_registry()

    app.dependency_overrides.clear()
    app.dependency_overrides[profiles_routes.get_profile_store_dep] = lambda: profile_store
    app.dependency_overrides[profiles_routes.get_profile_trip_store_dep] = lambda: trip_store
    app.dependency_overrides[
        profiles_routes.get_profile_clarification_store_dep
    ] = lambda: clarification_store

    app.dependency_overrides[trips_routes.get_profile_store_dep] = lambda: profile_store
    app.dependency_overrides[trips_routes.get_trip_store_dep] = lambda: trip_store
    app.dependency_overrides[trips_routes.get_clarification_store_dep] = lambda: clarification_store
    app.dependency_overrides[trips_routes.get_workflow_registry] = lambda: stub_registry
    if clarification_service is not None:
        app.dependency_overrides[trips_routes.get_clarification_service] = (
            lambda: clarification_service
        )

    return profile_store, trip_store, clarification_store


def _field(status: str, value: Any = None, *, raw_text: str | None = None) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "status": status,
        "value": value,
        "confidence": 0.95 if status == "extracted" else None,
    }
    if raw_text is not None:
        out["raw_text"] = raw_text
    return out


def _mock_gemini_response(payload: Any) -> httpx.Response:
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    return httpx.Response(
        200,
        json={"candidates": [{"content": {"parts": [{"text": raw}]}}]},
    )


def test_1_sqlite_schema_initialization_and_idempotent_migrations(tmp_path: Path):
    db_file = tmp_path / "nested" / "tripmate_migrations.db"
    db = SQLiteDatabase(f"sqlite:///{db_file.as_posix()}")
    assert db.get_schema_version() == CURRENT_SCHEMA_VERSION
    assert db_file.exists()

    # Re-running schema initialization is idempotent and preserves tables/version
    version_after = db.initialize_schema()
    assert version_after == CURRENT_SCHEMA_VERSION
    with db.connection() as conn:
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table';"
            ).fetchall()
        }
    assert {
        "schema_migrations",
        "travel_profiles",
        "trip_records",
        "trip_modification_history",
        "clarification_sessions",
    }.issubset(tables)
    db.close()


def test_2_restart_persistence_version_lineage_and_clarification_continuity(tmp_path: Path):
    db_path = tmp_path / "restart_memory.db"
    db_url = f"sqlite:///{db_path.as_posix()}"
    clock = _MutableClock()

    dep = (date.today() + timedelta(days=30)).isoformat()
    ret = (date.today() + timedelta(days=32)).isoformat()
    ret_v2 = (date.today() + timedelta(days=34)).isoformat()

    llm_calls = {"n": 0}

    def llm_handler(_req: httpx.Request) -> httpx.Response:
        llm_calls["n"] += 1
        if llm_calls["n"] == 1:
            return _mock_gemini_response(
                {
                    "source": _field("extracted", "Delhi"),
                    "destination": _field("extracted", "Jaipur"),
                    "departure_date": _field("extracted", dep),
                    "return_date": _field("extracted", ret),
                    "trip_duration_days": _field("missing"),
                    "travelers": _field("extracted", 2),
                    "total_budget": _field("unresolved", None, raw_text="reasonable budget"),
                    "currency": _field("extracted", "INR"),
                    "transport_preference": _field("extracted", "train"),
                    "include_hotel_recommendations": _field("extracted", True),
                    "travel_preferences": _field("extracted", ["Heritage & Culture"]),
                    "interests_and_activities": _field("unspecified"),
                    "accommodation_preferences": _field("unspecified"),
                    "constraints": _field("unspecified"),
                }
            )
        return _mock_gemini_response({"total_budget": _field("extracted", 42000)})

    def _make_clarify_service(db_inst: SQLiteDatabase) -> ClarificationService:
        adapter = GeminiLLMAdapter(
            LLMProviderConfig(
                provider_id="gemini",
                api_key="SUPER_SECRET_GEMINI_KEY_NEVER_STORE",
                base_url=DEFAULT_GEMINI_BASE_URL,
                model_id=DEFAULT_GEMINI_MODEL_ID,
                timeout_seconds=15.0,
            ),
            transport=httpx.MockTransport(llm_handler),
        )
        return ClarificationService(
            gateway=LLMGateway(adapters=[adapter]),
            session_store=SQLiteClarificationSessionStore(
                db_inst, ttl_seconds=600.0, now_fn=clock.now
            ),
            profile_store=SQLiteTravelProfileStore(db_inst, now_fn=clock.now),
        )

    # --- Simulated App Boot #1 ---
    db1 = SQLiteDatabase(db_url, now_fn=clock.now)
    _wire_sqlite_app(db1, clock, clarification_service=_make_clarify_service(db1))

    with TestClient(app) as client1:
        assert (
            client1.post(
                "/api/profiles",
                json={
                    "profile_id": "alice_persisted",
                    "display_name": "Alice",
                    "preferred_currency": "INR",
                    "preferred_travel_types": ["Beaches", "Heritage & Culture"],
                },
            ).status_code
            == 201
        )
        assert (
            client1.post(
                "/api/profiles",
                json={"profile_id": "bob_other", "display_name": "Bob"},
            ).status_code
            == 201
        )

        # Create v1 trip under Alice
        plan_resp = client1.post(
            "/api/trips/plan?profile_id=alice_persisted",
            json={
                "source": "Delhi (DEL)",
                "destination": "Goa (GOI)",
                "departure_date": dep,
                "return_date": ret,
                "travelers": 2,
                "total_budget": 35000,
                "currency": "INR",
                "travel_preferences": ["Beaches"],
                "transport_preference": "flight",
                "include_hotel_recommendations": True,
            },
        )
        assert plan_resp.status_code == 201
        v1_data = plan_resp.json()
        v1_id = v1_data["request_id"]
        assert v1_data["profile_id"] == "alice_persisted"

        # Modify v1 -> v2 (confirmed structured modification preserving original v1)
        clock.advance(minutes=5)
        mod_resp = client1.post(
            f"/api/trips/{v1_id}/modify?profile_id=alice_persisted",
            json={
                "confirmed": True,
                "message": "Extend return date by 2 days and increase budget to 55000",
                "modified_request": {
                    "source": "Delhi (DEL)",
                    "destination": "Goa (GOI)",
                    "departure_date": dep,
                    "return_date": ret_v2,
                    "travelers": 2,
                    "total_budget": 55000,
                    "currency": "INR",
                    "travel_preferences": ["Beaches"],
                    "transport_preference": "flight",
                    "include_hotel_recommendations": True,
                },
            },
        )
        assert mod_resp.status_code == 200
        v2_id = mod_resp.json()["resulting_request_id"]
        assert mod_resp.json()["version"] == 2

        # Start clarification session under Alice (incomplete: missing budget)
        clar_resp = client1.post(
            "/api/trips/clarification",
            json={
                "query": f"Plan a train trip from Delhi to Jaipur {dep} to {ret} for 2 people.",
                "profile_id": "alice_persisted",
            },
        )
        assert clar_resp.status_code == 201
        session_id = clar_resp.json()["session_id"]

    app.dependency_overrides.clear()
    db1.close()

    # --- Simulated Full Application Restart (Boot #2 against SAME SQLite file) ---
    db2 = SQLiteDatabase(db_url, now_fn=clock.now)
    _wire_sqlite_app(db2, clock, clarification_service=_make_clarify_service(db2))

    with TestClient(app) as client2:
        # Profile persists across restart
        prof_get = client2.get("/api/profiles/alice_persisted")
        assert prof_get.status_code == 200
        assert prof_get.json()["profile"]["display_name"] == "Alice"

        # Saved trips list shows Alice's latest version + version count
        hist_list = client2.get("/api/profiles/alice_persisted/trips")
        assert hist_list.status_code == 200
        trips_data = hist_list.json()
        assert trips_data["total_count"] == 1
        card = trips_data["trips"][0]
        assert card["request_id"] == v2_id
        assert card["original_request_id"] == v1_id
        assert card["version"] == 2
        assert card["versions_count"] == 2
        assert card["has_modifications"] is True
        assert card["return_date"] == ret_v2

        # Retrieve complete lineage (v1 untouched original + v2 modified + modification history)
        lineage_resp = client2.get(f"/api/profiles/alice_persisted/trips/{v1_id}")
        assert lineage_resp.status_code == 200
        lineage = lineage_resp.json()
        assert lineage["total_versions"] == 2
        assert [v["request_id"] for v in lineage["versions"]] == [v1_id, v2_id]
        assert lineage["versions"][0]["normalized_request"]["return_date"] == ret
        assert lineage["versions"][1]["normalized_request"]["return_date"] == ret_v2
        assert len(lineage["modification_history"]) == 1
        assert lineage["modification_history"][0]["resulting_request_id"] == v2_id

        # Continue active clarification session cleanly across restart
        clar_list = client2.get("/api/profiles/alice_persisted/clarifications")
        assert clar_list.status_code == 200
        assert clar_list.json()["total_count"] == 1
        assert clar_list.json()["sessions"][0]["session_id"] == session_id
        assert clar_list.json()["sessions"][0]["status"] == "collecting"

        reply_after_restart = client2.post(
            f"/api/trips/clarification/{session_id}/reply?profile_id=alice_persisted",
            json={"answer": "Budget is 42000 INR"},
        )
        assert reply_after_restart.status_code == 200
        assert reply_after_restart.json()["ready"] is True
        assert reply_after_restart.json()["travel_request"]["total_budget"] == 42000.0

    # Verify API credentials were never written into the SQLite file
    raw_db_text = db_path.read_bytes().decode("utf-8", errors="ignore")
    assert "SUPER_SECRET_GEMINI_KEY_NEVER_STORE" not in raw_db_text

    app.dependency_overrides.clear()
    db2.close()


def test_3_expired_clarification_session_cannot_resume_after_restart(tmp_path: Path):
    db_url = f"sqlite:///{(tmp_path / 'expiry.db').as_posix()}"
    clock = _MutableClock()
    dep = (date.today() + timedelta(days=15)).isoformat()

    def handler(_req: httpx.Request) -> httpx.Response:
        return _mock_gemini_response(
            {
                "source": _field("extracted", "Mumbai"),
                "destination": _field("extracted", "Udaipur"),
                "departure_date": _field("extracted", dep),
                "return_date": _field("missing"),
                "trip_duration_days": _field("extracted", 3),
                "travelers": _field("extracted", 2),
                "total_budget": _field("missing"),
                "currency": _field("unspecified"),
                "transport_preference": _field("unspecified"),
                "include_hotel_recommendations": _field("unspecified"),
                "travel_preferences": _field("extracted", ["Heritage & Culture"]),
                "interests_and_activities": _field("unspecified"),
                "accommodation_preferences": _field("unspecified"),
                "constraints": _field("unspecified"),
            }
        )

    def _service(db_inst: SQLiteDatabase) -> ClarificationService:
        adapter = GeminiLLMAdapter(
            LLMProviderConfig(
                provider_id="gemini",
                api_key="gem_key_exp",
                base_url=DEFAULT_GEMINI_BASE_URL,
                model_id=DEFAULT_GEMINI_MODEL_ID,
                timeout_seconds=15.0,
            ),
            transport=httpx.MockTransport(handler),
        )
        return ClarificationService(
            gateway=LLMGateway(adapters=[adapter]),
            session_store=SQLiteClarificationSessionStore(
                db_inst, ttl_seconds=300.0, now_fn=clock.now
            ),
            profile_store=SQLiteTravelProfileStore(db_inst, now_fn=clock.now),
        )

    db1 = SQLiteDatabase(db_url, now_fn=clock.now)
    _wire_sqlite_app(db1, clock, clarification_service=_service(db1))
    with TestClient(app) as client1:
        client1.post("/api/profiles", json={"profile_id": "exp_user"})
        created = client1.post(
            "/api/trips/clarification",
            json={
                "query": f"3-day heritage trip Mumbai to Udaipur on {dep} for 2 people",
                "profile_id": "exp_user",
            },
        )
        assert created.status_code == 201
        sid = created.json()["session_id"]
    app.dependency_overrides.clear()
    db1.close()

    # Advance past 300s TTL and restart
    clock.advance(minutes=10)
    db2 = SQLiteDatabase(db_url, now_fn=clock.now)
    _wire_sqlite_app(db2, clock, clarification_service=_service(db2))
    with TestClient(app) as client2:
        listed = client2.get("/api/profiles/exp_user/clarifications")
        assert listed.status_code == 200
        assert listed.json()["sessions"][0]["status"] == "expired"
        assert listed.json()["sessions"][0]["ready"] is False

        fetched = client2.get(f"/api/trips/clarification/{sid}")
        assert fetched.status_code == 200
        assert fetched.json()["status"] == "expired"

        reply_attempt = client2.post(
            f"/api/trips/clarification/{sid}/reply",
            json={"answer": "Budget is 25000 INR"},
        )
        assert reply_attempt.status_code == 410
        assert reply_attempt.json()["status"] == "expired"

    app.dependency_overrides.clear()
    db2.close()


def test_4_strict_profile_ownership_and_safe_trip_deletion(tmp_path: Path):
    db_url = f"sqlite:///{(tmp_path / 'ownership.db').as_posix()}"
    clock = _MutableClock()
    db = SQLiteDatabase(db_url, now_fn=clock.now)

    def _service(db_inst: SQLiteDatabase) -> ClarificationService:
        adapter = GeminiLLMAdapter(
            LLMProviderConfig(
                provider_id="gemini",
                api_key="gem_own_test",
                base_url=DEFAULT_GEMINI_BASE_URL,
                model_id=DEFAULT_GEMINI_MODEL_ID,
                timeout_seconds=15.0,
            ),
            transport=httpx.MockTransport(
                lambda _req: _mock_gemini_response(
                    {
                        "source": _field("extracted", "Pune"),
                        "destination": _field("extracted", "Coorg"),
                        "departure_date": _field("missing"),
                        "return_date": _field("missing"),
                        "trip_duration_days": _field("missing"),
                        "travelers": _field("missing"),
                        "total_budget": _field("unresolved", None, raw_text="reasonable budget"),
                        "currency": _field("unspecified"),
                        "transport_preference": _field("unspecified"),
                        "include_hotel_recommendations": _field("unspecified"),
                        "travel_preferences": _field("extracted", ["Nature & Wildlife"]),
                        "interests_and_activities": _field("unspecified"),
                        "accommodation_preferences": _field("unspecified"),
                        "constraints": _field("unspecified"),
                    }
                )
            ),
        )
        return ClarificationService(
            gateway=LLMGateway(adapters=[adapter]),
            session_store=SQLiteClarificationSessionStore(
                db_inst, ttl_seconds=600.0, now_fn=clock.now
            ),
            profile_store=SQLiteTravelProfileStore(db_inst, now_fn=clock.now),
        )

    _wire_sqlite_app(db, clock, clarification_service=_service(db))
    dep = (date.today() + timedelta(days=10)).isoformat()
    ret = (date.today() + timedelta(days=12)).isoformat()
    ret_v2 = (date.today() + timedelta(days=13)).isoformat()

    with TestClient(app) as client:
        client.post("/api/profiles", json={"profile_id": "owner_alice"})
        client.post("/api/profiles", json={"profile_id": "intruder_bob"})

        # Plan Alice v1 & v2
        p1 = client.post(
            "/api/trips/plan?profile_id=owner_alice",
            json={
                "source": "Mumbai (BOM)",
                "destination": "Kochi (COK)",
                "departure_date": dep,
                "return_date": ret,
                "travelers": 2,
                "total_budget": 30000,
                "currency": "INR",
                "travel_preferences": ["Nature & Wildlife"],
                "transport_preference": "flight",
                "include_hotel_recommendations": True,
            },
        ).json()
        v1_id = p1["request_id"]

        m2 = client.post(
            f"/api/trips/{v1_id}/modify?profile_id=owner_alice",
            json={
                "confirmed": True,
                "modified_request": {
                    "source": "Mumbai (BOM)",
                    "destination": "Kochi (COK)",
                    "departure_date": dep,
                    "return_date": ret_v2,
                    "travelers": 2,
                    "total_budget": 36000,
                    "currency": "INR",
                    "travel_preferences": ["Nature & Wildlife"],
                    "transport_preference": "flight",
                    "include_hotel_recommendations": True,
                },
            },
        ).json()
        v2_id = m2["resulting_request_id"]

        alice_clar = client.post(
            "/api/trips/clarification",
            json={"query": "Nature trip from Pune to Coorg", "profile_id": "owner_alice"},
        ).json()
        alice_sid = alice_clar["session_id"]

        # Bob sees ZERO of Alice's trips or sessions
        assert client.get("/api/profiles/intruder_bob/trips").json()["trips"] == []
        assert client.get("/api/profiles/intruder_bob/clarifications").json()["sessions"] == []

        # Cross-profile access attempts return 403 Forbidden
        assert client.get(f"/api/profiles/intruder_bob/trips/{v1_id}").status_code == 403
        assert client.get(f"/api/trips/{v1_id}?profile_id=intruder_bob").status_code == 403
        assert client.get(f"/api/trips/{v1_id}/versions?profile_id=intruder_bob").status_code == 403
        assert client.get(f"/api/trips/clarification/{alice_sid}?profile_id=intruder_bob").status_code == 403
        assert (
            client.post(
                f"/api/trips/clarification/{alice_sid}/reply?profile_id=intruder_bob",
                json={"answer": "3 travelers"},
            ).status_code
            == 403
        )
        assert client.delete(f"/api/profiles/intruder_bob/trips/{v1_id}").status_code == 403
        assert client.delete(f"/api/trips/{v1_id}").status_code == 403
        assert client.delete(f"/api/trips/{v1_id}?profile_id=intruder_bob").status_code == 403

        # Safe single-version delete preserves v1 when deleting v2
        del_v2 = client.delete(f"/api/profiles/owner_alice/trips/{v2_id}")
        assert del_v2.status_code == 200
        assert del_v2.json()["deleted_request_ids"] == [v2_id]
        assert client.get(f"/api/trips/{v2_id}").status_code == 404
        assert client.get(f"/api/trips/{v1_id}").status_code == 200

        # Deleting full lineage removes remaining versions
        del_root = client.delete(f"/api/profiles/owner_alice/trips/{v1_id}?delete_lineage=true")
        assert del_root.status_code == 200
        assert del_root.json()["deleted_request_ids"] == [v1_id]
        assert client.get("/api/profiles/owner_alice/trips").json()["trips"] == []

        # Recreating a deleted profile ID does not inherit prior clarification sessions
        assert client.delete("/api/profiles/owner_alice").status_code == 200
        assert client.post("/api/profiles", json={"profile_id": "owner_alice"}).status_code == 201
        assert client.get("/api/profiles/owner_alice/clarifications").json()["sessions"] == []

    app.dependency_overrides.clear()
    db.close()


def test_5_database_failure_returns_safe_sanitized_503():
    class _BrokenTripStore(SQLiteTripStore):
        def get(self, request_id: str):
            raise DatabasePersistenceError(
                "Database operation failed while accessing persistent storage."
            )

    app.dependency_overrides.clear()
    app.dependency_overrides[trips_routes.get_trip_store_dep] = lambda: _BrokenTripStore()

    with TestClient(app) as client:
        resp = client.get("/api/trips/trip_missing_1")
        assert resp.status_code == 503
        body = resp.json()
        assert "errors" in body and "database" in body["errors"]
        assert "SELECT" not in body["message"]
        assert ".db" not in body["message"]

    app.dependency_overrides.clear()


def test_phase95_sqlite_roundtrip_optional_budget_and_preferences(tmp_path: Path):
    db_url = f"sqlite:///{(tmp_path / 'optional_inputs.db').as_posix()}"
    clock = _MutableClock()
    db = SQLiteDatabase(db_url, now_fn=clock.now)
    _wire_sqlite_app(db, clock)

    dep = (date.today() + timedelta(days=18)).isoformat()
    ret = (date.today() + timedelta(days=20)).isoformat()

    with TestClient(app) as client:
        res = client.post(
            "/api/trips/plan",
            json={
                "source": "Mumbai (BOM)",
                "destination": "Udaipur",
                "departure_date": dep,
                "return_date": ret,
                "travelers": 2,
                "total_budget": None,
                "currency": "INR",
                "travel_preferences": [],
                "transport_preference": "any",
                "include_hotel_recommendations": True,
            },
        )
        assert res.status_code == 201
        tid = res.json()["request_id"]

    # Re-open SQLite DB cleanly to ensure round-trip serialization handles None budget & [] prefs
    db.close()
    db_reloaded = SQLiteDatabase(db_url, now_fn=clock.now)
    _wire_sqlite_app(db_reloaded, clock)
    with TestClient(app) as client2:
        fetched = client2.get(f"/api/trips/{tid}")
        assert fetched.status_code == 200
        body = fetched.json()
        assert body["normalized_request"]["total_budget"] is None
        assert body["normalized_request"]["travel_preferences"] == []

    app.dependency_overrides.clear()
    db_reloaded.close()
