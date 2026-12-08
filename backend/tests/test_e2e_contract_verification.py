import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, Mapping

from fastapi.testclient import TestClient

from app.agents import (
    BudgetOptimizationAgent,
    FinalResponseAgent,
    ValidationConsistencyAgent,
)
from app.agents.base import BaseAgent
from app.agents.registry import AgentRegistry
from app.api.routes.trips import get_trip_store_dep, get_workflow_registry
from app.graph.state import (
    AccommodationOptionSummary,
    ActivityOptionSummary,
    BudgetSectionSummary,
    DestinationActivitiesSummary,
    ExternalLinkRecord,
    FinalTripResponse,
    HotelSectionSummary,
    ItinerarySectionSummary,
    ProviderSourceMeta,
    TransportOptionSummary,
    TransportSectionSummary,
    TripOverviewSummary,
    UnavailableSectionInfo,
)
from app.main import app
from app.schemas.trip import TravelPlanResponse
from app.services.buses.models import PublicTransitRouteRecord
from app.services.flights.models import FlightCapability, FlightScheduleRecord
from app.services.places.models import (
    AccommodationPlaceRecord,
    PlaceContact,
    PlaceCoordinates,
    PlaceRecord,
)
from app.services.trains.models import (
    TrainAvailabilityRecord,
    TrainFareRecord,
    TrainScheduleRecord,
)
from app.services.trip_store import InMemoryTripStore


def test_real_pydantic_domain_models_survive_full_post_to_get_pipeline(monkeypatch):
    monkeypatch.setenv("SERPAPI_API_KEY", "SECRET_CONTRACT_CHECK_9911")
    dep = date.today() + timedelta(days=10)
    ret = dep + timedelta(days=2)

    registry = AgentRegistry()

    class _ScheduleFlightAgent(BaseAgent):
        agent_id = "flight_research_agent"
        display_name = "Flight Agent"
        description = "Returns real FlightScheduleRecord."
        implemented = True

        async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
            rec = FlightScheduleRecord(
                provider_id="aviationstack",
                capability=FlightCapability.FLIGHT_SCHEDULES,
                carrier_code="AI",
                carrier_name="Air India",
                flight_number="AI881",
                origin_iata="DEL",
                destination_iata="GOI",
                scheduled_departure=f"{dep.isoformat()}T08:00:00+05:30",
                scheduled_arrival=f"{dep.isoformat()}T10:30:00+05:30",
                flight_status="scheduled",
            )
            return {
                "flight_research": {
                    "search_status": "no_results",
                    "origin_iata": "DEL",
                    "destination_iata": "GOI",
                    "searched_at": f"{date.today().isoformat()}T09:00:00+00:00",
                    "primary_provider": "aviationstack",
                    "schedules": [rec.model_dump(mode="json")],
                }
            }

    class _TrainAgent(BaseAgent):
        agent_id = "train_research_agent"
        display_name = "Train Agent"
        description = "Returns real TrainScheduleRecord, TrainAvailabilityRecord, TrainFareRecord."
        implemented = True

        async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
            sched = TrainScheduleRecord(
                provider_id="railcore",
                train_number="12432",
                train_name="Rajdhani Express",
                origin_station="NDLS",
                destination_station="MAO",
                departure_time="11:00",
                arrival_time="19:30",
            )
            avail = TrainAvailabilityRecord(
                provider_id="railcore",
                train_number="12432",
                origin_station="NDLS",
                destination_station="MAO",
                status="AVAILABLE",
                availability_text="AVAILABLE-0024",
                available_count=24,
            )
            fare = TrainFareRecord(
                provider_id="railcore",
                train_number="12432",
                travel_class="3A",
                currency="INR",
                total_fare=2500.0,
            )
            return {
                "train_research": {
                    "search_status": "completed",
                    "origin_station": "NDLS",
                    "destination_station": "MAO",
                    "journey_date": dep.isoformat(),
                    "searched_at": f"{date.today().isoformat()}T09:00:00+00:00",
                    "primary_provider": "railcore",
                    "schedules": [sched.model_dump(mode="json")],
                    "availability": [avail.model_dump(mode="json")],
                    "fares": [fare.model_dump(mode="json")],
                }
            }

    class _TransitBusAgent(BaseAgent):
        agent_id = "bus_research_agent"
        display_name = "Bus Agent"
        description = "Returns real PublicTransitRouteRecord."
        implemented = True

        async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
            route = PublicTransitRouteRecord(
                provider_id="transitland",
                onestop_id="r-tdr-ktc1",
                route_short_name="KTC-1",
                route_long_name="Panaji to Calangute Express",
                operator_name="Kadamba Transport",
            )
            return {
                "bus_research": {
                    "search_status": "completed",
                    "origin": "Delhi",
                    "destination": "Goa",
                    "travel_date": dep.isoformat(),
                    "searched_at": f"{date.today().isoformat()}T09:00:00+00:00",
                    "primary_provider": "transitland",
                    "transit_routes": [route.model_dump(mode="json")],
                }
            }

    class _HotelAgent(BaseAgent):
        agent_id = "hotel_research_agent"
        display_name = "Hotel Agent"
        description = "Returns real AccommodationPlaceRecord with contact.website."
        implemented = True

        async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
            hotel = AccommodationPlaceRecord(
                provider_id="geoapify",
                place_id="geo_h1",
                name="Sea Breeze Inn",
                categories=["accommodation.hotel"],
                coordinates=PlaceCoordinates(latitude=15.54, longitude=73.76),
                contact=PlaceContact(website="https://seabreeze.example.com"),
                attribution="© OpenStreetMap contributors / Geoapify",
            )
            return {
                "hotel_research": {
                    "search_status": "completed",
                    "destination": "Goa",
                    "searched_at": f"{date.today().isoformat()}T09:00:00+00:00",
                    "primary_provider": "geoapify",
                    "attribution": "© OpenStreetMap contributors / Geoapify",
                    "accommodations": [hotel.model_dump(mode="json")],
                }
            }

    class _DestAgent(BaseAgent):
        agent_id = "destination_activities_agent"
        display_name = "Dest Agent"
        description = "Returns real PlaceRecord with contact.website."
        implemented = True

        async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
            place = PlaceRecord(
                provider_id="geoapify",
                place_id="geo_a1",
                name="Baga Beach",
                categories=["beach"],
                coordinates=PlaceCoordinates(latitude=15.55, longitude=73.75),
                contact=PlaceContact(website="https://baga.example.com"),
                attribution="© OpenStreetMap contributors / Geoapify",
            )
            return {
                "destination_research": {
                    "search_status": "completed",
                    "destination": "Goa",
                    "searched_at": f"{date.today().isoformat()}T09:00:00+00:00",
                    "primary_provider": "geoapify",
                    "attribution": "© OpenStreetMap contributors / Geoapify",
                    "attractions": [place.model_dump(mode="json")],
                }
            }

    class _ItinAgent(BaseAgent):
        agent_id = "itinerary_agent"
        display_name = "Itinerary Agent"
        description = "Minimal valid itinerary."
        implemented = True

        async def _run(self, state: Mapping[str, Any]) -> Dict[str, Any]:
            return {
                "itinerary_plan": {
                    "generation_status": "completed",
                    "generated_at": f"{date.today().isoformat()}T09:00:00+00:00",
                    "days": [
                        {
                            "day_number": 1,
                            "date": dep.isoformat(),
                            "title": "Coastline",
                            "items": [
                                {
                                    "title": "Baga Beach",
                                    "category": "attraction",
                                    "description": "Morning beach visit",
                                    "start_time": "09:00",
                                    "end_time": "11:00",
                                    "duration_minutes": 120,
                                    "source_place_id": "geo_a1",
                                }
                            ],
                        }
                    ],
                }
            }

    registry.register(_ScheduleFlightAgent())
    registry.register(_TrainAgent())
    registry.register(_TransitBusAgent())
    registry.register(_HotelAgent())
    registry.register(_DestAgent())
    registry.register(_ItinAgent())
    registry.register(BudgetOptimizationAgent())
    registry.register(ValidationConsistencyAgent())
    registry.register(FinalResponseAgent())

    store = InMemoryTripStore()
    app.dependency_overrides[get_workflow_registry] = lambda: registry
    app.dependency_overrides[get_trip_store_dep] = lambda: store

    try:
        client = TestClient(app)
        post_res = client.post(
            "/api/trips/plan",
            json={
                "source": "Delhi (DEL)",
                "destination": "Goa (GOI)",
                "departure_date": dep.isoformat(),
                "return_date": ret.isoformat(),
                "travelers": 2,
                "total_budget": 50000,
                "currency": "INR",
                "travel_preferences": ["Beaches"],
                "transport_preference": "any",
                "include_hotel_recommendations": True,
            },
        )
        assert post_res.status_code == 201
        body = post_res.json()
        parsed = TravelPlanResponse.model_validate(body)
        assert parsed.final_response is not None

        opts = parsed.final_response.transport.options
        flight_sched = next(o for o in opts if o.mode == "flight")
        assert flight_sched.carrier_or_operator == "Air India"
        assert flight_sched.departure_time == f"{dep.isoformat()}T08:00:00+05:30"
        assert flight_sched.price is None

        train_opt = next(o for o in opts if o.mode == "train")
        assert train_opt.departure_time == "11:00"
        assert train_opt.arrival_time == "19:30"
        assert train_opt.availability_status == "AVAILABLE-0024"
        assert train_opt.price == 2500.0

        transit_opt = next(o for o in opts if o.mode == "public_transit")
        assert transit_opt.title == "Panaji to Calangute Express"
        assert transit_opt.price is None

        # contact.website survived Geoapify models -> summary & external_links
        assert parsed.final_response.hotels.accommodations[0].website == "https://seabreeze.example.com"
        assert parsed.final_response.destination_activities.activities[0].website == "https://baga.example.com"
        urls = {lnk.url for lnk in parsed.final_response.external_links}
        assert "https://seabreeze.example.com" in urls
        assert "https://baga.example.com" in urls
        assert parsed.final_response.booking_completed is False
        assert "SECRET_CONTRACT_CHECK_9911" not in str(body)

        # GET returns identical stored response and sanitized store hides raw payloads
        get_res = client.get(f"/api/trips/{parsed.request_id}")
        assert get_res.status_code == 200
        assert get_res.json()["final_response"] == body["final_response"]
        stored = store.get(parsed.request_id)
        assert stored is not None
        assert "flight_research" not in stored.state_summary
        assert "SECRET_CONTRACT_CHECK_9911" not in str(stored.model_dump())
    finally:
        app.dependency_overrides.clear()


def test_pydantic_to_typescript_contract_parity():
    ts_path = Path(__file__).resolve().parents[2] / "frontend" / "src" / "types" / "trip.ts"
    ts_source = ts_path.read_text(encoding="utf-8")

    model_to_interface = {
        TravelPlanResponse: "TravelPlanResponse",
        FinalTripResponse: "FinalTripResponse",
        TripOverviewSummary: "TripOverviewSummary",
        TransportSectionSummary: "TransportSectionSummary",
        TransportOptionSummary: "TransportOptionSummary",
        HotelSectionSummary: "HotelSectionSummary",
        AccommodationOptionSummary: "AccommodationOptionSummary",
        DestinationActivitiesSummary: "DestinationActivitiesSummary",
        ActivityOptionSummary: "ActivityOptionSummary",
        ItinerarySectionSummary: "ItinerarySectionSummary",
        BudgetSectionSummary: "BudgetSectionSummary",
        ProviderSourceMeta: "ProviderSourceMeta",
        ExternalLinkRecord: "ExternalLinkRecord",
        UnavailableSectionInfo: "UnavailableSectionInfo",
    }

    for model_cls, ts_name in model_to_interface.items():
        pattern = re.compile(rf"export interface {ts_name}\s*\{{(.*?)\n\}}", re.DOTALL)
        match = pattern.search(ts_source)
        assert match is not None, f"Missing TypeScript interface {ts_name}"
        block = match.group(1)
        ts_fields = set(re.findall(r"^\s*([A-Za-z0-9_]+)\??:", block, re.MULTILINE))
        py_fields = set(model_cls.model_fields.keys())
        missing = py_fields - ts_fields
        assert not missing, f"Fields missing in TypeScript interface {ts_name}: {missing}"

