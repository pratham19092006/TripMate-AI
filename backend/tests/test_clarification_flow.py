import json
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.routes import trips as trips_routes
from app.core.config import DEFAULT_GEMINI_BASE_URL, DEFAULT_GEMINI_MODEL_ID
from app.main import app
from app.schemas.trip import CurrencyCode, TravelPlanRequest, TravelPreference
from app.services.clarification_store import InMemoryClarificationSessionStore
from app.services.llm import (
    ClarificationService,
    GeminiLLMAdapter,
    LLMGateway,
    LLMProviderConfig,
)
from app.services.trip_store import get_trip_store


def _field(
    status: str,
    value: Any = None,
    *,
    raw_text: str | None = None,
    notes: str | None = None,
    confidence: float | None = 0.95,
) -> Dict[str, Any]:
    return {
        "status": status,
        "value": value,
        "raw_text": raw_text,
        "confidence": confidence if status == "extracted" else None,
        "notes": notes,
    }


def _mock_qwen_chat_response(content: Any) -> httpx.Response:
    raw = content if isinstance(content, str) else json.dumps(content)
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


class _MutableClock:
    def __init__(self, initial: datetime | None = None) -> None:
        self.current = initial or datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self.current

    def advance(self, **kwargs: Any) -> datetime:
        self.current = self.current + timedelta(**kwargs)
        return self.current


def _build_service(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    store: InMemoryClarificationSessionStore,
    base_url: str = DEFAULT_GEMINI_BASE_URL,
    api_key: str = "gem_clarify_test_key",
    timeout_seconds: float = 15.0,
) -> ClarificationService:
    adapter = GeminiLLMAdapter(
        LLMProviderConfig(
            provider_id="gemini",
            api_key=api_key,
            base_url=base_url,
            model_id=DEFAULT_GEMINI_MODEL_ID,
            timeout_seconds=timeout_seconds,
        ),
        transport=httpx.MockTransport(handler),
    )
    return ClarificationService(gateway=LLMGateway(adapters=[adapter]), session_store=store)


@pytest.fixture
def isolated_env():
    app.dependency_overrides.clear()
    clock = _MutableClock()
    store = InMemoryClarificationSessionStore(ttl_seconds=600.0, now_fn=clock.now)
    get_trip_store().clear()
    with TestClient(app) as client:
        yield client, store, clock
    app.dependency_overrides.clear()
    store.clear()
    get_trip_store().clear()


def _future_date_str(days_ahead: int) -> str:
    return (date.today() + timedelta(days=days_ahead)).isoformat()


def test_1_and_2_initial_session_creation_and_missing_departure_date(isolated_env):
    client, store, _ = isolated_env

    def handler(_request: httpx.Request) -> httpx.Response:
        return _mock_qwen_chat_response(
            {
                "source": _field("extracted", "Delhi"),
                "destination": _field("extracted", "Goa"),
                "departure_date": _field("missing"),
                "return_date": _field("missing"),
                "trip_duration_days": _field("extracted", 5),
                "travelers": _field("extracted", 2),
                "total_budget": _field("extracted", 30000),
                "currency": _field("extracted", "INR"),
                "travel_preferences": _field("extracted", ["Beaches"]),
            }
        )

    service = _build_service(handler, store=store)
    app.dependency_overrides[trips_routes.get_clarification_service] = lambda: service

    res = client.post(
        "/api/trips/clarification",
        json={"query": "Plan a 5-day beach trip from Delhi to Goa for two people under ₹30,000."},
    )

    assert res.status_code == 201
    body = res.json()
    assert body["session_id"].startswith("clarify_")
    assert body["status"] == "collecting"
    assert body["ready"] is False
    assert body["travel_request"] is None
    assert body["missing_required_fields"] == ["departure_date"]
    assert body["current_question"]["target_field"] == "departure_date"
    assert body["current_question"]["reason"] == "missing"
    assert len(body["conversation_history"]) == 2
    assert body["conversation_history"][0]["role"] == "user"
    assert body["conversation_history"][1]["role"] == "assistant"


def test_3_missing_budget_asks_explicitly_without_default(isolated_env):
    client, store, _ = isolated_env
    dep = _future_date_str(25)
    calls = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return _mock_qwen_chat_response(
                {
                    "source": _field("extracted", "Delhi"),
                    "destination": _field("extracted", "Goa"),
                    "departure_date": _field("extracted", dep),
                    "return_date": _field("missing"),
                    "trip_duration_days": _field("extracted", 4),
                    "travelers": _field("extracted", 2),
                    "total_budget": _field("unspecified"),
                    "currency": _field("unspecified"),
                    "travel_preferences": _field("extracted", ["Beaches"]),
                }
            )
        return _mock_qwen_chat_response(
            {
                "source": _field("extracted", "Delhi"),
                "destination": _field("extracted", "Goa"),
                "departure_date": _field("extracted", dep),
                "return_date": _field("missing"),
                "trip_duration_days": _field("extracted", 4),
                "travelers": _field("extracted", 2),
                "total_budget": _field("unresolved", None, raw_text="reasonable budget"),
                "currency": _field("unspecified"),
                "travel_preferences": _field("extracted", ["Beaches"]),
            }
        )

    service = _build_service(handler, store=store)
    app.dependency_overrides[trips_routes.get_clarification_service] = lambda: service

    # Omitted budget is optional -> ready immediately with total_budget=None (never fabricated)
    res_optional = client.post(
        "/api/trips/clarification",
        json={"query": f"Plan a 4-day beach trip from Delhi to Goa departing {dep} for 2 people."},
    )
    assert res_optional.status_code == 201
    opt_body = res_optional.json()
    assert opt_body["status"] == "ready"
    assert opt_body["ready"] is True
    assert opt_body["travel_request"]["total_budget"] is None
    assert opt_body["accumulated_intent"]["total_budget"]["value"] is None

    # Ambiguous budget still triggers focused clarification without inventing a number
    res = client.post(
        "/api/trips/clarification",
        json={"query": f"Plan a 4-day beach trip from Delhi to Goa departing {dep} for 2 people on a reasonable budget."},
    )

    assert res.status_code == 201
    body = res.json()
    assert body["status"] == "collecting"
    assert body["ready"] is False
    assert "total_budget" in body["unresolved_fields"]
    assert body["current_question"]["target_field"] == "total_budget"
    assert "budget" in body["current_question"]["question"].lower()
    assert body["accumulated_intent"]["total_budget"]["value"] is None


def test_4_missing_travel_preferences_asks_explicitly_without_default(isolated_env):
    client, store, _ = isolated_env
    dep = _future_date_str(25)
    calls = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return _mock_qwen_chat_response(
                {
                    "source": _field("extracted", "Delhi"),
                    "destination": _field("extracted", "Goa"),
                    "departure_date": _field("extracted", dep),
                    "return_date": _field("missing"),
                    "trip_duration_days": _field("extracted", 5),
                    "travelers": _field("extracted", 2),
                    "total_budget": _field("extracted", 35000),
                    "currency": _field("extracted", "INR"),
                    "travel_preferences": _field("unspecified"),
                }
            )
        return _mock_qwen_chat_response(
            {
                "source": _field("extracted", "Delhi"),
                "destination": _field("extracted", "Goa"),
                "departure_date": _field("extracted", dep),
                "return_date": _field("missing"),
                "trip_duration_days": _field("extracted", 5),
                "travelers": _field("extracted", 2),
                "total_budget": _field("extracted", 35000),
                "currency": _field("extracted", "INR"),
                "travel_preferences": _field("unresolved", None, raw_text="something fun"),
            }
        )

    service = _build_service(handler, store=store)
    app.dependency_overrides[trips_routes.get_clarification_service] = lambda: service

    # Unspecified preferences -> optional -> ready immediately with []
    res_optional = client.post(
        "/api/trips/clarification",
        json={"query": f"Plan a 5-day trip from Delhi to Goa departing {dep} for 2 people under ₹35,000."},
    )
    assert res_optional.status_code == 201
    opt_body = res_optional.json()
    assert opt_body["status"] == "ready"
    assert opt_body["ready"] is True
    assert opt_body["travel_request"]["travel_preferences"] == []
    assert opt_body["accumulated_intent"]["travel_preferences"]["value"] is None

    # Unresolved preference phrase -> clarifies without inventing categories
    res = client.post(
        "/api/trips/clarification",
        json={"query": f"Plan a 5-day fun trip from Delhi to Goa departing {dep} for 2 people under ₹35,000."},
    )

    assert res.status_code == 201
    body = res.json()
    assert body["status"] == "collecting"
    assert body["ready"] is False
    assert "travel_preferences" in body["unresolved_fields"]
    assert body["current_question"]["target_field"] == "travel_preferences"
    assert body["accumulated_intent"]["travel_preferences"]["value"] is None


def test_5_6_7_and_15_multiturn_updates_preserve_prior_fields_and_complete_request(isolated_env):
    client, store, clock = isolated_env
    dep = _future_date_str(30)
    expected_ret = (date.fromisoformat(dep) + timedelta(days=4)).isoformat()

    call_count = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return _mock_qwen_chat_response(
                {
                    "source": _field("extracted", "Delhi"),
                    "destination": _field("extracted", "Goa"),
                    "departure_date": _field("missing"),
                    "return_date": _field("missing"),
                    "trip_duration_days": _field("extracted", 5),
                    "travelers": _field("extracted", 2),
                    "total_budget": _field("unresolved", None, raw_text="affordable"),
                    "currency": _field("unspecified"),
                    "travel_preferences": _field("unresolved", None, raw_text="something chill"),
                }
            )
        if call_count == 2:
            # Qwen echoes missing on source/other fields; merge MUST preserve previously extracted values!
            return _mock_qwen_chat_response(
                {
                    "source": _field("missing"),
                    "departure_date": _field("extracted", dep),
                }
            )
        if call_count == 3:
            return _mock_qwen_chat_response(
                {
                    "total_budget": _field("extracted", 32000),
                    "currency": _field("extracted", "INR"),
                }
            )
        return _mock_qwen_chat_response(
            {
                "travel_preferences": _field("extracted", ["Beaches", "Local Food"]),
            }
        )

    service = _build_service(handler, store=store)
    app.dependency_overrides[trips_routes.get_clarification_service] = lambda: service

    # Turn 1: initial request -> asks for departure_date
    r1 = client.post(
        "/api/trips/clarification",
        json={"query": "Plan a chill 5-day affordable trip from Delhi to Goa for two people."},
    )
    assert r1.status_code == 201
    b1 = r1.json()
    sid = b1["session_id"]
    assert b1["current_question"]["target_field"] == "departure_date"
    assert set(b1["missing_required_fields"]) == {"departure_date"}
    assert set(b1["unresolved_fields"]) == {"total_budget", "travel_preferences"}

    # Turn 2: answer departure_date -> preserves Delhi/Goa/5 days/2 travelers -> asks total_budget
    clock.advance(seconds=30)
    r2 = client.post(f"/api/trips/clarification/{sid}/reply", json={"answer": dep})
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["status"] == "collecting"
    assert b2["accumulated_intent"]["source"]["value"] == "Delhi"
    assert b2["accumulated_intent"]["destination"]["value"] == "Goa"
    assert b2["accumulated_intent"]["trip_duration_days"]["value"] == 5
    assert b2["accumulated_intent"]["travelers"]["value"] == 2
    assert b2["accumulated_intent"]["departure_date"]["value"] == dep
    assert b2["current_question"]["target_field"] == "total_budget"

    # Turn 3: answer budget -> asks travel_preferences
    clock.advance(seconds=30)
    r3 = client.post(f"/api/trips/clarification/{sid}/reply", json={"answer": "Around 32000 INR"})
    assert r3.status_code == 200
    b3 = r3.json()
    assert b3["status"] == "collecting"
    assert b3["accumulated_intent"]["total_budget"]["value"] == 32000.0
    assert b3["accumulated_intent"]["currency"]["value"] == "INR"
    assert b3["current_question"]["target_field"] == "travel_preferences"

    # Turn 4: answer preferences -> READY with validated TravelPlanRequest
    clock.advance(seconds=30)
    r4 = client.post(
        f"/api/trips/clarification/{sid}/reply",
        json={"answer": "Beaches and local food please"},
    )
    assert r4.status_code == 200
    b4 = r4.json()
    assert b4["status"] == "ready"
    assert b4["ready"] is True
    assert b4["current_question"] is None
    assert b4["missing_required_fields"] == []
    validated = TravelPlanRequest.model_validate(b4["travel_request"])
    assert validated.source == "Delhi"
    assert validated.destination == "Goa"
    assert validated.departure_date.isoformat() == dep
    assert validated.return_date.isoformat() == expected_ret
    assert validated.travelers == 2
    assert validated.total_budget == 32000.0
    assert validated.currency == CurrencyCode.INR
    assert validated.travel_preferences == [TravelPreference.BEACHES, TravelPreference.LOCAL_FOOD]


def test_8_ambiguous_date_response_and_reference_date_followup(isolated_env):
    client, store, _ = isolated_env
    ref = date.today() + timedelta(days=5)
    responses = iter(
        [
            {
                "source": _field("extracted", "Delhi"),
                "destination": _field("extracted", "Jaipur"),
                "departure_date": _field("missing"),
                "return_date": _field("missing"),
                "trip_duration_days": _field("extracted", 3),
                "travelers": _field("extracted", 2),
                "total_budget": _field("extracted", 20000),
                "currency": _field("extracted", "INR"),
                "travel_preferences": _field("extracted", ["Heritage & Culture"]),
            },
            {
                "departure_date": _field(
                    "unresolved",
                    None,
                    raw_text="next month",
                    notes="Requires explicit calendar date.",
                )
            },
            {
                "departure_date": _field(
                    "unresolved",
                    None,
                    raw_text="in 5 days",
                )
            },
        ]
    )

    service = _build_service(lambda _req: _mock_qwen_chat_response(next(responses)), store=store)
    app.dependency_overrides[trips_routes.get_clarification_service] = lambda: service

    start = client.post(
        "/api/trips/clarification",
        json={"query": "Plan a 3-day heritage trip from Delhi to Jaipur for 2 under ₹20,000."},
    )
    sid = start.json()["session_id"]

    # Ambiguous reply -> stays collecting & unresolved
    r_amb = client.post(f"/api/trips/clarification/{sid}/reply", json={"answer": "next month"})
    assert r_amb.status_code == 200
    b_amb = r_amb.json()
    assert b_amb["status"] == "collecting"
    assert b_amb["ready"] is False
    assert "departure_date" in b_amb["unresolved_fields"]
    assert "next month" in b_amb["current_question"]["question"]

    # Unambiguous relative phrase with explicit reference_date -> resolves deterministically -> ready!
    r_res = client.post(
        f"/api/trips/clarification/{sid}/reply",
        json={"answer": "Actually in 5 days", "reference_date": ref.isoformat()},
    )
    assert r_res.status_code == 200
    b_res = r_res.json()
    assert b_res["status"] == "ready"
    assert b_res["ready"] is True
    assert b_res["travel_request"]["departure_date"] == (ref + timedelta(days=5)).isoformat()
    assert b_res["travel_request"]["return_date"] == (ref + timedelta(days=7)).isoformat()


def test_9_contradictory_user_answers_caught_and_kept_collecting(isolated_env):
    client, store, _ = isolated_env
    dep = date.today() + timedelta(days=20)
    bad_ret_span = (dep + timedelta(days=2)).isoformat()  # 3 days vs trip_duration_days=5
    preceding_ret = (dep - timedelta(days=3)).isoformat()

    responses = iter(
        [
            {
                "source": _field("extracted", "Mumbai"),
                "destination": _field("extracted", "Udaipur"),
                "departure_date": _field("extracted", dep.isoformat()),
                "return_date": _field("missing"),
                "trip_duration_days": _field("extracted", 5),
                "travelers": _field("extracted", 2),
                "total_budget": _field("extracted", 40000),
                "currency": _field("extracted", "INR"),
                "travel_preferences": _field("missing"),
            },
            # Contradiction 1: user sets return_date 3 days after departure while 5-day duration is set
            {
                "travel_preferences": _field("extracted", ["Heritage & Culture"]),
                "return_date": _field("extracted", bad_ret_span),
            },
            # Contradiction 2: user sets return_date BEFORE departure_date
            {
                "return_date": _field("extracted", preceding_ret),
            },
        ]
    )

    service = _build_service(lambda _req: _mock_qwen_chat_response(next(responses)), store=store)
    app.dependency_overrides[trips_routes.get_clarification_service] = lambda: service

    start = client.post(
        "/api/trips/clarification",
        json={"query": f"Plan 5-day trip from Mumbai to Udaipur departing {dep.isoformat()} for 2 under ₹40,000."},
    )
    sid = start.json()["session_id"]

    # Span conflict
    c1 = client.post(
        f"/api/trips/clarification/{sid}/reply",
        json={"answer": f"Heritage & Culture, returning on {bad_ret_span}"},
    )
    assert c1.status_code == 200
    b1 = c1.json()
    assert b1["status"] == "collecting"
    assert b1["ready"] is False
    assert b1["travel_request"] is None
    assert "trip_duration_days" in b1["validation_errors"]
    assert b1["current_question"]["reason"] == "conflict"

    # Preceding return date contradiction
    c2 = client.post(
        f"/api/trips/clarification/{sid}/reply",
        json={"answer": f"Return on {preceding_ret}"},
    )
    assert c2.status_code == 200
    b2 = c2.json()
    assert b2["status"] == "collecting"
    assert b2["ready"] is False
    assert "return_date" in b2["validation_errors"]


def test_10_user_explicitly_changes_previous_choice(isolated_env):
    client, store, _ = isolated_env
    dep = _future_date_str(25)

    responses = iter(
        [
            {
                "source": _field("extracted", "Delhi"),
                "destination": _field("extracted", "Goa"),
                "departure_date": _field("extracted", dep),
                "return_date": _field("missing"),
                "trip_duration_days": _field("extracted", 4),
                "travelers": _field("extracted", 2),
                "total_budget": _field("extracted", 30000),
                "currency": _field("extracted", "INR"),
                "travel_preferences": _field("extracted", ["Beaches"]),
            },
            {
                "destination": _field("extracted", "Manali"),
                "total_budget": _field("extracted", 45000),
                "travel_preferences": _field("extracted", ["Nature & Wildlife"]),
            },
        ]
    )

    service = _build_service(lambda _req: _mock_qwen_chat_response(next(responses)), store=store)
    app.dependency_overrides[trips_routes.get_clarification_service] = lambda: service

    start = client.post(
        "/api/trips/clarification",
        json={"query": f"4-day Goa beach trip from Delhi departing {dep} for 2 under ₹30,000."},
    )
    assert start.status_code == 201
    sid = start.json()["session_id"]
    assert start.json()["ready"] is True
    assert start.json()["travel_request"]["destination"] == "Goa"

    changed = client.post(
        f"/api/trips/clarification/{sid}/reply",
        json={"answer": "Actually change destination to Manali for nature & wildlife and increase budget to 45000 INR."},
    )
    assert changed.status_code == 200
    b = changed.json()
    assert b["ready"] is True
    assert b["travel_request"]["destination"] == "Manali"
    assert b["travel_request"]["total_budget"] == 45000.0
    assert b["travel_request"]["travel_preferences"] == ["Nature & Wildlife"]
    # Unchanged fields preserved
    assert b["travel_request"]["source"] == "Delhi"
    assert b["travel_request"]["travelers"] == 2
    assert b["travel_request"]["departure_date"] == dep


def test_11_and_12_session_retrieval_and_unknown_session_404(isolated_env):
    client, store, _ = isolated_env

    def handler(_request: httpx.Request) -> httpx.Response:
        return _mock_qwen_chat_response(
            {
                "source": _field("extracted", "Pune"),
                "destination": _field("extracted", "Coorg"),
                "departure_date": _field("missing"),
            }
        )

    service = _build_service(handler, store=store)
    app.dependency_overrides[trips_routes.get_clarification_service] = lambda: service

    created = client.post(
        "/api/trips/clarification",
        json={"query": "Plan a trip from Pune to Coorg."},
    )
    sid = created.json()["session_id"]

    fetched = client.get(f"/api/trips/clarification/{sid}")
    assert fetched.status_code == 200
    assert fetched.json()["session_id"] == sid
    assert fetched.json()["accumulated_intent"]["destination"]["value"] == "Coorg"

    missing_get = client.get("/api/trips/clarification/clarify_does_not_exist")
    assert missing_get.status_code == 404

    missing_reply = client.post(
        "/api/trips/clarification/clarify_does_not_exist/reply",
        json={"answer": "tomorrow"},
    )
    assert missing_reply.status_code == 404


def test_13_session_expiration(isolated_env):
    client, store, clock = isolated_env

    def handler(_request: httpx.Request) -> httpx.Response:
        return _mock_qwen_chat_response(
            {
                "source": _field("extracted", "Delhi"),
                "destination": _field("extracted", "Leh"),
                "departure_date": _field("missing"),
            }
        )

    service = _build_service(handler, store=store)
    app.dependency_overrides[trips_routes.get_clarification_service] = lambda: service

    created = client.post(
        "/api/trips/clarification",
        json={"query": "Trip from Delhi to Leh."},
    )
    sid = created.json()["session_id"]
    assert created.json()["status"] == "collecting"

    # Advance past configured 600s TTL
    clock.advance(seconds=601)

    expired_get = client.get(f"/api/trips/clarification/{sid}")
    assert expired_get.status_code == 200
    assert expired_get.json()["status"] == "expired"
    assert expired_get.json()["ready"] is False
    assert expired_get.json()["travel_request"] is None
    assert expired_get.json()["current_question"] is None

    expired_reply = client.post(
        f"/api/trips/clarification/{sid}/reply",
        json={"answer": "2027-05-01"},
    )
    assert expired_reply.status_code == 410
    assert expired_reply.json()["status"] == "expired"
    assert "errors" in expired_reply.json()


def test_14_cross_session_isolation_and_trip_store_independence(isolated_env):
    client, store, _ = isolated_env
    responses = iter(
        [
            {"source": _field("extracted", "Delhi"), "destination": _field("extracted", "Goa")},
            {"source": _field("extracted", "Chennai"), "destination": _field("extracted", "Ooty")},
            {"travelers": _field("extracted", 4)},
        ]
    )

    service = _build_service(lambda _req: _mock_qwen_chat_response(next(responses)), store=store)
    app.dependency_overrides[trips_routes.get_clarification_service] = lambda: service

    s1 = client.post("/api/trips/clarification", json={"query": "Delhi to Goa trip."}).json()["session_id"]
    s2 = client.post("/api/trips/clarification", json={"query": "Chennai to Ooty trip."}).json()["session_id"]
    assert s1 != s2

    # Update only s1
    client.post(f"/api/trips/clarification/{s1}/reply", json={"answer": "4 travelers"})

    g1 = client.get(f"/api/trips/clarification/{s1}").json()
    g2 = client.get(f"/api/trips/clarification/{s2}").json()

    assert g1["accumulated_intent"]["destination"]["value"] == "Goa"
    assert g1["accumulated_intent"]["travelers"]["value"] == 4

    # s2 must remain completely untouched
    assert g2["accumulated_intent"]["source"]["value"] == "Chennai"
    assert g2["accumulated_intent"]["destination"]["value"] == "Ooty"
    assert g2["accumulated_intent"]["travelers"]["value"] is None

    # Clarification session IDs are isolated from BaseTripStore
    assert get_trip_store().get(s1) is None
    assert get_trip_store().get(s2) is None


def test_16_clarification_never_triggers_research_graph_or_booking(isolated_env, monkeypatch):
    client, store, _ = isolated_env

    async def forbidden_graph(*_args, **_kwargs):
        raise AssertionError("Clarification endpoints must NOT trigger LangGraph or research!")

    monkeypatch.setattr(trips_routes, "run_parallel_trip_graph", forbidden_graph)
    import app.graph.workflow as workflow_mod

    monkeypatch.setattr(workflow_mod, "run_parallel_trip_graph", forbidden_graph)
    monkeypatch.setattr(workflow_mod, "run_sequential_trip_graph", forbidden_graph)
    monkeypatch.setattr(workflow_mod, "run_initial_trip_graph", forbidden_graph)

    dep = _future_date_str(20)
    responses = iter(
        [
            {
                "source": _field("extracted", "Delhi"),
                "destination": _field("extracted", "Goa"),
                "departure_date": _field("missing"),
                "trip_duration_days": _field("extracted", 4),
                "travelers": _field("extracted", 2),
                "total_budget": _field("extracted", 30000),
                "currency": _field("extracted", "INR"),
                "travel_preferences": _field("extracted", ["Beaches"]),
            },
            {"departure_date": _field("extracted", dep)},
        ]
    )
    service = _build_service(lambda _req: _mock_qwen_chat_response(next(responses)), store=store)
    app.dependency_overrides[trips_routes.get_clarification_service] = lambda: service

    start = client.post(
        "/api/trips/clarification",
        json={"query": "4-day beach trip from Delhi to Goa for 2 under ₹30,000."},
    )
    sid = start.json()["session_id"]
    done = client.post(f"/api/trips/clarification/{sid}/reply", json={"answer": dep})
    assert done.status_code == 200
    assert done.json()["ready"] is True


def test_17_llm_failure_and_malformed_output_handling_preserves_session_and_secrets(
    isolated_env, monkeypatch
):
    client, store, _ = isolated_env
    secret_url = "https://secret-llm-host.internal/v1beta"
    secret_key = "gem-clarification-secret-9999"
    monkeypatch.setenv("GEMINI_BASE_URL", secret_url)
    monkeypatch.setenv("GEMINI_API_KEY", secret_key)

    # 1. Timeout on initial creation -> 504, no secrets leaked, no half-baked session stored
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"Timed out calling {secret_url} with {secret_key}", request=request)

    app.dependency_overrides[trips_routes.get_clarification_service] = lambda: _build_service(
        timeout_handler, store=store, base_url=secret_url, api_key=secret_key, timeout_seconds=10.0
    )
    res_timeout = client.post(
        "/api/trips/clarification",
        json={"query": "Plan a trip from Delhi to Goa."},
    )
    assert res_timeout.status_code == 504
    assert res_timeout.json()["error"]["category"] == "timeout"
    assert secret_url not in res_timeout.text
    assert secret_key not in res_timeout.text

    # 2. Malformed JSON on /reply -> 502, prior session remains intact!
    turn = 0

    def flaky_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal turn
        turn += 1
        if turn == 1:
            return _mock_qwen_chat_response(
                {
                    "source": _field("extracted", "Delhi"),
                    "destination": _field("extracted", "Goa"),
                    "departure_date": _field("missing"),
                }
            )
        return _mock_qwen_chat_response("{not valid json")

    app.dependency_overrides[trips_routes.get_clarification_service] = lambda: _build_service(
        flaky_handler, store=store, base_url=secret_url, api_key=secret_key
    )
    created = client.post("/api/trips/clarification", json={"query": "Plan a trip from Delhi to Goa."})
    assert created.status_code == 201
    sid = created.json()["session_id"]

    bad_reply = client.post(f"/api/trips/clarification/{sid}/reply", json={"answer": "2027-01-10"})
    assert bad_reply.status_code == 502
    assert bad_reply.json()["error"]["category"] == "invalid_json"
    assert secret_url not in bad_reply.text
    assert secret_key not in bad_reply.text

    # Existing session state stayed safe and uncorrupted
    preserved = client.get(f"/api/trips/clarification/{sid}")
    assert preserved.status_code == 200
    assert preserved.json()["status"] == "collecting"
    assert preserved.json()["accumulated_intent"]["destination"]["value"] == "Goa"
    assert len(preserved.json()["conversation_history"]) == 2

