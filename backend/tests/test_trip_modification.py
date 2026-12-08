import json
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, Mapping, Optional

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agents import (
    BudgetOptimizationAgent,
    FinalResponseAgent,
    ItineraryAgent,
    ValidationConsistencyAgent,
)
from app.agents.base import AgentExecutionError, BaseAgent
from app.agents.registry import AgentRegistry
from app.api.routes import trips as trips_routes
from app.core.config import DEFAULT_GEMINI_BASE_URL, DEFAULT_GEMINI_MODEL_ID
from app.main import app
from app.schemas.modification import TripModificationStatus
from app.schemas.trip import (
    CurrencyCode,
    TransportPreference,
    TravelPlanRequest,
    TravelPreference,
)
from app.services.llm import (
    GeminiLLMAdapter,
    LLMGateway,
    LLMProviderConfig,
    TripModificationService,
)
from app.services.trip_store import InMemoryTripStore


def _mod_field(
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
        "notes": notes,
    }


def _mock_qwen_response(content: Any) -> httpx.Response:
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


def _fresh_ts() -> str:
    return datetime.now(timezone.utc).isoformat()


def _build_dynamic_workflow_registry(*, fail_critical: bool = False) -> AgentRegistry:
    """Create deterministic offline AgentRegistry reflecting updated TravelPlanRequest inputs."""
    registry = AgentRegistry()

    def _stub(aid: str, name: str, factory, *, skip_fn=None) -> BaseAgent:
        class _Stub(BaseAgent):
            agent_id = aid
            display_name = name
            description = f"Offline stub {aid}"
            implemented = True
            required_state_fields = ("request_id",)

            def should_skip(self, state: Mapping[str, Any]) -> Optional[str]:
                return skip_fn(state) if skip_fn else None

            async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
                return factory(state)

        return _Stub()

    def _flight_payload(s: Mapping[str, Any]) -> Dict[str, Any]:
        dst_code = "JAI" if "jaipur" in str(s["destination"]).lower() else "GOI"
        return {
            "flight_research": {
                "search_status": "completed",
                "primary_provider": "serpapi",
                "origin_iata": "DEL",
                "destination_iata": dst_code,
                "searched_at": _fresh_ts(),
                "offers": [
                    {
                        "provider_id": "serpapi",
                        "total_price": 11000.0,
                        "currency": "INR",
                        "segments": [
                            {
                                "carrier_name": "IndiGo",
                                "carrier_code": "6E",
                                "flight_number": "6E-201",
                                "origin_iata": "DEL",
                                "destination_iata": dst_code,
                                "departure_time": f"{s['departure_date']}T08:30:00+05:30",
                            }
                        ],
                    }
                ],
            }
        }

    def _train_payload(s: Mapping[str, Any]) -> Dict[str, Any]:
        dst_st = "JP" if "jaipur" in str(s["destination"]).lower() else "MAO"
        return {
            "train_research": {
                "search_status": "completed",
                "primary_provider": "railcore",
                "origin_station": "NDLS",
                "destination_station": dst_st,
                "journey_date": s["departure_date"],
                "searched_at": _fresh_ts(),
                "fares": [
                    {
                        "provider_id": "railcore",
                        "train_number": "12432",
                        "travel_class": "3A",
                        "total_fare": 2400.0,
                        "currency": "INR",
                    }
                ],
            }
        }

    registry.register(
        _stub(
            "flight_research_agent",
            "Flight Research Agent",
            _flight_payload,
            skip_fn=lambda s: (
                "Skipped by transport preference."
                if s.get("transport_preference") not in ("any", "flight")
                else None
            ),
        )
    )
    registry.register(
        _stub(
            "train_research_agent",
            "Train Research Agent",
            _train_payload,
            skip_fn=lambda s: (
                "Skipped by transport preference."
                if s.get("transport_preference") not in ("any", "train")
                else None
            ),
        )
    )
    registry.register(
        _stub(
            "bus_research_agent",
            "Bus Research Agent",
            lambda _s: {"bus_research": None},
            skip_fn=lambda _s: "Skipped in offline test fixture.",
        )
    )
    registry.register(
        _stub(
            "hotel_research_agent",
            "Hotel Research Agent",
            lambda s: {
                "hotel_research": {
                    "search_status": "completed",
                    "primary_provider": "geoapify",
                    "destination_name": s["destination"],
                    "searched_at": _fresh_ts(),
                    "supports_live_pricing": False,
                    "supports_live_availability": False,
                    "is_bookable": False,
                    "accommodations": [
                        {
                            "place_id": "hotel-1",
                            "name": f"{s['destination']} Central Hotel",
                            "provider_id": "geoapify",
                            "categories": ["accommodation.hotel"],
                            "coordinates": {"latitude": 15.55, "longitude": 73.75},
                        }
                    ],
                }
            },
            skip_fn=lambda s: (
                "Skipped by hotel preference."
                if not s.get("include_hotel_recommendations", True)
                else None
            ),
        )
    )

    registry.register(
        _stub(
            "destination_activities_agent",
            "Destination Activities Agent",
            lambda s: {
                "destination_research": {
                    "search_status": "completed",
                    "primary_provider": "geoapify",
                    "destination_name": s["destination"],
                    "searched_at": _fresh_ts(),
                    "attractions": [
                        {
                            "place_id": "attr-1",
                            "name": f"{s['destination']} Heritage Point",
                            "provider_id": "geoapify",
                            "categories": ["tourism.attraction"],
                            "coordinates": {"latitude": 15.55, "longitude": 73.75},
                        }
                    ],
                }
            },
        )
    )

    registry.register(ItineraryAgent())
    registry.register(BudgetOptimizationAgent())
    if fail_critical:
        class _FailValidation(BaseAgent):
            agent_id = "validation_consistency_agent"
            display_name = "Validation & Consistency Agent"
            description = "Failing critical stub"
            implemented = True
            required_state_fields = ("request_id",)

            async def _run(self, _state: Mapping[str, Any]) -> Dict[str, Any]:
                raise AgentExecutionError("Simulated critical failure during modified workflow")

        registry.register(_FailValidation())
    else:
        registry.register(ValidationConsistencyAgent())
    registry.register(FinalResponseAgent())
    return registry


def _seed_original_trip(store: InMemoryTripStore) -> str:
    dep = date.today() + timedelta(days=20)
    ret = dep + timedelta(days=4)  # 5-day trip
    payload = TravelPlanRequest(
        source="Delhi",
        destination="Goa",
        departure_date=dep,
        return_date=ret,
        travelers=2,
        total_budget=30000.0,
        currency=CurrencyCode.INR,
        travel_preferences=[TravelPreference.BEACHES, TravelPreference.LOCAL_FOOD],
        transport_preference=TransportPreference.ANY,
        include_hotel_recommendations=True,
    )
    app.dependency_overrides[trips_routes.get_trip_store_dep] = lambda: store
    app.dependency_overrides[trips_routes.get_workflow_registry] = lambda: _build_dynamic_workflow_registry()

    with TestClient(app) as client:
        res = client.post("/api/trips/plan", json=payload.model_dump(mode="json"))
    assert res.status_code == 201
    return res.json()["request_id"]


def _wire_mod_service(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    store: InMemoryTripStore,
    base_url: str = DEFAULT_GEMINI_BASE_URL,
    api_key: str = "gem_mod_test_key",
) -> TripModificationService:
    adapter = GeminiLLMAdapter(
        LLMProviderConfig(
            provider_id="gemini",
            api_key=api_key,
            base_url=base_url,
            model_id=DEFAULT_GEMINI_MODEL_ID,
            timeout_seconds=15.0,
        ),
        transport=httpx.MockTransport(handler),
    )
    return TripModificationService(gateway=LLMGateway(adapters=[adapter]), trip_store=store)


@pytest.fixture
def mod_env():
    app.dependency_overrides.clear()
    store = InMemoryTripStore()
    orig_id = _seed_original_trip(store)
    app.dependency_overrides[trips_routes.get_trip_store_dep] = lambda: store
    app.dependency_overrides[trips_routes.get_workflow_registry] = lambda: _build_dynamic_workflow_registry()
    with TestClient(app) as client:
        yield client, store, orig_id
    app.dependency_overrides.clear()
    store.clear()


def test_1_extend_trip_duration(mod_env):
    client, store, orig_id = mod_env
    orig_req = store.get(orig_id).response.normalized_request
    expected_ret = (orig_req.departure_date + timedelta(days=6)).isoformat()

    service = _wire_mod_service(
        lambda _req: _mock_qwen_response({"duration_delta_days": _mod_field("changed", 2)}),
        store=store,
    )
    app.dependency_overrides[trips_routes.get_trip_modification_service] = lambda: service

    res = client.post(
        f"/api/trips/{orig_id}/modify/preview",
        json={"message": "Extend it by two days."},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == TripModificationStatus.READY.value
    assert body["ready_to_execute"] is True
    assert set(body["changed_fields"]) >= {"return_date", "trip_duration_days"}
    assert body["updated_request_preview"]["return_date"] == expected_ret
    assert body["updated_request_preview"]["destination"] == "Goa"
    assert body["updated_request_preview"]["travelers"] == 2
    assert body["preserved_context"]["trip_duration_days"] == 7


def test_2_change_departure_date_preserves_duration(mod_env):
    client, store, orig_id = mod_env
    new_dep = date.today() + timedelta(days=35)
    expected_ret = (new_dep + timedelta(days=4)).isoformat()

    service = _wire_mod_service(
        lambda _req: _mock_qwen_response(
            {"departure_date": _mod_field("changed", new_dep.isoformat())}
        ),
        store=store,
    )
    app.dependency_overrides[trips_routes.get_trip_modification_service] = lambda: service

    res = client.post(
        f"/api/trips/{orig_id}/modify/preview",
        json={"message": f"Move departure date to {new_dep.isoformat()}."},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["ready_to_execute"] is True
    assert body["updated_request_preview"]["departure_date"] == new_dep.isoformat()
    assert body["updated_request_preview"]["return_date"] == expected_ret
    assert any("preserve the 5-day trip duration" in w for w in body["warnings"])


def test_3_4_5_and_7_change_destination_transport_budget_and_preserve_unchanged(mod_env):
    client, store, orig_id = mod_env
    orig_req = store.get(orig_id).response.normalized_request

    responses = iter(
        [
            {"destination": _mod_field("changed", "Jaipur")},
            {"transport_preference": _mod_field("changed", "train")},
            {"total_budget": _mod_field("changed", 50000)},
        ]
    )
    service = _wire_mod_service(lambda _req: _mock_qwen_response(next(responses)), store=store)
    app.dependency_overrides[trips_routes.get_trip_modification_service] = lambda: service

    # 3. Change destination
    r_dest = client.post(
        f"/api/trips/{orig_id}/modify/preview",
        json={"message": "Change the destination to Jaipur and keep everything else."},
    ).json()
    assert r_dest["ready_to_execute"] is True
    assert r_dest["changed_fields"] == ["destination"]
    assert "source" in r_dest["unchanged_fields"]
    assert r_dest["updated_request_preview"]["destination"] == "Jaipur"
    assert r_dest["updated_request_preview"]["source"] == orig_req.source
    assert r_dest["updated_request_preview"]["total_budget"] == orig_req.total_budget

    # 4. Change transport preference
    r_tr = client.post(
        f"/api/trips/{orig_id}/modify/preview",
        json={"message": "Switch transport to train."},
    ).json()
    assert r_tr["ready_to_execute"] is True
    assert r_tr["changed_fields"] == ["transport_preference"]
    assert r_tr["updated_request_preview"]["transport_preference"] == "train"
    assert r_tr["updated_request_preview"]["destination"] == "Goa"

    # 5. Change budget explicitly
    r_bud = client.post(
        f"/api/trips/{orig_id}/modify/preview",
        json={"message": "Increase budget to 50000 INR."},
    ).json()
    assert r_bud["ready_to_execute"] is True
    assert r_bud["changed_fields"] == ["total_budget"]
    assert r_bud["updated_request_preview"]["total_budget"] == 50000.0
    assert r_bud["updated_request_preview"]["travelers"] == 2


def test_6_make_it_cheaper_does_not_invent_budget(mod_env):
    client, store, orig_id = mod_env
    orig_req = store.get(orig_id).response.normalized_request

    service = _wire_mod_service(
        lambda _req: _mock_qwen_response(
            {
                "budget_optimization_requested": True,
                "total_budget": _mod_field(
                    "unresolved",
                    None,
                    raw_text="Make the trip cheaper",
                    notes="No target budget amount specified.",
                ),
            }
        ),
        store=store,
    )
    app.dependency_overrides[trips_routes.get_trip_modification_service] = lambda: service

    res = client.post(
        f"/api/trips/{orig_id}/modify/preview",
        json={"message": "Make the trip cheaper."},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == TripModificationStatus.NEEDS_CLARIFICATION.value
    assert body["ready_to_execute"] is False
    assert body["updated_request_preview"] is None
    assert body["original_request"]["total_budget"] == orig_req.total_budget
    assert body["modification"]["budget_optimization_requested"] is True
    assert body["clarification_question"]["target_field"] == "total_budget"
    assert len(body["unresolved_instructions"]) >= 1

    # Also attempting /modify directly with "Make the trip cheaper" must NOT execute or invent budget
    exec_res = client.post(
        f"/api/trips/{orig_id}/modify",
        json={"message": "Make the trip cheaper."},
    )
    assert exec_res.status_code == 200
    assert exec_res.json()["ready_to_execute"] is False
    assert exec_res.json()["updated_plan"] is None
    assert len(store.get_versions(orig_id)) == 1


def test_8_ambiguous_modification_instructions(mod_env):
    client, store, orig_id = mod_env
    ref = date.today() + timedelta(days=5)

    responses = iter(
        [
            {
                "departure_date": _mod_field(
                    "unresolved", None, raw_text="next month", notes="Ambiguous month reference."
                )
            },
            {
                "departure_date": _mod_field("unresolved", None, raw_text="in 10 days")
            },
        ]
    )
    service = _wire_mod_service(lambda _req: _mock_qwen_response(next(responses)), store=store)
    app.dependency_overrides[trips_routes.get_trip_modification_service] = lambda: service

    # Ambiguous phrase -> needs clarification
    res1 = client.post(
        f"/api/trips/{orig_id}/modify/preview",
        json={"message": "Push it to next month."},
    )
    assert res1.status_code == 200
    assert res1.json()["status"] == TripModificationStatus.NEEDS_CLARIFICATION.value
    assert res1.json()["ready_to_execute"] is False

    # Relative phrase with explicit reference_date -> resolves cleanly in Python
    res2 = client.post(
        f"/api/trips/{orig_id}/modify/preview",
        json={"message": "Start in 10 days.", "reference_date": ref.isoformat()},
    )
    assert res2.status_code == 200
    assert res2.json()["ready_to_execute"] is True
    assert res2.json()["updated_request_preview"]["departure_date"] == (ref + timedelta(days=10)).isoformat()


def test_9_and_10_contradictory_dates_and_invalid_modified_request(mod_env):
    client, store, orig_id = mod_env
    orig_req = store.get(orig_id).response.normalized_request
    conflicting_ret = (orig_req.departure_date + timedelta(days=1)).isoformat()  # 2-day span
    past_dep = (date.today() - timedelta(days=3)).isoformat()

    responses = iter(
        [
            # 9. Contradictory return date (2-day span) + trip_duration_days (7 days)
            {
                "trip_duration_days": _mod_field("changed", 7),
                "return_date": _mod_field("changed", conflicting_ret),
            },
            # 10a. Invalid modified destination matching origin "Delhi"
            {"destination": _mod_field("changed", "Delhi")},
            # 10b. Invalid past departure date
            {"departure_date": _mod_field("changed", past_dep)},
        ]
    )
    service = _wire_mod_service(lambda _req: _mock_qwen_response(next(responses)), store=store)
    app.dependency_overrides[trips_routes.get_trip_modification_service] = lambda: service

    r_conflict = client.post(
        f"/api/trips/{orig_id}/modify/preview",
        json={"message": f"Make it 7 days and return on {conflicting_ret}."},
    )
    assert r_conflict.status_code == 422
    assert r_conflict.json()["status"] == TripModificationStatus.CONFLICT.value
    assert r_conflict.json()["ready_to_execute"] is False
    assert r_conflict.json()["updated_request_preview"] is None

    r_same_city = client.post(
        f"/api/trips/{orig_id}/modify/preview",
        json={"message": "Change destination to Delhi."},
    )
    assert r_same_city.status_code == 422
    assert r_same_city.json()["status"] == TripModificationStatus.CONFLICT.value
    assert r_same_city.json()["updated_request_preview"] is None

    r_past = client.post(
        f"/api/trips/{orig_id}/modify/preview",
        json={"message": f"Depart on {past_dep}."},
    )
    assert r_past.status_code == 422
    assert "departure_date" in r_past.json()["validation_errors"]


def test_11_preview_never_executes_langgraph_or_mutates_store(mod_env, monkeypatch):
    client, store, orig_id = mod_env

    async def forbidden_graph(*_args, **_kwargs):
        raise AssertionError("Modification preview MUST NOT execute LangGraph!")

    monkeypatch.setattr(trips_routes, "run_parallel_trip_graph", forbidden_graph)
    import app.graph.workflow as workflow_mod

    monkeypatch.setattr(workflow_mod, "run_parallel_trip_graph", forbidden_graph)

    service = _wire_mod_service(
        lambda _req: _mock_qwen_response({"destination": _mod_field("changed", "Jaipur")}),
        store=store,
    )
    app.dependency_overrides[trips_routes.get_trip_modification_service] = lambda: service

    res = client.post(
        f"/api/trips/{orig_id}/modify/preview",
        json={"message": "Change destination to Jaipur."},
    )
    assert res.status_code == 200
    assert res.json()["ready_to_execute"] is True
    assert len(store.get_versions(orig_id)) == 1


def test_12_14_and_15_successful_modification_execution_lineage_and_history(mod_env):
    client, store, orig_id = mod_env

    responses = iter(
        [
            {"duration_delta_days": _mod_field("changed", 2)},
            {"destination": _mod_field("changed", "Jaipur"), "transport_preference": _mod_field("changed", "train")},
        ]
    )
    service = _wire_mod_service(lambda _req: _mock_qwen_response(next(responses)), store=store)
    app.dependency_overrides[trips_routes.get_trip_modification_service] = lambda: service

    # Step 1: Preview first modification (extend by 2 days -> 7 days)
    prev = client.post(
        f"/api/trips/{orig_id}/modify/preview",
        json={"message": "Extend it by two days."},
    ).json()
    assert prev["ready_to_execute"] is True

    # Step 2: Execute confirmed preview
    exec1 = client.post(
        f"/api/trips/{orig_id}/modify",
        json={
            "confirmed": True,
            "modified_request": prev["updated_request_preview"],
            "message": "Extend it by two days.",
        },
    )
    assert exec1.status_code == 200
    b1 = exec1.json()
    mod1_id = b1["resulting_request_id"]
    assert mod1_id is not None and mod1_id != orig_id
    assert b1["version"] == 2
    assert b1["original_request_id"] == orig_id
    assert b1["parent_request_id"] == orig_id
    assert b1["updated_plan"]["request_id"] == mod1_id
    assert b1["updated_plan"]["trip_duration_days"] == 7
    assert b1["updated_plan"]["final_response"] is not None

    # Original trip remains completely untouched via GET /api/trips/{orig_id}
    orig_get = client.get(f"/api/trips/{orig_id}")
    assert orig_get.status_code == 200
    assert orig_get.json()["trip_duration_days"] == 5
    assert orig_get.json()["normalized_request"]["destination"] == "Goa"

    # Modified trip retrievable via GET /api/trips/{mod1_id}
    mod1_get = client.get(f"/api/trips/{mod1_id}")
    assert mod1_get.status_code == 200
    assert mod1_get.json()["trip_duration_days"] == 7

    # Step 3: Chain a second natural-language modification onto mod1_id (v2 -> v3)
    exec2 = client.post(
        f"/api/trips/{mod1_id}/modify",
        json={"message": "Change destination to Jaipur and take a train."},
    )
    assert exec2.status_code == 200
    b2 = exec2.json()
    mod2_id = b2["resulting_request_id"]
    assert mod2_id not in (orig_id, mod1_id)
    assert b2["version"] == 3
    assert b2["original_request_id"] == orig_id
    assert b2["parent_request_id"] == mod1_id
    assert b2["updated_plan"]["normalized_request"]["destination"] == "Jaipur"
    assert b2["updated_plan"]["normalized_request"]["transport_preference"] == "train"
    assert b2["updated_plan"]["trip_duration_days"] == 7  # Preserved from v2!

    # Check store lineage & history endpoint
    versions = store.get_versions(orig_id)
    assert [v.request_id for v in versions] == [orig_id, mod1_id, mod2_id]
    assert [v.version for v in versions] == [1, 2, 3]

    hist_res = client.get(f"/api/trips/{orig_id}/modifications")
    assert hist_res.status_code == 200
    history = hist_res.json()
    assert len(history) == 2
    assert history[0]["resulting_request_id"] == mod1_id
    assert "return_date" in history[0]["changed_fields"]
    assert history[1]["parent_request_id"] == mod1_id
    assert history[1]["resulting_request_id"] == mod2_id
    assert set(history[1]["changed_fields"]) >= {"destination", "transport_preference"}


def test_13_failed_modification_execution_preserves_original_trip(mod_env):
    client, store, orig_id = mod_env

    # Wire failing workflow registry
    app.dependency_overrides[trips_routes.get_workflow_registry] = lambda: _build_dynamic_workflow_registry(
        fail_critical=True
    )
    service = _wire_mod_service(
        lambda _req: _mock_qwen_response({"destination": _mod_field("changed", "Jaipur")}),
        store=store,
    )
    app.dependency_overrides[trips_routes.get_trip_modification_service] = lambda: service

    res = client.post(
        f"/api/trips/{orig_id}/modify",
        json={"message": "Change destination to Jaipur."},
    )
    assert res.status_code == 500
    body = res.json()
    assert body["status"] == TripModificationStatus.FAILED.value
    assert body["resulting_request_id"] is None
    assert body["ready_to_execute"] is False

    # Original trip MUST still be intact and unmodified
    orig_get = client.get(f"/api/trips/{orig_id}")
    assert orig_get.status_code == 200
    assert orig_get.json()["status"] in ("completed", "completed_with_warnings")
    assert orig_get.json()["normalized_request"]["destination"] == "Goa"
    assert len(store.get_versions(orig_id)) == 1

    # Failed modification attempt is recorded cleanly in modification_history
    history = store.get_modification_history(orig_id)
    assert len(history) == 1
    assert history[0].status == TripModificationStatus.FAILED
    assert history[0].resulting_request_id is None


def test_16_and_17_secret_redaction_and_cloud_llm_configuration(mod_env, monkeypatch):
    client, store, orig_id = mod_env
    secret_url = "https://private-llm.internal/v1beta"
    secret_key = "gem-mod-secret-xyz-12345"

    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("GROQ_API_KEY", "")
    monkeypatch.setenv("OPENROUTER_API_KEY", "")

    # Without any cloud LLM key configured, default service returns clean 503 configuration error
    app.dependency_overrides.pop(trips_routes.get_trip_modification_service, None)
    res_no_llm = client.post(
        f"/api/trips/{orig_id}/modify/preview",
        json={"message": "Change destination to Jaipur."},
    )
    assert res_no_llm.status_code == 503
    assert res_no_llm.json()["error"]["category"] == "configuration"

    # Transport error redacts secret URL and secret API key
    monkeypatch.setenv("GEMINI_BASE_URL", secret_url)
    monkeypatch.setenv("GEMINI_API_KEY", secret_key)

    def fail_transport(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"Error calling {secret_url} with {secret_key}", request=request)

    app.dependency_overrides[trips_routes.get_trip_modification_service] = lambda: _wire_mod_service(
        fail_transport, store=store, base_url=secret_url, api_key=secret_key
    )
    res_err = client.post(
        f"/api/trips/{orig_id}/modify/preview",
        json={"message": "Change destination to Jaipur."},
    )
    assert res_err.status_code == 503
    assert secret_url not in res_err.text
    assert secret_key not in res_err.text
    assert res_err.json()["model_id"] == DEFAULT_GEMINI_MODEL_ID

    # Unknown trip request_id returns 404
    res_404 = client.post(
        "/api/trips/trip_nonexistent/modify/preview",
        json={"message": "Change destination to Jaipur."},
    )
    assert res_404.status_code == 404



def test_phase95_modify_trip_with_none_budget_and_empty_preferences(mod_env):
    client, store, orig_id = mod_env
    # Replace stored original trip with one created without budget or travel preferences
    orig_record = store.get(orig_id)
    assert orig_record is not None
    opt_req = orig_record.response.normalized_request.model_copy(
        update={"total_budget": None, "travel_preferences": []}
    )
    opt_resp = orig_record.response.model_copy(update={"normalized_request": opt_req})
    store.save(orig_record.model_copy(update={"response": opt_resp}))

    responses = iter(
        [
            {"budget_optimization_requested": True},
            {"duration_delta_days": _mod_field("changed", 2), "travel_preferences": _mod_field("changed", ["Beaches"])},
        ]
    )
    service = _wire_mod_service(lambda _req: _mock_qwen_response(next(responses)), store=store)
    app.dependency_overrides[trips_routes.get_trip_modification_service] = lambda: service

    # 1. Ambiguous "make it cheaper" on unset budget clarifies safely without TypeError
    prev_cheaper = client.post(
        f"/api/trips/{orig_id}/modify/preview",
        json={"message": "Make it cheaper."},
    )
    assert prev_cheaper.status_code == 200
    cheaper_body = prev_cheaper.json()
    assert cheaper_body["status"] == TripModificationStatus.NEEDS_CLARIFICATION.value
    assert cheaper_body["clarification_question"]["target_field"] == "total_budget"
    assert "no budget cap is currently set" in cheaper_body["clarification_question"]["question"].lower()

    # 2. Valid modification on optional-input trip preserves None budget and adds preferences
    exec_res = client.post(
        f"/api/trips/{orig_id}/modify",
        json={"message": "Extend by 2 days and add Beaches."},
    )
    assert exec_res.status_code == 200
    exec_body = exec_res.json()
    assert exec_body["updated_plan"]["normalized_request"]["total_budget"] is None
    assert exec_body["updated_plan"]["normalized_request"]["travel_preferences"] == ["Beaches"]
    assert exec_body["updated_plan"]["trip_duration_days"] == 7
