import asyncio
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import time

from app.schemas.modification import (
    ModificationChangeEntry,
    TripModificationHistoryEntry,
    TripModificationStatus,
)
from app.schemas.profile import TravelProfileCreateRequest
from app.schemas.recommendations import RecommendationRequest
from app.schemas.trip import TravelPlanRequest, TravelPlanResponse, WorkflowStepStatus
from app.services.db import SQLiteDatabase
from app.services.places.models import AccommodationPlaceRecord, PlaceCoordinates, PlaceRecord
from app.services.profile_store import SQLiteTravelProfileStore
from app.services.providers import ProviderCategory, ProviderDefinition
from app.services.providers.config import load_env_map
from app.services.recommendations import PersonalizedRecommendationService
from app.services.trip_store import SQLiteTripStore, StoredTripRecord, _summarize_trip_records


def _sample_record(
    request_id: str,
    *,
    profile_id: str = "perf_user",
    destination: str = "Goa",
    version: int = 1,
    original_request_id: str | None = None,
    parent_request_id: str | None = None,
) -> StoredTripRecord:
    dep = date.today() + timedelta(days=20)
    ret = date.today() + timedelta(days=24)
    now = datetime.now(timezone.utc)
    req = TravelPlanRequest(
        source="Mumbai",
        destination=destination,
        departure_date=dep,
        return_date=ret,
        travelers=2,
        total_budget=40000,
        currency="INR",
        travel_preferences=["Beaches"],
    )
    resp = TravelPlanResponse(
        request_id=request_id,
        profile_id=profile_id,
        status="completed",
        phase="complete",
        message="ok",
        created_at=now,
        trip_duration_days=5,
        normalized_request=req,
        next_route="final",
        workflow_steps=[WorkflowStepStatus(id="final", label="Final", status="completed")],
        warnings=[],
    )
    return StoredTripRecord(
        request_id=request_id,
        profile_id=profile_id,
        created_at=now,
        updated_at=now,
        status="completed",
        phase="complete",
        next_route="final",
        response=resp,
        state_summary={"final_response": {"summary": "Detailed summary"}},
        version=version,
        original_request_id=original_request_id or request_id,
        parent_request_id=parent_request_id,
    )


def test_sqlite_trip_summary_and_lineage_projections_match_full_deserialization(
    tmp_path: Path,
):
    db = SQLiteDatabase(f"sqlite:///{(tmp_path / 'proj.db').as_posix()}")
    try:
        pstore = SQLiteTravelProfileStore(db)
        pstore.create(TravelProfileCreateRequest(profile_id="perf_user"))
        tstore = SQLiteTripStore(db)

        v1 = _sample_record("req_root", destination="Goa", version=1)
        tstore.save(v1)

        v2 = _sample_record(
            "req_v2",
            destination="Manali",
            version=2,
            original_request_id="req_root",
            parent_request_id="req_root",
        )
        history = TripModificationHistoryEntry(
            modification_id="mod_1",
            timestamp=datetime.now(timezone.utc),
            original_request_id="req_root",
            parent_request_id="req_root",
            resulting_request_id="req_v2",
            version=2,
            status=TripModificationStatus.COMPLETED,
            message="Switch trip to Manali",
            changed_fields=["destination"],
            changes=[
                ModificationChangeEntry(
                    field="destination",
                    previous_value="Goa",
                    new_value="Manali",
                )
            ],
            summary="Changed destination from Goa to Manali.",
        )
        tstore.record_modification("req_root", history, modified_record=v2)

        projected = tstore.list_summaries_by_profile("perf_user")
        expected = _summarize_trip_records(tstore.list_by_profile("perf_user"))
        assert projected == expected

        projected_all = tstore.list_summaries_by_profile("perf_user", include_all_versions=True)
        expected_all = _summarize_trip_records(
            tstore.list_by_profile("perf_user"),
            include_all_versions=True,
        )
        assert projected_all == expected_all

        lineage = tstore.get_lineage("req_v2")
        assert lineage is not None
        assert lineage.original_request_id == "req_root"
        assert lineage.active_request_id == "req_v2"
        assert lineage.total_versions == 2
        assert [ver.request_id for ver in lineage.versions] == ["req_root", "req_v2"]
        assert len(lineage.modification_history) == 1
        assert lineage.modification_history[0].summary == "Changed destination from Goa to Manali."
        assert tstore.get_lineage("nonexistent_id") is None
    finally:
        db.close()


def test_recommendation_discovery_executes_activities_and_accommodations_concurrently(
    tmp_path: Path,
):
    db = SQLiteDatabase(f"sqlite:///{(tmp_path / 'rec.db').as_posix()}")
    try:
        pstore = SQLiteTravelProfileStore(db)
        tstore = SQLiteTripStore(db)
        pstore.create(
            TravelProfileCreateRequest(
                profile_id="conc_user",
                preferred_travel_types=["Beaches"],
                preferred_destinations=["Goa"],
            )
        )

        now = datetime.now(timezone.utc)
        call_events: list[tuple[str, float]] = []

        class ConcurrentPlacesAdapter:
            def __init__(self) -> None:
                self.provider = ProviderDefinition(
                    provider_id="geoapify",
                    display_name="Geoapify",
                    category=ProviderCategory.HOTELS_AND_PLACES,
                    env_var_names=("GEOAPIFY_API_KEY",),
                )

            def supports(self, _cap) -> bool:
                return True

            async def geocode_location(self, q: str):
                await asyncio.sleep(0.01)
                return PlaceRecord(
                    place_id="city_goa",
                    name=q,
                    categories=[],
                    coordinates=PlaceCoordinates(latitude=15.49, longitude=73.82),
                    provider_id="geoapify",
                    retrieved_at=now,
                )

            async def search_places(self, _query):
                call_events.append(("places_start", time.perf_counter()))
                await asyncio.sleep(0.08)
                call_events.append(("places_end", time.perf_counter()))
                return [
                    PlaceRecord(
                        place_id="act_1",
                        name="Baga Beach",
                        categories=["beach"],
                        coordinates=PlaceCoordinates(latitude=15.55, longitude=73.75),
                        provider_id="geoapify",
                        retrieved_at=now,
                    )
                ]

            async def search_accommodations(self, _query):
                call_events.append(("hotels_start", time.perf_counter()))
                await asyncio.sleep(0.08)
                call_events.append(("hotels_end", time.perf_counter()))
                return [
                    AccommodationPlaceRecord(
                        place_id="acc_1",
                        name="Goa Retreat Hotel",
                        categories=["accommodation.hotel"],
                        coordinates=PlaceCoordinates(latitude=15.55, longitude=73.75),
                        provider_id="geoapify",
                        retrieved_at=now,
                    )
                ]

        class StubRegistry:
            def get_fallback_candidates(self, cat):
                return [
                    ProviderDefinition(
                        provider_id="geoapify",
                        display_name="Geoapify",
                        category=cat,
                        env_var_names=("GEOAPIFY_API_KEY",),
                    )
                ]

        svc = PersonalizedRecommendationService(
            trip_store=tstore,
            profile_store=pstore,
            provider_registry=StubRegistry(),
            adapter_factory=lambda _pid, **_kw: ConcurrentPlacesAdapter(),
        )
        t0 = time.perf_counter()
        result = asyncio.run(svc.recommend(RecommendationRequest(profile_id="conc_user")))
        elapsed = time.perf_counter() - t0

        assert len(result.activities) == 1
        assert len(result.accommodations) == 1
        # Concurrent search_places + search_accommodations should overlap rather than run strictly serially
        events = dict(call_events)
        assert events["hotels_start"] < events["places_end"]
        assert elapsed < 0.15
    finally:
        db.close()


def test_env_map_cache_hits_and_invalidates_on_file_update(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text("GEMINI_API_KEY=first_secret_value\n", encoding="utf-8")

    first = load_env_map(env_file)
    second = load_env_map(env_file)
    assert first["GEMINI_API_KEY"] == "first_secret_value"
    assert second["GEMINI_API_KEY"] == "first_secret_value"

    # Change size and content so stat signature updates deterministically without relying on filesystem mtime granularity
    env_file.write_text("GEMINI_API_KEY=updated_secret_value_longer\n", encoding="utf-8")
    third = load_env_map(env_file)
    assert third["GEMINI_API_KEY"] == "updated_secret_value_longer"
