import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { ExploreRecommendationsPanel } from "../src/components/ExploreRecommendationsPanel";
import { SavedTripsPanel } from "../src/components/SavedTripsPanel";
import { TravelDashboard } from "../src/components/TravelDashboard";
import { TravelPlanningForm } from "../src/components/TravelPlanningForm";
import { TravelProfilePanel } from "../src/components/TravelProfilePanel";
import { NaturalLanguageTripAssistant } from "../src/components/NaturalLanguageTripAssistant";
import { TripPlanResults } from "../src/components/TripPlanResults";
import { TripMateBuddy } from "../src/components/TripMateBuddy";
import { CoordinateMap } from "../src/components/ui/CoordinateMap";
import {
  buildItineraryStopImageQuery,
  hasCachedImageError,
  isSafeMediaUrl,
  recordImageLoadStatus,
  resolveDestinationVisual,
} from "../src/utils/destinationMedia";
import {
  computeOptionFare,
  pickDefaultSelection,
  recalculateBudgetForSelection,
  sortTransportOptionsByAvailability,
  splitTransportOptionsByDirection,
} from "../src/utils/journeyOverview";
import {
  createTravelProfile,
  deleteProfileTrip,
  deleteTravelProfile,
  executeTripModification,
  extractTravelIntent,
  sendBuddyChatMessage,
  fetchClarificationSession,
  fetchPersonalizedRecommendations,
  fetchProfileClarifications,
  fetchProfileRecommendations,
  fetchProfileTripLineage,
  fetchProfileTrips,
  fetchTravelPlanById,
  fetchTravelProfile,
  fetchTripModificationHistory,
  isStructuredTravelPlanResponse,
  normalizeApiBaseUrl,
  previewTravelIntent,
  previewTripModification,
  replyClarificationSession,
  startClarificationSession,
  submitTravelPlanRequest,
  TripApiError,
  updateTravelProfile,
} from "../src/services/api";
import {
  buildInteractiveTripOverview,
  computeDashboardTravelStats,
} from "../src/utils/dashboardStats";
import {
  classifyTripLabels,
  DEFAULT_TRIP_FILTER_CRITERIA,
  extractUniqueTripDestinations,
  filterAndSortTrips,
  syncTripCreationInCache,
  syncTripDeletionInCache,
  syncTripModificationInCache,
} from "../src/utils/tripManagement";
import { mergeProfileIntoFormDraft } from "../src/utils/profileContext";
import type {
  ClarificationSessionResponse,
  ClarificationSessionSummary,
  ProfileClarificationListResponse,
  ProfileTripHistoryResponse,
  RecommendationResponse,
  SavedTripSummary,
  TravelIntent,
  TravelIntentPreviewResponse,
  TravelIntentResponse,
  TravelPlanRequestPayload,
  TravelPlanResponse,
  TravelProfileResponse,
  TripLineageResponse,
  TripModificationResponse,
  UserTravelProfile,
} from "../src/types/trip";

const SAMPLE_PAYLOAD: TravelPlanRequestPayload = {
  source: "Delhi (DEL)",
  destination: "Goa (GOI)",
  departure_date: "2026-12-20",
  return_date: "2026-12-22",
  travelers: 2,
  total_budget: 50000,
  currency: "INR",
  travel_preferences: ["Beaches", "Sightseeing"],
  transport_preference: "any",
  include_hotel_recommendations: true,
};

function makeCompleteResponse(
  overrides: Partial<TravelPlanResponse> = {}
): TravelPlanResponse {
  return {
    request_id: "trip_abc12345",
    status: "completed",
    phase: "phase_5_completed",
    message: "Trip plan completed.",
    created_at: "2026-12-07T10:00:00Z",
    trip_duration_days: 3,
    normalized_request: SAMPLE_PAYLOAD,
    next_route: "ready_for_final_response",
    workflow_steps: [
      { id: "request_validation", label: "Validating travel details", status: "completed" },
      { id: "flight_research_agent", label: "Flight search", status: "completed" },
      { id: "hotel_research_agent", label: "Hotel discovery", status: "skipped" },
      { id: "final_response_agent", label: "Final response assembly", status: "completed" },
    ],
    warnings: [],
    workflow_errors: [],
    final_response: {
      request_id: "trip_abc12345",
      generated_at: "2026-12-07T10:01:00Z",
      workflow_status: "completed",
      validation_status: "valid",
      is_consistent: true,
      booking_completed: false,
      summary_text: "Trip plan from Delhi (DEL) to Goa (GOI) finished cleanly.",
      trip_summary: {
        request_id: "trip_abc12345",
        source: "Delhi (DEL)",
        destination: "Goa (GOI)",
        departure_date: "2026-12-20",
        return_date: "2026-12-22",
        trip_duration_days: 3,
        travelers: 2,
        total_budget: 50000,
        currency: "INR",
        travel_preferences: ["Beaches", "Sightseeing"],
        transport_preference: "any",
        include_hotel_recommendations: true,
        highlights: ["Coastal Sunset", "Fort Heritage"],
      },
      transport: {
        status: "available",
        flights_status: "available",
        trains_status: "available",
        buses_status: "unavailable",
        alternatives_count: 2,
        notes: ["Transport fares preserve original provider values."],
        options: [
          {
            mode: "flight",
            title: "Flight AI-881",
            provider_id: "serpapi",
            data_kind: "live_provider",
            carrier_or_operator: "Air India",
            route: "DEL -> GOI",
            departure_time: "2026-12-20T08:00:00+05:30",
            arrival_time: "2026-12-20T10:30:00+05:30",
            duration_minutes: 150,
            price: 12000,
            currency: "INR",
            availability_status: null,
            external_url: "https://flights.example.com/del-goi",
          },
          {
            mode: "public_transit",
            title: "Panaji Shuttle",
            provider_id: "transitland",
            data_kind: "static_reference",
            carrier_or_operator: "Kadamba Transport",
            route: null,
            departure_time: null,
            arrival_time: null,
            duration_minutes: null,
            price: null,
            currency: null,
            availability_status: null,
            external_url: null,
          },
        ],
      },
      hotels: {
        status: "available",
        supports_live_pricing: false,
        supports_live_availability: false,
        total_found: 1,
        attribution: "© OpenStreetMap contributors / Geoapify",
        notes: [
          "Accommodation listings come from Geoapify place discovery; live pricing is not supported.",
        ],
        accommodations: [
          {
            name: "Palm Resort Goa",
            category: "hotel",
            address: "Calangute, Goa",
            website: "https://palmresort.example.com",
            provider_id: "geoapify",
            data_kind: "static_reference",
            is_bookable: false,
            price_available: false,
          },
        ],
      },
      destination_activities: {
        status: "available",
        destination: "Goa",
        total_found: 1,
        attribution: "© OpenStreetMap contributors / Geoapify",
        notes: [],
        activities: [
          {
            name: "Baga Beach",
            category: "beaches",
            address: "Baga, North Goa",
            opening_hours: "Mo-Su 06:00-22:00",
            website: "https://goabeach.example.com",
            provider_id: "geoapify",
            data_kind: "static_reference",
          },
        ],
      },
      itinerary: {
        status: "available",
        trip_duration_days: 3,
        notes: ["No reservations or live bookings are implied."],
        days: [
          {
            day_number: 1,
            date: "2026-12-20",
            title: "North Goa Coast",
            weather_summary: "Clear sky, 31°C",
            accommodation_base: "Palm Resort Goa",
            activities: ["Baga Beach"],
            notes: null,
            items: [
              {
                title: "Baga Beach",
                category: "attraction",
                description: "Morning beach visit",
                start_time: "09:00",
                end_time: "11:00",
                duration_minutes: 120,
                location_name: "Baga Beach",
                address: "Baga, North Goa",
                coordinates: { latitude: 15.5553, longitude: 73.7517 },
                travel_distance_meters: 3500,
                travel_duration_seconds: 600,
                source_place_id: "attr_1",
                source_provider: "geoapify",
                is_confirmed: false,
                data_source_note: "Suggested schedule based on Geoapify discovery.",
              },
            ],
          },
        ],
      },
      budget: {
        status: "incomplete_pricing",
        currency: "INR",
        user_budget: 50000,
        total_estimated: 12000,
        per_person_estimated: 6000,
        budget_delta: 38000,
        budget_fit_status: "incomplete_pricing",
        unconverted_totals: {},
        missing_cost_categories: ["accommodation", "activities"],
        notes: [],
        categories: [
          {
            category: "flights",
            estimated_amount: 12000,
            currency: "INR",
            status: "quoted",
            percentage: 100,
            source_provider: "serpapi",
            notes: null,
          },
        ],
        recommendations: [
          {
            category: "transport",
            title: "Consider Rail Alternative",
            description: "Train fares may save money compared to flights.",
            potential_savings: 7000,
            currency: "INR",
          },
        ],
      },
      warnings: [],
      unavailable_sections: [],
      provider_sources: [
        {
          domain: "flights",
          provider_id: "serpapi",
          data_kind: "live_provider",
          retrieved_at: "2026-12-07T10:00:30Z",
          attribution: null,
          status: "available",
        },
        {
          domain: "hotels",
          provider_id: "geoapify",
          data_kind: "static_reference",
          retrieved_at: null,
          attribution: "© OpenStreetMap contributors / Geoapify",
          status: "available",
        },
      ],
      external_links: [
        {
          label: "Flight option (serpapi)",
          url: "https://flights.example.com/del-goi",
          category: "flight",
          provider_id: "serpapi",
          is_booking_completed: false,
        },
      ],
    },
    ...overrides,
  };
}

test("TypeScript contract guard validates TravelPlanResponse shapes", () => {
  const valid = makeCompleteResponse();
  assert.equal(isStructuredTravelPlanResponse(valid), true);
  assert.equal(isStructuredTravelPlanResponse({ request_id: "only_id" }), false);
  assert.equal(isStructuredTravelPlanResponse(null), false);
});

test("submitTravelPlanRequest and fetchTravelPlanById parse completed and warning responses", async () => {
  const origFetch = globalThis.fetch;
  const warningPayload = makeCompleteResponse({
    status: "completed_with_warnings",
    phase: "phase_5_completed_with_warnings",
    warnings: ["Missing hotel room prices from Geoapify."],
  });
  warningPayload.final_response!.workflow_status = "completed_with_warnings";
  warningPayload.final_response!.warnings = ["Missing hotel room prices from Geoapify."];

  let requestedUrl = "";
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    requestedUrl = String(input);
    return new Response(JSON.stringify(warningPayload), {
      status: 201,
      headers: { "Content-Type": "application/json" },
    });
  }) as typeof fetch;

  try {
    const res = await submitTravelPlanRequest(SAMPLE_PAYLOAD);
    assert.equal(requestedUrl, "/api/trips/plan");
    assert.equal(res.status, "completed_with_warnings");
    assert.equal(res.final_response?.workflow_status, "completed_with_warnings");

    const fetched = await fetchTravelPlanById(res.request_id);
    assert.equal(requestedUrl, "/api/trips/trip_abc12345");
    assert.equal(fetched.request_id, "trip_abc12345");
  } finally {
    globalThis.fetch = origFetch;
  }
});
test("submitTravelPlanRequest surfaces 422 field errors and 500 partial responses safely", async () => {
  const origFetch = globalThis.fetch;

  // HTTP 422 validation error
  globalThis.fetch = (async () =>
    new Response(
      JSON.stringify({
        message: "Please fix the highlighted travel form errors.",
        errors: { departure_date: "Departure date cannot be in the past." },
      }),
      { status: 422, headers: { "Content-Type": "application/json" } }
    )) as typeof fetch;

  try {
    await assert.rejects(
      () => submitTravelPlanRequest(SAMPLE_PAYLOAD),
      (err: unknown) => {
        assert.ok(err instanceof TripApiError);
        assert.equal(err.status, 422);
        assert.equal(err.fieldErrors.departure_date, "Departure date cannot be in the past.");
        assert.equal(err.partialResponse, null);
        return true;
      }
    );

    // HTTP 500 containing partial failed TravelPlanResponse
    const failedPayload = makeCompleteResponse({
      status: "failed",
      phase: "phase_5_failed",
      message: "Trip planning failed at critical itinerary stage.",
    });
    failedPayload.final_response!.workflow_status = "failed";
    failedPayload.final_response!.itinerary = {
      status: "failed",
      trip_duration_days: 3,
      days: [],
      notes: [],
    };
    globalThis.fetch = (async () =>
      new Response(JSON.stringify(failedPayload), {
        status: 500,
        headers: { "Content-Type": "application/json" },
      })) as typeof fetch;

    await assert.rejects(
      () => submitTravelPlanRequest(SAMPLE_PAYLOAD),
      (err: unknown) => {
        assert.ok(err instanceof TripApiError);
        assert.equal(err.status, 500);
        assert.ok(err.partialResponse !== null);
        assert.equal(err.partialResponse.status, "failed");
        assert.equal(err.partialResponse.final_response?.itinerary.status, "failed");
        return true;
      }
    );
  } finally {
    globalThis.fetch = origFetch;
  }
});
test("TripPlanResults renders customer-focused horizontal navigation, tabs, and removes internal diagnostics", () => {
  const response = makeCompleteResponse();

  // 1. Overview tab hides developer telemetry & shows Modify Trip CTA + horizontal tabs
  const overviewHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, {
      planResult: response,
      onRefreshTrip: () => undefined,
      initialTab: "overview",
    })
  );

  assert.match(overviewHtml, /Plan Ready/);
  assert.match(overviewHtml, /Modify Trip/);
  assert.match(overviewHtml, /Overview/);
  assert.match(overviewHtml, /Itinerary/);
  assert.match(overviewHtml, /Transport/);
  assert.match(overviewHtml, /Stays &amp; Places/);
  assert.match(overviewHtml, /Budget/);
  assert.match(overviewHtml, /Map/);
  assert.doesNotMatch(overviewHtml, /trip_abc12345/);
  assert.doesNotMatch(overviewHtml, /Provider Sources/);
  assert.doesNotMatch(overviewHtml, /Workflow Execution Pipeline/);
  assert.doesNotMatch(overviewHtml, /Traveler Notes|Advisories/);

  // 2. Transport tab filters selected transport mode when flight preference is active
  const flightOnly = makeCompleteResponse();
  flightOnly.normalized_request.transport_preference = "flight";
  if (flightOnly.final_response) {
    flightOnly.final_response.transport.flights_status = "available";
    flightOnly.final_response.transport.trains_status = "skipped";
    flightOnly.final_response.transport.buses_status = "skipped";
  }
  const transportHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, {
      planResult: flightOnly,
      initialTab: "transport",
    })
  );
  assert.match(transportHtml, /Flight AI-881/);
  assert.match(transportHtml, /Live Fare/);
  assert.doesNotMatch(transportHtml, /Trains: skipped/);
  assert.doesNotMatch(transportHtml, /Buses: skipped/);

  // 3. Stays & Places tab renders accommodations, activities, and booking reference links
  const staysHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, {
      planResult: response,
      initialTab: "stays",
    })
  );
  assert.match(staysHtml, /Palm Resort Goa/);
  assert.match(staysHtml, /Baga Beach/);
  assert.match(staysHtml, /https:\/\/flights\.example\.com\/del-goi/);

  // 4. Itinerary & Budget tabs render day schedule and cost breakdown
  const itineraryHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, {
      planResult: response,
      initialTab: "itinerary",
    })
  );
  assert.match(itineraryHtml, /09:00.*11:00/);
  assert.match(itineraryHtml, /Clear sky, 31°C/);

  const budgetHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, {
      planResult: response,
      initialTab: "budget",
    })
  );
  assert.match(budgetHtml, /Consider Rail Alternative/);
  assert.match(budgetHtml, /Pending quotes for: accommodation, activities/);

  // 5. Map tab renders interactive coordinate visualization or OpenStreetMap link
  const mapHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, {
      planResult: response,
      initialTab: "map",
    })
  );
  assert.match(mapHtml, /OpenStreetMap/);
});

test("TripPlanResults handles unavailable and failed workflows without technical noise", () => {
  const failed = makeCompleteResponse({
    status: "failed",
    phase: "phase_5_failed",
    workflow_steps: [
      { id: "hotel_research_agent", label: "Hotel discovery", status: "skipped" },
      { id: "itinerary_agent", label: "Itinerary synthesis", status: "failed" },
    ],
  });
  failed.final_response!.workflow_status = "failed";
  failed.final_response!.hotels = {
    status: "skipped",
    supports_live_pricing: false,
    supports_live_availability: false,
    accommodations: [],
    total_found: 0,
    attribution: null,
    notes: [],
  };
  failed.final_response!.destination_activities = {
    status: "failed",
    destination: "Goa",
    activities: [],
    total_found: 0,
    attribution: null,
    notes: [],
  };
  failed.final_response!.itinerary = {
    status: "unavailable",
    trip_duration_days: 3,
    days: [],
    notes: [],
  };
  failed.final_response!.warnings = ["[itinerary_agent] Destination service failed."];
  failed.final_response!.unavailable_sections = [
    { section: "itinerary", status: "unavailable", reason: "Missing destination data." },
  ];

  const html = renderToStaticMarkup(
    React.createElement(TripPlanResults, {
      planResult: failed,
      initialTab: "itinerary",
    })
  );

  assert.match(html, /Unable to Complete/);
  assert.match(html, /We couldn’t finish building your plan\./);
  assert.match(html, /Itinerary Schedule Unavailable/);
  assert.doesNotMatch(html, /\[itinerary_agent\]/);
  assert.doesNotMatch(html, /Recommended Stays/);
  assert.doesNotMatch(html, /Workflow Execution Pipeline/);
});

test("CSS stylesheet retains responsive breakpoints for mobile and tablet layouts", () => {
  const cssPath = path.resolve(process.cwd(), "src", "styles", "global.css");
  const css = fs.readFileSync(cssPath, "utf8");
  assert.match(css, /@media \(max-width: 900px\)/);
  assert.match(css, /@media \(max-width: 720px\)/);
  assert.match(css, /\.tm-item-grid\s*\{\s*grid-template-columns:\s*1fr;/);
  assert.match(css, /\.tm-result-meta-grid\s*\{\s*grid-template-columns:\s*1fr;/);
});

test("TripPlanResults renders initialized, completed_with_warnings, unconverted_totals, and fetchTravelPlanById 404 safely", async () => {
  const warnResp = makeCompleteResponse({
    status: "completed_with_warnings",
    phase: "phase_5_completed_with_warnings",
  });
  warnResp.final_response!.workflow_status = "completed_with_warnings";
  warnResp.final_response!.budget.unconverted_totals = { USD: 240 };

  const warnHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, { planResult: warnResp, initialTab: "budget" })
  );
  assert.match(warnHtml, /Plan Ready • Some Estimates/);
  assert.match(warnHtml, /Additional foreign-currency amounts/);
  assert.match(warnHtml, /\$240|USD 240/);

  const initResp = makeCompleteResponse({
    status: "initialized",
    phase: "phase_1_initialized",
    final_response: null,
  });
  const initHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, { planResult: initResp })
  );
  assert.match(initHtml, /In Progress/);
  assert.doesNotMatch(initHtml, /Transport Options/);

  const origFetch = globalThis.fetch;
  globalThis.fetch = (async () =>
    new Response(JSON.stringify({ detail: "Trip request 'missing_id' was not found." }), {
      status: 404,
      headers: { "Content-Type": "application/json" },
    })) as typeof fetch;

  try {
    await assert.rejects(
      () => fetchTravelPlanById("missing_id"),
      (err: unknown) => {
        assert.ok(err instanceof TripApiError);
        assert.equal(err.status, 404);
        assert.match(err.message, /missing_id/);
        return true;
      }
    );
  } finally {
    globalThis.fetch = origFetch;
  }
});

function makeSampleIntent(incomplete = false): TravelIntent {
  return {
    source: { status: "extracted", value: "Delhi" },
    destination: { status: "extracted", value: "Goa" },
    departure_date: incomplete
      ? { status: "unresolved", value: null, raw_text: "next month" }
      : { status: "extracted", value: "2026-12-20" },
    return_date: incomplete
      ? { status: "missing", value: null }
      : { status: "extracted", value: "2026-12-22" },
    trip_duration_days: { status: "extracted", value: 3 },
    travelers: { status: "extracted", value: 2 },
    total_budget: { status: "extracted", value: 50000 },
    currency: { status: "extracted", value: "INR" },
    transport_preference: { status: "unspecified", value: null },
    include_hotel_recommendations: { status: "unspecified", value: null },
    travel_preferences: { status: "extracted", value: ["Beaches", "Sightseeing"] },
    interests_and_activities: { status: "unspecified", value: null },
    accommodation_preferences: { status: "unspecified", value: null },
    constraints: { status: "unspecified", value: null },
  };
}

test("Phase 6 API clients cover intent extraction, preview, clarification continuity, and error states", async () => {
  const origFetch = globalThis.fetch;
  const incompleteIntent = makeSampleIntent(true);
  const readyIntent = makeSampleIntent(false);

  const intentPayload: TravelIntentResponse = {
    request_id: "intent_abc123",
    status: "incomplete",
    provider: "gemini",
    model_id: "gemini-2.5-flash",
    fallback_used: false,
    created_at: "2026-12-07T12:00:00Z",
    extracted_intent: incompleteIntent,
    missing_required_fields: ["departure_date"],
    unresolved_fields: ["departure_date"],
    unspecified_fields: ["transport_preference"],
    warnings: ["Field 'departure_date' ('next month') could not be resolved."],
    error: null,
  };

  const sessionPayload: ClarificationSessionResponse = {
    session_id: "clarify_sess99",
    status: "collecting",
    provider: "groq",
    model_id: "llama-3.3-70b-versatile",
    fallback_used: true,
    original_query: "Delhi to Goa next month for 2 under ₹50,000",
    accumulated_intent: incompleteIntent,
    conversation_history: [
      {
        role: "user",
        content: "Delhi to Goa next month for 2 under ₹50,000",
        timestamp: "2026-12-07T12:00:00Z",
      },
      {
        role: "assistant",
        content: "What specific departure date (YYYY-MM-DD) would you like?",
        target_field: "departure_date",
        timestamp: "2026-12-07T12:00:01Z",
      },
    ],
    current_question: {
      target_field: "departure_date",
      question: "What specific departure date (YYYY-MM-DD) would you like?",
      reason: "unresolved",
    },
    missing_required_fields: ["departure_date"],
    unresolved_fields: ["departure_date"],
    unspecified_fields: [],
    ready: false,
    travel_request: null,
    preserved_context: {
      trip_duration_days: 3,
      interests_and_activities: [],
      accommodation_preferences: [],
      constraints: [],
    },
    date_resolution: {
      reference_date: null,
      departure_date: null,
      departure_status: "unresolved",
      return_date: null,
      return_status: "missing",
      trip_duration_days: 3,
      clarification_required: true,
      clarification_reason: "Ambiguous 'next month'",
    },
    warnings: [],
    validation_errors: {},
    created_at: "2026-12-07T12:00:00Z",
    updated_at: "2026-12-07T12:00:01Z",
    expires_at: "2026-12-07T12:30:00Z",
  };

  const readySession: ClarificationSessionResponse = {
    ...sessionPayload,
    status: "ready",
    ready: true,
    accumulated_intent: readyIntent,
    current_question: null,
    missing_required_fields: [],
    unresolved_fields: [],
    travel_request: SAMPLE_PAYLOAD,
  };

  const previewPayload: TravelIntentPreviewResponse = {
    request_id: "preview_001",
    status: "ready",
    ready: true,
    created_at: "2026-12-07T12:01:00Z",
    travel_request: SAMPLE_PAYLOAD,
    mapped_fields: { ...SAMPLE_PAYLOAD },
    preserved_context: sessionPayload.preserved_context,
    date_resolution: {
      ...sessionPayload.date_resolution,
      departure_date: "2026-12-20",
      departure_status: "explicit",
      return_date: "2026-12-22",
      return_status: "explicit",
      clarification_required: false,
      clarification_reason: null,
    },
    missing_required_fields: [],
    unresolved_fields: [],
    unspecified_fields: [],
    warnings: [],
    clarification_requirements: [],
    validation_errors: {},
  };

  try {
    globalThis.fetch = (async (url: string | URL | Request, init?: RequestInit) => {
      const target = String(url);
      if (target.endsWith("/api/trips/intent")) {
        return new Response(JSON.stringify(intentPayload), { status: 200 });
      }
      if (target.endsWith("/api/trips/intent/preview")) {
        return new Response(JSON.stringify(previewPayload), { status: 200 });
      }
      if (target.endsWith("/api/trips/clarification") && init?.method === "POST") {
        return new Response(JSON.stringify(sessionPayload), { status: 201 });
      }
      if (target.endsWith("/api/trips/clarification/clarify_sess99/reply")) {
        return new Response(JSON.stringify(readySession), { status: 200 });
      }
      if (target.endsWith("/api/trips/clarification/clarify_sess99") && (!init?.method || init.method === "GET")) {
        return new Response(JSON.stringify(sessionPayload), { status: 200 });
      }
      if (target.endsWith("/api/trips/clarification/clarify_expired/reply")) {
        return new Response(
          JSON.stringify({
            ...sessionPayload,
            session_id: "clarify_expired",
            status: "expired",
            message: "Clarification session has expired.",
          }),
          { status: 410 }
        );
      }
      return new Response(
        JSON.stringify({ message: "All cloud LLM providers unavailable." }),
        { status: 503 }
      );
    }) as typeof fetch;

    const extracted = await extractTravelIntent({ query: "Delhi to Goa next month" });
    assert.equal(extracted.provider, "gemini");
    assert.equal(extracted.status, "incomplete");

    const preview = await previewTravelIntent({ intent: readyIntent });
    assert.equal(preview.ready, true);
    assert.equal(preview.travel_request?.destination, "Goa (GOI)");

    const started = await startClarificationSession({ query: "Delhi to Goa next month" });
    assert.equal(started.session_id, "clarify_sess99");
    assert.equal(started.status, "collecting");

    const fetched = await fetchClarificationSession("clarify_sess99");
    assert.equal(fetched.session_id, "clarify_sess99");

    const replied = await replyClarificationSession("clarify_sess99", { answer: "2026-12-20" });
    assert.equal(replied.ready, true);
    assert.equal(replied.travel_request?.destination, "Goa (GOI)");

    await assert.rejects(
      () => replyClarificationSession("clarify_expired", { answer: "2026-12-20" }),
      (err: unknown) => {
        assert.ok(err instanceof TripApiError);
        assert.equal(err.status, 410);
        assert.match(err.message, /expired/i);
        return true;
      }
    );
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("Phase 6 modification API clients cover preview, confirmation execution, history, and failures", async () => {
  const origFetch = globalThis.fetch;
  const v2Plan = makeCompleteResponse({
    request_id: "trip_v2_999",
    trip_duration_days: 5,
    normalized_request: { ...SAMPLE_PAYLOAD, return_date: "2026-12-24" },
  });

  const modPreview: TripModificationResponse = {
    modification_id: "mod_001",
    original_request_id: "trip_abc12345",
    parent_request_id: "trip_abc12345",
    resulting_request_id: null,
    version: 1,
    status: "ready",
    ready_to_execute: true,
    original_request: SAMPLE_PAYLOAD,
    modification: {
      source: { status: "unchanged", value: null },
      destination: { status: "unchanged", value: null },
      departure_date: { status: "unchanged", value: null },
      return_date: { status: "changed", value: "2026-12-24" },
      trip_duration_days: { status: "changed", value: 5 },
      duration_delta_days: { status: "changed", value: 2 },
      travelers: { status: "unchanged", value: null },
      total_budget: { status: "unchanged", value: null },
      currency: { status: "unchanged", value: null },
      transport_preference: { status: "unchanged", value: null },
      include_hotel_recommendations: { status: "unchanged", value: null },
      travel_preferences: { status: "unchanged", value: null },
      interests_and_activities: { status: "unchanged", value: null },
      accommodation_preferences: { status: "unchanged", value: null },
      constraints: { status: "unchanged", value: null },
      budget_optimization_requested: false,
    },
    changed_fields: ["return_date", "trip_duration_days"],
    changes: [
      { field: "return_date", previous_value: "2026-12-22", new_value: "2026-12-24" },
      { field: "trip_duration_days", previous_value: 3, new_value: 5 },
    ],
    unchanged_fields: ["source", "destination", "travelers", "total_budget"],
    unresolved_instructions: [],
    conflicting_instructions: [],
    clarification_question: null,
    clarification_requirements: [],
    updated_request_preview: { ...SAMPLE_PAYLOAD, return_date: "2026-12-24" },
    updated_plan: null,
    preserved_context: {
      trip_duration_days: 5,
      interests_and_activities: [],
      accommodation_preferences: [],
      constraints: [],
    },
    warnings: [],
    validation_errors: {},
    modification_history: [],
    created_at: "2026-12-07T12:10:00Z",
  };

  const modExecuted: TripModificationResponse = {
    ...modPreview,
    status: "completed",
    resulting_request_id: "trip_v2_999",
    version: 2,
    updated_plan: v2Plan,
    modification_history: [
      {
        modification_id: "mod_001",
        timestamp: "2026-12-07T12:10:30Z",
        original_request_id: "trip_abc12345",
        parent_request_id: "trip_abc12345",
        resulting_request_id: "trip_v2_999",
        version: 2,
        status: "completed",
        message: "Extend it by two days.",
        changed_fields: ["return_date", "trip_duration_days"],
        changes: modPreview.changes,
        summary: "Created trip version 2 (trip_v2_999).",
      },
    ],
  };

  try {
    globalThis.fetch = (async (url: string | URL | Request, init?: RequestInit) => {
      const target = String(url);
      if (target.endsWith("/modify/preview")) {
        return new Response(JSON.stringify(modPreview), { status: 200 });
      }
      if (target.endsWith("/modify") && init?.method === "POST") {
        const body = JSON.parse(String(init.body));
        assert.equal(body.confirmed, true);
        return new Response(JSON.stringify(modExecuted), { status: 200 });
      }
      if (target.endsWith("/modifications")) {
        return new Response(JSON.stringify(modExecuted.modification_history), { status: 200 });
      }
      return new Response(JSON.stringify({ message: "Not found" }), { status: 404 });
    }) as typeof fetch;

    const preview = await previewTripModification("trip_abc12345", {
      message: "Extend it by two days.",
    });
    assert.equal(preview.ready_to_execute, true);
    assert.equal(preview.updated_request_preview?.return_date, "2026-12-24");

    const executed = await executeTripModification("trip_abc12345", {
      confirmed: true,
      modified_request: preview.updated_request_preview,
      message: "Extend it by two days.",
    });
    assert.equal(executed.version, 2);
    assert.equal(executed.resulting_request_id, "trip_v2_999");

    const history = await fetchTripModificationHistory("trip_abc12345");
    assert.equal(history.length, 1);
    assert.equal(history[0].resulting_request_id, "trip_v2_999");
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("Conversational AI assistant and TripModificationPanel render intent, clarification, preview confirmation, versions, and history", () => {
  // Plan Trip renders the Structured Form directly without Conversational AI switcher
  const formHtml = renderToStaticMarkup(React.createElement(TravelPlanningForm));
  assert.doesNotMatch(formHtml, />Conversational AI</);
  assert.doesNotMatch(formHtml, /Qwen3/i);

  // Floating TripMate Buddy renders General and Trip with Agent modes
  const buddyHtml = renderToStaticMarkup(
    React.createElement(TripMateBuddy, { defaultOpen: true })
  );
  assert.match(buddyHtml, /TripMate Buddy/);
  assert.match(buddyHtml, />General</);
  assert.match(buddyHtml, />Trip with Agent</);
  assert.doesNotMatch(buddyHtml, /Qwen3/i);

  // Assistant with ready confirmation state renders extracted fields, session ID, and confirmation buttons
  const readySession: ClarificationSessionResponse = {
    session_id: "clarify_ui_42",
    status: "ready",
    provider: "gemini",
    model_id: "gemini-2.5-flash",
    original_query: "Plan a 3-day beach trip from Delhi to Goa",
    accumulated_intent: makeSampleIntent(false),
    conversation_history: [
      { role: "user", content: "Plan a 3-day trip from Delhi to Goa", timestamp: "2026-12-07T12:00:00Z" },
      { role: "assistant", content: "What date would you like to depart?", target_field: "departure_date", timestamp: "2026-12-07T12:00:01Z" },
      { role: "user", content: "2026-12-20", target_field: "departure_date", timestamp: "2026-12-07T12:00:02Z" },
    ],
    current_question: null,
    missing_required_fields: [],
    unresolved_fields: [],
    unspecified_fields: [],
    ready: true,
    travel_request: SAMPLE_PAYLOAD,
    preserved_context: {
      trip_duration_days: 3,
      interests_and_activities: [],
      accommodation_preferences: [],
      constraints: [],
    },
    date_resolution: {
      reference_date: null,
      departure_date: "2026-12-20",
      departure_status: "explicit",
      return_date: "2026-12-22",
      return_status: "explicit",
      trip_duration_days: 3,
      clarification_required: false,
      clarification_reason: null,
    },
    warnings: [],
    validation_errors: {},
    created_at: "2026-12-07T12:00:00Z",
    updated_at: "2026-12-07T12:00:02Z",
    expires_at: "2026-12-07T12:30:00Z",
  };

  const assistantHtml = renderToStaticMarkup(
    React.createElement(NaturalLanguageTripAssistant, {
      onPlanGenerated: () => undefined,
      onPopulateForm: () => undefined,
      initialSession: readySession,
    })
  );
  assert.match(assistantHtml, /clarify_ui_42/);
  assert.match(assistantHtml, /Extracted Travel Intent/);
  assert.match(assistantHtml, /Structured Request Preview — Confirm Before Planning/);
  assert.match(assistantHtml, /Confirm &amp; Generate Trip Plan/);
  assert.match(assistantHtml, /Edit in Structured Form/);

  // Results with modification chat, version pills (v1 Original -> v2), preview diff, and history
  const v1 = makeCompleteResponse({ request_id: "trip_v1_orig" });
  const v2 = makeCompleteResponse({
    request_id: "trip_v2_mod",
    trip_duration_days: 5,
    normalized_request: { ...SAMPLE_PAYLOAD, return_date: "2026-12-24" },
  });
  const modPreview: TripModificationResponse = {
    modification_id: "mod_ui_1",
    original_request_id: "trip_v1_orig",
    parent_request_id: "trip_v1_orig",
    resulting_request_id: null,
    version: 1,
    status: "ready",
    ready_to_execute: true,
    original_request: SAMPLE_PAYLOAD,
    modification: {
      source: { status: "unchanged", value: null },
      destination: { status: "unchanged", value: null },
      departure_date: { status: "unchanged", value: null },
      return_date: { status: "changed", value: "2026-12-24" },
      trip_duration_days: { status: "changed", value: 5 },
      duration_delta_days: { status: "changed", value: 2 },
      travelers: { status: "unchanged", value: null },
      total_budget: { status: "unchanged", value: null },
      currency: { status: "unchanged", value: null },
      transport_preference: { status: "unchanged", value: null },
      include_hotel_recommendations: { status: "unchanged", value: null },
      travel_preferences: { status: "unchanged", value: null },
      interests_and_activities: { status: "unchanged", value: null },
      accommodation_preferences: { status: "unchanged", value: null },
      constraints: { status: "unchanged", value: null },
      budget_optimization_requested: false,
    },
    changed_fields: ["return_date"],
    changes: [{ field: "return_date", previous_value: "2026-12-22", new_value: "2026-12-24" }],
    unchanged_fields: ["source", "destination"],
    unresolved_instructions: [],
    conflicting_instructions: [],
    clarification_question: null,
    clarification_requirements: [],
    updated_request_preview: { ...SAMPLE_PAYLOAD, return_date: "2026-12-24" },
    updated_plan: null,
    preserved_context: {
      trip_duration_days: 5,
      interests_and_activities: [],
      accommodation_preferences: [],
      constraints: [],
    },
    warnings: [],
    validation_errors: {},
    modification_history: [],
    created_at: "2026-12-07T12:15:00Z",
  };

  const resultsWithModHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, {
      planResult: v2,
      versions: [v1, v2],
      activeVersionNumber: 2,
      originalRequestId: "trip_v1_orig",
      onSelectVersion: () => undefined,
      initialModificationPreview: modPreview,
      modificationHistory: [
        {
          modification_id: "mod_ui_0",
          timestamp: "2026-12-07T12:10:00Z",
          original_request_id: "trip_v1_orig",
          parent_request_id: "trip_v1_orig",
          resulting_request_id: "trip_v2_mod",
          version: 2,
          status: "completed",
          message: "Extend it by two days.",
          changed_fields: ["return_date", "trip_duration_days"],
          changes: [{ field: "return_date", previous_value: "2026-12-22", new_value: "2026-12-24" }],
          summary: "Version 2 created.",
        },
      ],
    })
  );

  assert.match(resultsWithModHtml, /Modify This Trip via Chat/);
  assert.doesNotMatch(resultsWithModHtml, /Qwen3/i);
  assert.match(resultsWithModHtml, /v1 \(Original\)/);
  assert.match(resultsWithModHtml, /v2/);
  assert.match(resultsWithModHtml, /Confirm &amp; Apply Modification/);
  assert.match(resultsWithModHtml, /2026-12-22.*2026-12-24/);
  assert.match(resultsWithModHtml, /Modification History \(1\)/);
  assert.match(resultsWithModHtml, /Extend it by two days\./);
});

test("TravelProfilePanel renders empty, loading, editable, saved, and error states", () => {
  // 1. Empty state when user has no profile
  const emptyHtml = renderToStaticMarkup(
    React.createElement(TravelProfilePanel, {
      profile: null,
      onProfileChange: () => undefined,
      onProfileCleared: () => undefined,
    })
  );
  assert.match(emptyHtml, /No Travel Profile Saved Yet/);
  assert.match(emptyHtml, /Create Travel Profile/);
  assert.match(emptyHtml, /Load Profile/);

  // 2. Loading state
  const loadingHtml = renderToStaticMarkup(
    React.createElement(TravelProfilePanel, {
      profile: null,
      isLoading: true,
      onProfileChange: () => undefined,
      onProfileCleared: () => undefined,
    })
  );
  assert.match(loadingHtml, /Retrieving travel profile/);

  // 3. Editable profile with saved preferences, success message, and error banner
  const sampleProfile: UserTravelProfile = {
    profile_id: "prof_meera_1",
    display_name: "Meera",
    preferred_travel_types: ["Beaches", "Local Food"],
    preferred_destinations: ["Goa", "Kyoto"],
    budget_range: { min_amount: 15000, max_amount: 50000 },
    preferred_currency: "INR",
    preferred_transport_modes: ["train"],
    accommodation_preferences: {
      preferred_types: ["Boutique Hotel"],
      preferred_amenities: ["Breakfast included"],
      include_hotel_recommendations: true,
      notes: "Quiet street near beach",
    },
    interests_and_activities: ["Night markets", "Kayaking"],
    dietary_preferences: ["Vegetarian"],
    accessibility_preferences: ["Step-free access"],
    preferred_trip_pace: "relaxed",
    travel_style: "mid_range",
    created_at: "2026-12-07T10:00:00Z",
    updated_at: "2026-12-07T10:05:00Z",
    version: 2,
  };

  const summaryHtml = renderToStaticMarkup(
    React.createElement(TravelProfilePanel, {
      profile: sampleProfile,
      initialSuccess: "Travel profile saved (v2).",
      initialError: "Maximum budget must be greater than or equal to minimum budget.",
      onProfileChange: () => undefined,
      onProfileCleared: () => undefined,
      onNavigateToPlanner: () => undefined,
    })
  );
  assert.match(summaryHtml, /Meera/);
  assert.match(summaryHtml, /ID: prof_meera_1/);
  assert.match(summaryHtml, /Edit Profile/);
  assert.match(summaryHtml, /Travel profile saved \(v2\)\./);
  assert.match(summaryHtml, /Maximum budget must be greater than or equal to minimum budget\./);
  assert.match(summaryHtml, /Goa/);
  assert.match(summaryHtml, /Kyoto/);
  assert.match(summaryHtml, /Breakfast included/);
  assert.match(summaryHtml, /Vegetarian/);
  assert.match(summaryHtml, /Step-free access/);

  const editorHtml = renderToStaticMarkup(
    React.createElement(TravelProfilePanel, {
      profile: sampleProfile,
      defaultEditing: true,
      onProfileChange: () => undefined,
      onProfileCleared: () => undefined,
      onNavigateToPlanner: () => undefined,
    })
  );
  assert.match(editorHtml, /Save Profile Preferences/);
});

test("TravelProfile API client and non-overwriting trip preparation integration", async () => {
  const sampleProfile: UserTravelProfile = {
    profile_id: "prof_api_99",
    display_name: "Aarav",
    preferred_travel_types: ["Beaches", "Local Food"],
    preferred_destinations: ["Goa"],
    budget_range: { min_amount: 20000, max_amount: 45000 },
    preferred_currency: "USD",
    preferred_transport_modes: ["train"],
    accommodation_preferences: {
      preferred_types: ["Resort"],
      preferred_amenities: ["Wi-Fi"],
      include_hotel_recommendations: false,
      notes: null,
    },
    interests_and_activities: ["Seafood"],
    dietary_preferences: ["Halal"],
    accessibility_preferences: [],
    preferred_trip_pace: "relaxed",
    travel_style: "mid_range",
    created_at: "2026-12-07T10:00:00Z",
    updated_at: "2026-12-07T10:00:00Z",
    version: 1,
  };

  const originalFetch = globalThis.fetch;
  try {
    // 1. Profile API client CRUD + 422 validation error propagation
    globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";

      if (url.endsWith("/api/profiles") && method === "POST") {
        const res: TravelProfileResponse = {
          profile: sampleProfile,
          has_saved_preferences: true,
          message: "Travel profile created.",
        };
        return new Response(JSON.stringify(res), {
          status: 201,
          headers: { "Content-Type": "application/json" },
        });
      }

      if (url.endsWith("/api/profiles/prof_api_99") && method === "GET") {
        const res: TravelProfileResponse = {
          profile: sampleProfile,
          has_saved_preferences: true,
          message: "Travel profile retrieved.",
        };
        return new Response(JSON.stringify(res), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }

      if (url.endsWith("/api/profiles/prof_api_99") && method === "PATCH") {
        const body = JSON.parse(String(init?.body ?? "{}"));
        if (body.budget_range?.max_amount === 1) {
          return new Response(
            JSON.stringify({
              message: "Maximum budget must be greater than or equal to minimum budget.",
              errors: {
                "budget_range.max_amount":
                  "Maximum budget must be greater than or equal to minimum budget.",
              },
            }),
            { status: 422, headers: { "Content-Type": "application/json" } }
          );
        }
        const updatedRes: TravelProfileResponse = {
          profile: { ...sampleProfile, ...body, version: 2 },
          has_saved_preferences: true,
          message: "Travel profile updated.",
        };
        return new Response(JSON.stringify(updatedRes), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }

      if (url.endsWith("/api/profiles/prof_api_99") && method === "DELETE") {
        return new Response(
          JSON.stringify({
            deleted: true,
            profile_id: "prof_api_99",
            message: "Travel profile deleted.",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      }

      return new Response(JSON.stringify({ message: "Not found" }), { status: 404 });
    }) as typeof fetch;

    const created = await createTravelProfile({ profile_id: "prof_api_99" });
    assert.equal(created.profile.profile_id, "prof_api_99");
    const fetched = await fetchTravelProfile("prof_api_99");
    assert.equal(fetched.profile.preferred_currency, "USD");
    const updated = await updateTravelProfile("prof_api_99", { preferred_trip_pace: "packed" });
    assert.equal(updated.profile.version, 2);

    await assert.rejects(
      () => updateTravelProfile("prof_api_99", { budget_range: { max_amount: 1 } }),
      (err: unknown) =>
        err instanceof TripApiError &&
        err.status === 422 &&
        Boolean(err.fieldErrors["budget_range.max_amount"])
    );

    const deleted = await deleteTravelProfile("prof_api_99");
    assert.equal(deleted.deleted, true);

    // 2. Non-overwriting form helper preserves user-entered fields
    const uneditedFill = mergeProfileIntoFormDraft(
      {
        destination: "",
        currency: "INR",
        selectedPreferences: [],
        transportPreference: "any",
        includeHotels: true,
      },
      sampleProfile,
      {}
    );
    assert.equal(uneditedFill.nextDraft.currency, "USD");
    assert.equal(uneditedFill.nextDraft.transportPreference, "train");
    assert.deepEqual(uneditedFill.nextDraft.selectedPreferences, ["Beaches", "Local Food"]);
    assert.equal(uneditedFill.nextDraft.includeHotels, false);

    const userEditedPriority = mergeProfileIntoFormDraft(
      {
        destination: "Manali",
        currency: "EUR",
        selectedPreferences: ["Adventure"],
        transportPreference: "flight",
        includeHotels: true,
      },
      sampleProfile,
      {
        destination: true,
        currency: true,
        selectedPreferences: true,
        transportPreference: true,
        includeHotels: true,
      }
    );
    assert.equal(userEditedPriority.nextDraft.currency, "EUR");
    assert.equal(userEditedPriority.nextDraft.transportPreference, "flight");
    assert.deepEqual(userEditedPriority.nextDraft.selectedPreferences, ["Adventure"]);
    assert.equal(userEditedPriority.nextDraft.includeHotels, true);
    assert.equal(userEditedPriority.appliedFields.length, 0);

    // 3. TravelPlanningForm renders Profile Context bar cleanly
    const plannerWithProfileHtml = renderToStaticMarkup(
      React.createElement(TravelPlanningForm, {
        activeProfile: sampleProfile,
        useProfileContext: true,
        onToggleProfileContext: () => undefined,
        onOpenProfile: () => undefined,
      })
    );
    assert.match(plannerWithProfileHtml, /Travel Profile Context: Aarav/);
    assert.match(plannerWithProfileHtml, /Apply Profile Defaults/);
    assert.match(plannerWithProfileHtml, /Saved destinations:/);
    assert.match(plannerWithProfileHtml, /Halal/);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("SavedTripsPanel renders empty states, trip cards, version badges, and session continuity", () => {
  const sampleProfile: UserTravelProfile = {
    profile_id: "prof_history_1",
    display_name: "Ananya",
    preferred_travel_types: ["Beaches"],
    preferred_destinations: ["Goa"],
    budget_range: null,
    preferred_currency: "INR",
    preferred_transport_modes: [],
    accommodation_preferences: {
      preferred_types: [],
      preferred_amenities: [],
      include_hotel_recommendations: null,
      notes: null,
    },
    interests_and_activities: [],
    dietary_preferences: [],
    accessibility_preferences: [],
    preferred_trip_pace: null,
    travel_style: null,
    created_at: "2026-12-07T10:00:00Z",
    updated_at: "2026-12-07T10:00:00Z",
    version: 1,
  };

  // 1. No active profile state
  const noProfileHtml = renderToStaticMarkup(
    React.createElement(SavedTripsPanel, {
      activeProfile: null,
      onOpenTripLineage: () => undefined,
      onResumeClarificationSession: () => undefined,
      onNavigateToProfile: () => undefined,
      onNavigateToPlanner: () => undefined,
    })
  );
  assert.match(noProfileHtml, /Select or Create a Travel Profile First/);
  assert.match(noProfileHtml, /Open Travel Profile/);

  // 2. Profile with saved trips & active + expired clarification sessions
  const trips: SavedTripSummary[] = [
    {
      request_id: "trip_hist_v2",
      original_request_id: "trip_hist_v1",
      parent_request_id: "trip_hist_v1",
      profile_id: "prof_history_1",
      version: 2,
      latest_version: 2,
      versions_count: 2,
      status: "completed",
      source: "Delhi (DEL)",
      destination: "Goa (GOI)",
      departure_date: "2026-12-20",
      return_date: "2026-12-24",
      trip_duration_days: 5,
      travelers: 2,
      total_budget: 55000,
      currency: "INR",
      summary_text: "Goa beach trip completed.",
      created_at: "2026-12-07T10:00:00Z",
      updated_at: "2026-12-07T11:00:00Z",
      has_modifications: true,
    },
  ];
  const sessions: ClarificationSessionSummary[] = [
    {
      session_id: "clarify_active_1",
      profile_id: "prof_history_1",
      original_query: "Plan a trip to Jaipur next month",
      status: "collecting",
      ready: false,
      destination: "Jaipur",
      created_at: "2026-12-07T10:00:00Z",
      updated_at: "2026-12-07T10:05:00Z",
      expires_at: "2026-12-07T10:35:00Z",
    },
    {
      session_id: "clarify_expired_2",
      profile_id: "prof_history_1",
      original_query: "Weekend trip to Pune",
      status: "expired",
      ready: false,
      destination: "Pune",
      created_at: "2026-12-06T10:00:00Z",
      updated_at: "2026-12-06T10:35:00Z",
      expires_at: "2026-12-06T10:30:00Z",
    },
  ];

  const historyHtml = renderToStaticMarkup(
    React.createElement(SavedTripsPanel, {
      activeProfile: sampleProfile,
      initialTrips: trips,
      initialSessions: sessions,
      initialNotice: "Deleted 1 saved trip record(s).",
      onOpenTripLineage: () => undefined,
      onResumeClarificationSession: () => undefined,
      onNavigateToProfile: () => undefined,
      onNavigateToPlanner: () => undefined,
    })
  );
  assert.match(historyHtml, /Delhi \(DEL\)[\s\S]*Goa \(GOI\)/);
  assert.doesNotMatch(historyHtml, /tm-dest-cover/);
  assert.match(historyHtml, /v2 \(2 versions\)/);
  assert.match(historyHtml, /2026-12-20 to 2026-12-24/);
  assert.match(historyHtml, /Reopen Trip/);
  assert.match(historyHtml, /Deleted 1 saved trip record\(s\)\./);
  assert.match(historyHtml, /Trip to Jaipur/);
  assert.match(historyHtml, /Resume Session/);
  assert.match(historyHtml, /Expired \(Cannot Resume\)/);
});

test("Phase 7 Step 7.2 history & lineage API clients handle CRUD, profile_id query, and 403 ownership", async () => {
  const originalFetch = globalThis.fetch;
  const sampleV1 = makeCompleteResponse({ request_id: "trip_v1_mem", profile_id: "prof_owner" });

  try {
    globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";

      if (url.includes("/api/trips/plan?profile_id=prof_owner") && method === "POST") {
        return new Response(JSON.stringify(sampleV1), {
          status: 201,
          headers: { "Content-Type": "application/json" },
        });
      }

      if (url.endsWith("/api/profiles/prof_owner/trips") && method === "GET") {
        const res: ProfileTripHistoryResponse = {
          profile_id: "prof_owner",
          trips: [
            {
              request_id: "trip_v1_mem",
              original_request_id: "trip_v1_mem",
              parent_request_id: null,
              profile_id: "prof_owner",
              version: 1,
              latest_version: 1,
              versions_count: 1,
              status: "completed",
              source: "Delhi (DEL)",
              destination: "Goa (GOI)",
              departure_date: "2026-12-20",
              return_date: "2026-12-22",
              trip_duration_days: 3,
              travelers: 2,
              total_budget: 50000,
              currency: "INR",
              summary_text: "Done.",
              created_at: "2026-12-07T10:00:00Z",
              updated_at: "2026-12-07T10:00:00Z",
              has_modifications: false,
            },
          ],
          total_count: 1,
        };
        return new Response(JSON.stringify(res), { status: 200 });
      }

      if (url.endsWith("/api/profiles/prof_owner/trips/trip_v1_mem") && method === "GET") {
        const lineage: TripLineageResponse = {
          original_request_id: "trip_v1_mem",
          active_request_id: "trip_v1_mem",
          profile_id: "prof_owner",
          versions: [sampleV1],
          modification_history: [],
          total_versions: 1,
        };
        return new Response(JSON.stringify(lineage), { status: 200 });
      }

      if (url.endsWith("/api/profiles/other_user/trips/trip_v1_mem") && method === "GET") {
        return new Response(
          JSON.stringify({ detail: "Trip request 'trip_v1_mem' does not belong to profile 'other_user'." }),
          { status: 403 }
        );
      }

      if (
        url.includes("/api/profiles/prof_owner/trips/trip_v1_mem?delete_lineage=true") &&
        method === "DELETE"
      ) {
        return new Response(
          JSON.stringify({
            deleted: true,
            request_id: "trip_v1_mem",
            deleted_request_ids: ["trip_v1_mem"],
            profile_id: "prof_owner",
            message: "Deleted 1 saved trip record(s).",
          }),
          { status: 200 }
        );
      }

      if (url.endsWith("/api/profiles/prof_owner/clarifications") && method === "GET") {
        const res: ProfileClarificationListResponse = {
          profile_id: "prof_owner",
          sessions: [],
          total_count: 0,
        };
        return new Response(JSON.stringify(res), { status: 200 });
      }

      return new Response(JSON.stringify({ message: "Not found" }), { status: 404 });
    }) as typeof fetch;

    const planned = await submitTravelPlanRequest(SAMPLE_PAYLOAD, "prof_owner");
    assert.equal(planned.profile_id, "prof_owner");

    const listed = await fetchProfileTrips("prof_owner");
    assert.equal(listed.total_count, 1);
    assert.equal(listed.trips[0].request_id, "trip_v1_mem");

    const lineage = await fetchProfileTripLineage("prof_owner", "trip_v1_mem");
    assert.equal(lineage.total_versions, 1);

    await assert.rejects(
      () => fetchProfileTripLineage("other_user", "trip_v1_mem"),
      (err: unknown) => err instanceof TripApiError && err.status === 403
    );

    const deleted = await deleteProfileTrip("prof_owner", "trip_v1_mem", true);
    assert.equal(deleted.deleted, true);

    const clarifications = await fetchProfileClarifications("prof_owner");
    assert.equal(clarifications.total_count, 0);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("ExploreRecommendationsPanel renders loading, empty, insufficient_data, error, and populated states", () => {
  // 1. Initial empty prompt without active profile
  const initialEmptyHtml = renderToStaticMarkup(
    React.createElement(ExploreRecommendationsPanel, {
      activeProfile: null,
      onSelectDestinationForTrip: () => undefined,
      onNavigateToProfile: () => undefined,
    })
  );
  assert.match(initialEmptyHtml, /Explore Personalized Recommendations/);
  assert.match(initialEmptyHtml, /Generate Recommendations/);
  assert.match(initialEmptyHtml, /Set Up Travel Profile/);

  // 2. Loading and error states
  const loadingAndErrHtml = renderToStaticMarkup(
    React.createElement(ExploreRecommendationsPanel, {
      activeProfile: null,
      initialLoading: true,
      initialError: "Unable to load personalized recommendations.",
      onSelectDestinationForTrip: () => undefined,
      onNavigateToProfile: () => undefined,
    })
  );
  assert.match(loadingAndErrHtml, /Computing personalized scores/);
  assert.match(loadingAndErrHtml, /Unable to load personalized recommendations\./);

  // 3. Insufficient data state
  const insufficientResponse: RecommendationResponse = {
    recommendation_id: "rec_insuff_1",
    status: "insufficient_data",
    generated_at: "2026-12-07T14:00:00Z",
    profile_id: null,
    active_destination: null,
    sufficiency: {
      has_profile: false,
      has_trip_history: false,
      has_request_preferences: false,
      sufficient_for_personalization: false,
      missing_signals: ["travel_preferences or interests"],
    },
    effective_context: {
      travel_preferences: [],
      interests: [],
      transport_modes: [],
      accommodation_types: [],
      dietary_preferences: [],
      accessibility_preferences: [],
      visited_destinations: [],
      applied_overrides: [],
    },
    destinations: [],
    activities: [],
    accommodations: [],
    suitability_assessment: {
      status: "insufficient_data",
      compatibility_score: null,
      budget_suitability: "No budget provided.",
      travel_style_summary: "Not specified.",
      pace_summary: "Not specified.",
      transport_summary: "Not specified.",
      dietary_and_accessibility_notes: [],
      recommendations: ["Create a Travel Profile."],
    },
    provider_sources: [],
    warnings: [],
    insufficient_data_reasons: [
      "Insufficient personalization signals: save preferences in your Travel Profile.",
    ],
  };

  const insufficientHtml = renderToStaticMarkup(
    React.createElement(ExploreRecommendationsPanel, {
      activeProfile: null,
      initialResponse: insufficientResponse,
      onSelectDestinationForTrip: () => undefined,
      onNavigateToProfile: () => undefined,
    })
  );
  assert.match(insufficientHtml, /Not Enough Personalization Signals Yet/);
  assert.match(insufficientHtml, /Update Travel Profile/);

  // 4. Full populated state with destinations, Geoapify activities & accommodations, suitability
  const completeRecResponse: RecommendationResponse = {
    recommendation_id: "rec_full_2",
    status: "completed",
    generated_at: "2026-12-07T14:05:00Z",
    profile_id: "prof_exp_1",
    active_destination: "Goa",
    sufficiency: {
      has_profile: true,
      has_trip_history: true,
      has_request_preferences: true,
      sufficient_for_personalization: true,
      missing_signals: [],
    },
    effective_context: {
      profile_id: "prof_exp_1",
      active_destination: "Goa",
      travel_preferences: ["Beaches", "Local Food"],
      interests: ["Seafood"],
      budget_amount: 40000,
      budget_range_min: 20000,
      budget_range_max: 60000,
      currency: "INR",
      transport_modes: ["flight"],
      travel_style: "mid_range",
      preferred_trip_pace: "relaxed",
      accommodation_types: ["Boutique Hotel"],
      dietary_preferences: ["Vegetarian"],
      accessibility_preferences: ["Step-free access"],
      visited_destinations: ["Goa"],
      applied_overrides: [],
    },
    destinations: [
      {
        destination: "Goa",
        country_or_region: "India · West Coast",
        match_score: 92,
        score_breakdown: [
          { factor: "travel_preferences", points: 40, reason: "Matches 2/2 travel types." },
        ],
        matched_preferences: ["Beaches", "Local Food"],
        previously_visited: true,
        explanation: "Matches Beaches and Local Food with relaxed coastal pace.",
        suitability_tags: ["Previously Visited", "Style: mid_range"],
        source_attribution: "TripMate Preference & Trip History Matcher",
      },
    ],
    activities: [
      {
        name: "Palolem Sunset Beach",
        place_id: "poi_goa_1",
        category: "beach",
        address: "South Goa",
        opening_hours: "06:00-22:00",
        website: "https://palolem.example.com",
        distance_meters: 900,
        match_score: 88,
        score_breakdown: [{ factor: "category_match", points: 40, reason: "Beach preference match." }],
        matched_preferences: ["Beaches"],
        explanation: "Verified coastal attraction matching Beaches preference.",
        provider_id: "geoapify",
        data_kind: "static_reference",
        retrieved_at: "2026-12-07T14:05:00Z",
      },
    ],
    accommodations: [
      {
        name: "Calangute Boutique Inn",
        place_id: "acc_goa_1",
        category: "accommodation.hotel",
        address: "Calangute, Goa",
        website: null,
        distance_meters: 1400,
        match_score: 84,
        score_breakdown: [{ factor: "accommodation_type", points: 30, reason: "Boutique stay match." }],
        matched_preferences: ["Boutique Hotel"],
        explanation: "Boutique property near city center (no live rates claimed).",
        provider_id: "geoapify",
        data_kind: "static_reference",
        is_bookable: false,
        price_available: false,
        supports_live_pricing: false,
        retrieved_at: "2026-12-07T14:05:00Z",
      },
    ],
    suitability_assessment: {
      status: "aligned",
      compatibility_score: 85,
      budget_suitability: "Request budget (40,000 INR) fits inside saved range (20,000–60,000 INR).",
      travel_style_summary: "Active travel style: mid range.",
      pace_summary: "Preferred pace is 'relaxed'.",
      transport_summary: "Transport preference(s): flight.",
      dietary_and_accessibility_notes: ["Dietary: Vegetarian", "Accessibility: Step-free access"],
      recommendations: [],
    },
    provider_sources: [
      {
        domain: "destination_activities",
        provider_id: "geoapify",
        data_kind: "static_reference",
        retrieved_at: "2026-12-07T14:05:00Z",
        attribution: "© OpenStreetMap contributors",
        status: "available",
      },
    ],
    warnings: [],
    insufficient_data_reasons: [],
  };

  const fullHtml = renderToStaticMarkup(
    React.createElement(ExploreRecommendationsPanel, {
      activeProfile: null,
      initialResponse: completeRecResponse,
      onSelectDestinationForTrip: () => undefined,
      onNavigateToProfile: () => undefined,
    })
  );
  assert.match(fullHtml, /Travel-Style &amp; Budget Compatibility/);
  assert.match(fullHtml, /85% Compatible/);
  assert.match(fullHtml, /92% Match/);
  assert.match(fullHtml, /Previously Visited/);
  assert.match(fullHtml, /Plan Trip Here/);
  assert.match(fullHtml, /Palolem Sunset Beach/);
  assert.match(fullHtml, /Calangute Boutique Inn/);
  assert.match(fullHtml, /Price &amp; availability not live/);
  assert.doesNotMatch(fullHtml, /Data Sources &amp; Freshness/);
});

test("Personalized recommendations API clients handle POST, GET profile, and 404 errors", async () => {
  const originalFetch = globalThis.fetch;
  const mockRec: RecommendationResponse = {
    recommendation_id: "rec_api_test",
    status: "completed",
    generated_at: "2026-12-07T14:10:00Z",
    profile_id: "prof_1",
    active_destination: "Goa",
    sufficiency: {
      has_profile: true,
      has_trip_history: false,
      has_request_preferences: true,
      sufficient_for_personalization: true,
      missing_signals: [],
    },
    effective_context: {
      profile_id: "prof_1",
      active_destination: "Goa",
      travel_preferences: ["Beaches"],
      interests: [],
      transport_modes: [],
      accommodation_types: [],
      dietary_preferences: [],
      accessibility_preferences: [],
      visited_destinations: [],
      applied_overrides: [],
    },
    destinations: [],
    activities: [],
    accommodations: [],
    suitability_assessment: {
      status: "aligned",
      compatibility_score: 80,
      budget_suitability: "Aligned",
      travel_style_summary: "Mid-range",
      pace_summary: "Balanced",
      transport_summary: "Any",
      dietary_and_accessibility_notes: [],
      recommendations: [],
    },
    provider_sources: [],
    warnings: [],
    insufficient_data_reasons: [],
  };

  try {
    globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/api/recommendations") && method === "POST") {
        return new Response(JSON.stringify(mockRec), { status: 200 });
      }
      if (url.includes("/api/recommendations/profile/prof_1") && method === "GET") {
        return new Response(JSON.stringify(mockRec), { status: 200 });
      }
      return new Response(JSON.stringify({ detail: "Travel profile 'missing' was not found." }), {
        status: 404,
      });
    }) as typeof fetch;

    const postRes = await fetchPersonalizedRecommendations({
      destination: "Goa",
      travel_preferences: ["Beaches"],
    });
    assert.equal(postRes.recommendation_id, "rec_api_test");

    const getRes = await fetchProfileRecommendations("prof_1", "Goa");
    assert.equal(getRes.profile_id, "prof_1");

    await assert.rejects(
      () => fetchProfileRecommendations("missing"),
      (err: unknown) => err instanceof TripApiError && err.status === 404
    );
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("dashboardStats computes real per-currency totals, status percentages, and trip overviews without fabrication", () => {
  const emptyStats = computeDashboardTravelStats([], "2026-12-07");
  assert.equal(emptyStats.totalTrips, 0);
  assert.equal(emptyStats.uniqueDestinations.length, 0);
  assert.equal(emptyStats.budgetByCurrency.length, 0);
  assert.equal(emptyStats.statusDistribution.length, 0);
  assert.equal(buildInteractiveTripOverview(null), null);

  const sampleTrips: SavedTripSummary[] = [
    {
      request_id: "t_upcoming_1",
      original_request_id: "t_upcoming_1",
      parent_request_id: null,
      profile_id: "prof_dash",
      version: 2,
      latest_version: 2,
      versions_count: 2,
      status: "completed",
      source: "Delhi (DEL)",
      destination: "Goa (GOI)",
      departure_date: "2026-12-20",
      return_date: "2026-12-24",
      trip_duration_days: 5,
      travelers: 2,
      total_budget: 50000,
      currency: "INR",
      summary_text: "Goa trip completed.",
      created_at: "2026-12-06T10:00:00Z",
      updated_at: "2026-12-07T12:00:00Z",
      has_modifications: true,
    },
    {
      request_id: "t_past_2",
      original_request_id: "t_past_2",
      parent_request_id: null,
      profile_id: "prof_dash",
      version: 1,
      latest_version: 1,
      versions_count: 1,
      status: "completed_with_warnings",
      source: "Mumbai (BOM)",
      destination: "Kyoto",
      departure_date: "2026-11-10",
      return_date: "2026-11-14",
      trip_duration_days: 5,
      travelers: 1,
      total_budget: 1800,
      currency: "USD",
      summary_text: "Kyoto trip finished with warnings.",
      created_at: "2026-11-01T10:00:00Z",
      updated_at: "2026-11-01T10:00:00Z",
      has_modifications: false,
    },
  ];

  const stats = computeDashboardTravelStats(sampleTrips, "2026-12-07");
  assert.equal(stats.totalTrips, 2);
  assert.equal(stats.upcomingCount, 1);
  assert.equal(stats.pastCount, 1);
  assert.equal(stats.totalVersions, 3);
  assert.equal(stats.totalPlannedDays, 10);
  assert.deepEqual(stats.uniqueDestinations, ["Goa (GOI)", "Kyoto"]);
  assert.equal(stats.budgetByCurrency.length, 2);
  assert.equal(stats.budgetByCurrency[0].totalBudget, 50000);
  assert.equal(stats.budgetByCurrency[1].totalBudget, 1800);
  assert.equal(stats.statusDistribution[0].percentage, 50);

  const v1 = makeCompleteResponse({ request_id: "t_upcoming_1" });
  const overview = buildInteractiveTripOverview({
    original_request_id: "t_upcoming_1",
    active_request_id: "t_upcoming_1",
    profile_id: "prof_dash",
    versions: [v1],
    total_versions: 1,
    modification_history: [
      {
        modification_id: "mod_dash_1",
        timestamp: "2026-12-07T11:30:00Z",
        original_request_id: "t_upcoming_1",
        parent_request_id: "t_upcoming_1",
        resulting_request_id: "t_upcoming_1",
        version: 2,
        status: "completed",
        message: "Extended trip dates",
        changed_fields: ["return_date"],
        changes: [],
        summary: "Extended return date.",
      },
    ],
  });
  assert.ok(overview);
  assert.equal(overview.destination, "Goa (GOI)");
  assert.equal(overview.modificationHistory.length, 1);
  assert.equal(overview.hotelsSupportsLivePricing, false);
});

test("TravelDashboard renders guest empty state, loading/error states, stats, recs, and trip overview", () => {
  const noop = () => undefined;

  // 1. Guest / empty profile state
  const guestHtml = renderToStaticMarkup(
    React.createElement(TravelDashboard, {
      activeProfile: null,
      onStartNewTrip: noop,
      onOpenTripLineage: noop,
      onNavigateToExplore: noop,
      onNavigateToSavedTrips: noop,
      onNavigateToProfile: noop,
    })
  );
  assert.match(guestHtml, /Your Interactive Travel Dashboard/);
  assert.match(guestHtml, /No Travel Profile Selected/);
  assert.match(guestHtml, /Start a New Trip/);
  assert.match(guestHtml, /NEXT UPCOMING TRIP/);

  // 2. Loading & error state
  const loadErrHtml = renderToStaticMarkup(
    React.createElement(TravelDashboard, {
      activeProfile: null,
      initialLoading: true,
      initialError: "Unable to load saved trip records for the dashboard.",
      onStartNewTrip: noop,
      onOpenTripLineage: noop,
      onNavigateToExplore: noop,
      onNavigateToSavedTrips: noop,
      onNavigateToProfile: noop,
    })
  );
  assert.match(loadErrHtml, /Loading saved trips, recommendations, and travel statistics/);
  assert.match(loadErrHtml, /Unable to load saved trip records for the dashboard\./);

  // 3. Populated interactive dashboard with profile, trips, recommendations, and trip overview
  const dashProfile: UserTravelProfile = {
    profile_id: "prof_dash_1",
    display_name: "Riya",
    preferred_travel_types: ["Beaches", "Local Food"],
    preferred_destinations: ["Goa", "Kyoto"],
    budget_range: { min_amount: 20000, max_amount: 60000 },
    preferred_currency: "INR",
    preferred_transport_modes: ["flight"],
    accommodation_preferences: {
      preferred_types: ["Boutique Hotel"],
      preferred_amenities: ["Wi-Fi"],
      include_hotel_recommendations: true,
      notes: null,
    },
    interests_and_activities: ["Seafood"],
    dietary_preferences: [],
    accessibility_preferences: [],
    preferred_trip_pace: "relaxed",
    travel_style: "mid_range",
    created_at: "2026-12-07T09:00:00Z",
    updated_at: "2026-12-07T09:00:00Z",
    version: 1,
  };

  const trips: SavedTripSummary[] = [
    {
      request_id: "trip_dash_v2",
      original_request_id: "trip_dash_v1",
      parent_request_id: "trip_dash_v1",
      profile_id: "prof_dash_1",
      version: 2,
      latest_version: 2,
      versions_count: 2,
      status: "completed",
      source: "Delhi (DEL)",
      destination: "Goa (GOI)",
      departure_date: "2026-12-20",
      return_date: "2026-12-22",
      trip_duration_days: 3,
      travelers: 2,
      total_budget: 50000,
      currency: "INR",
      summary_text: "Trip plan completed cleanly.",
      created_at: "2026-12-07T10:00:00Z",
      updated_at: "2026-12-07T10:30:00Z",
      has_modifications: true,
    },
  ];

  const recs: RecommendationResponse = {
    recommendation_id: "rec_dash_1",
    status: "completed",
    generated_at: "2026-12-07T11:00:00Z",
    profile_id: "prof_dash_1",
    active_destination: "Goa",
    sufficiency: {
      has_profile: true,
      has_trip_history: true,
      has_request_preferences: false,
      sufficient_for_personalization: true,
      missing_signals: [],
    },
    effective_context: {
      profile_id: "prof_dash_1",
      active_destination: "Goa",
      travel_preferences: ["Beaches"],
      interests: ["Seafood"],
      transport_modes: ["flight"],
      accommodation_types: ["Boutique Hotel"],
      dietary_preferences: [],
      accessibility_preferences: [],
      visited_destinations: ["Goa"],
      applied_overrides: [],
    },
    destinations: [
      {
        destination: "Bali",
        country_or_region: "Indonesia",
        match_score: 88,
        score_breakdown: [],
        matched_preferences: ["Beaches"],
        previously_visited: false,
        explanation: "Matches Beaches and relaxed coastal pace.",
        suitability_tags: [],
        source_attribution: "TripMate Preference & Trip History Matcher",
      },
    ],
    activities: [],
    accommodations: [],
    suitability_assessment: {
      status: "aligned",
      compatibility_score: 85,
      budget_suitability: "Within range.",
      travel_style_summary: "Mid-range.",
      pace_summary: "Relaxed.",
      transport_summary: "Flight.",
      dietary_and_accessibility_notes: [],
      recommendations: [],
    },
    provider_sources: [],
    warnings: [],
    insufficient_data_reasons: [],
  };

  const fullPlanV1 = makeCompleteResponse({ request_id: "trip_dash_v1" });
  const fullPlanV2 = makeCompleteResponse({ request_id: "trip_dash_v2" });

  const fullDashHtml = renderToStaticMarkup(
    React.createElement(TravelDashboard, {
      activeProfile: dashProfile,
      initialTrips: trips,
      initialRecommendations: recs,
      initialSelectedLineage: {
        original_request_id: "trip_dash_v1",
        active_request_id: "trip_dash_v2",
        profile_id: "prof_dash_1",
        versions: [fullPlanV1, fullPlanV2],
        total_versions: 2,
        modification_history: [
          {
            modification_id: "mod_dash_9",
            timestamp: "2026-12-07T10:30:00Z",
            original_request_id: "trip_dash_v1",
            parent_request_id: "trip_dash_v1",
            resulting_request_id: "trip_dash_v2",
            version: 2,
            status: "completed",
            message: "Updated dates cleanly.",
            changed_fields: ["return_date"],
            changes: [],
            summary: "Version 2 saved.",
          },
        ],
      },
      onStartNewTrip: noop,
      onOpenTripLineage: noop,
      onNavigateToExplore: noop,
      onNavigateToSavedTrips: noop,
      onNavigateToProfile: noop,
    })
  );

  assert.match(fullDashHtml, /Welcome Back, Riya/);
  assert.match(fullDashHtml, /NEXT UPCOMING TRIP/);
  assert.doesNotMatch(fullDashHtml, /dashboard-status-chart/);
  assert.doesNotMatch(fullDashHtml, /Notices &amp; Unavailable Sections/);
  assert.match(fullDashHtml, /Bali/);
  assert.match(fullDashHtml, /88% Match/);
  assert.match(fullDashHtml, /Delhi \(DEL\)[\s\S]*Goa \(GOI\)/);
  assert.doesNotMatch(fullDashHtml, /tm-dest-cover/);
  assert.match(fullDashHtml, /v2 of 2/);
  assert.match(fullDashHtml, /View Modification History \(1\)/);
  assert.match(fullDashHtml, /Accommodation Summary/);
  assert.match(fullDashHtml, /Day-Wise Itinerary Overview/);
  assert.match(fullDashHtml, /Budget Breakdown/);
});

test("tripManagement filters, sorts, classifies, and synchronizes create/modify/delete caches", () => {
  const todayIso = "2026-12-07";
  const tOrigUpcoming: SavedTripSummary = {
    request_id: "trip_m_1",
    original_request_id: "trip_m_1",
    parent_request_id: null,
    profile_id: "prof_sync",
    version: 1,
    latest_version: 1,
    versions_count: 1,
    status: "completed",
    source: "Delhi (DEL)",
    destination: "Jaipur",
    departure_date: "2026-12-28",
    return_date: "2026-12-30",
    trip_duration_days: 3,
    travelers: 2,
    total_budget: 24000,
    currency: "INR",
    summary_text: "Jaipur heritage trip.",
    created_at: "2026-12-05T10:00:00Z",
    updated_at: "2026-12-05T10:00:00Z",
    has_modifications: false,
  };

  const tModPastFailed: SavedTripSummary = {
    request_id: "trip_m_2_v2",
    original_request_id: "trip_m_2_v1",
    parent_request_id: "trip_m_2_v1",
    profile_id: "prof_sync",
    version: 2,
    latest_version: 2,
    versions_count: 2,
    status: "failed",
    source: "Mumbai (BOM)",
    destination: "Goa (GOI)",
    departure_date: "2026-11-10",
    return_date: "2026-11-12",
    trip_duration_days: 3,
    travelers: 2,
    total_budget: 35000,
    currency: "INR",
    summary_text: "Goa trip failed workflow.",
    created_at: "2026-12-01T10:00:00Z",
    updated_at: "2026-12-07T09:00:00Z",
    has_modifications: true,
  };

  assert.deepEqual(classifyTripLabels(tOrigUpcoming, todayIso), {
    lineageLabel: "Original",
    timeLabel: "Upcoming",
    healthLabel: "Completed",
  });
  assert.deepEqual(classifyTripLabels(tModPastFailed, todayIso), {
    lineageLabel: "Modified Version",
    timeLabel: "Past",
    healthLabel: "Incomplete / Failed",
  });

  const all = [tOrigUpcoming, tModPastFailed];
  assert.deepEqual(extractUniqueTripDestinations(all), ["Goa (GOI)", "Jaipur"]);

  // Search by source/destination
  assert.deepEqual(
    filterAndSortTrips(
      all,
      { ...DEFAULT_TRIP_FILTER_CRITERIA, searchQuery: "mumbai" },
      todayIso
    ).map((t) => t.request_id),
    ["trip_m_2_v2"]
  );

  // Filter by status, category, and date range
  assert.deepEqual(
    filterAndSortTrips(
      all,
      {
        ...DEFAULT_TRIP_FILTER_CRITERIA,
        categoryFilter: "upcoming",
        statusFilter: "completed",
        dateFrom: "2026-12-15",
      },
      todayIso
    ).map((t) => t.request_id),
    ["trip_m_1"]
  );

  // Sort by departure ascending vs creation newest
  assert.deepEqual(
    filterAndSortTrips(
      all,
      { ...DEFAULT_TRIP_FILTER_CRITERIA, sortBy: "departure_asc" },
      todayIso
    ).map((t) => t.request_id),
    ["trip_m_2_v2", "trip_m_1"]
  );
  assert.deepEqual(
    filterAndSortTrips(
      all,
      { ...DEFAULT_TRIP_FILTER_CRITERIA, sortBy: "created_desc" },
      todayIso
    ).map((t) => t.request_id),
    ["trip_m_1", "trip_m_2_v2"]
  );

  // Synchronized Create -> Modify -> Partial Delete -> Full Delete
  const v1Plan = makeCompleteResponse({ request_id: "trip_sync_1", profile_id: "prof_sync" });
  const created = syncTripCreationInCache([], {}, v1Plan);
  assert.equal(created.nextTrips.length, 1);
  assert.equal(created.nextLineageCache.trip_sync_1.versions.length, 1);

  const v2Plan = makeCompleteResponse({
    request_id: "trip_sync_2",
    profile_id: "prof_sync",
    normalized_request: { ...SAMPLE_PAYLOAD, total_budget: 65000 },
  });
  const modRes: TripModificationResponse = {
    modification_id: "mod_sync_1",
    original_request_id: "trip_sync_1",
    parent_request_id: "trip_sync_1",
    resulting_request_id: "trip_sync_2",
    version: 2,
    status: "completed",
    ready_to_execute: true,
    original_request: SAMPLE_PAYLOAD,
    modification: {
      source: { status: "unchanged", value: null },
      destination: { status: "unchanged", value: null },
      departure_date: { status: "unchanged", value: null },
      return_date: { status: "unchanged", value: null },
      trip_duration_days: { status: "unchanged", value: null },
      duration_delta_days: { status: "unchanged", value: null },
      travelers: { status: "unchanged", value: null },
      total_budget: { status: "changed", value: 65000 },
      currency: { status: "unchanged", value: null },
      transport_preference: { status: "unchanged", value: null },
      include_hotel_recommendations: { status: "unchanged", value: null },
      travel_preferences: { status: "unchanged", value: null },
      interests_and_activities: { status: "unchanged", value: null },
      accommodation_preferences: { status: "unchanged", value: null },
      constraints: { status: "unchanged", value: null },
      budget_optimization_requested: false,
    },
    changed_fields: ["total_budget"],
    changes: [{ field: "total_budget", previous_value: 50000, new_value: 65000 }],
    unchanged_fields: ["source", "destination"],
    unresolved_instructions: [],
    conflicting_instructions: [],
    clarification_question: null,
    clarification_requirements: [],
    updated_request_preview: { ...SAMPLE_PAYLOAD, total_budget: 65000 },
    updated_plan: v2Plan,
    preserved_context: {
      trip_duration_days: 3,
      interests_and_activities: [],
      accommodation_preferences: [],
      constraints: [],
    },
    warnings: [],
    validation_errors: {},
    modification_history: [
      {
        modification_id: "mod_sync_1",
        timestamp: "2026-12-07T13:00:00Z",
        original_request_id: "trip_sync_1",
        parent_request_id: "trip_sync_1",
        resulting_request_id: "trip_sync_2",
        version: 2,
        status: "completed",
        message: "Increase budget to 65000",
        changed_fields: ["total_budget"],
        changes: [],
        summary: "Created v2",
      },
    ],
    created_at: "2026-12-07T13:00:00Z",
  };
  const modified = syncTripModificationInCache(
    created.nextTrips,
    created.nextLineageCache,
    modRes
  );
  assert.equal(modified.nextTrips[0].version, 2);
  assert.equal(modified.nextTrips[0].total_budget, 65000);
  assert.equal(modified.nextLineageCache.trip_sync_1.versions.length, 2);

  // Single version delete promotes surviving v1 back smoothly
  const partialDeleted = syncTripDeletionInCache(
    modified.nextTrips,
    modified.nextLineageCache,
    modified.nextTrips[0],
    ["trip_sync_2"],
    false
  );
  assert.equal(partialDeleted.needsServerRefresh, false);
  assert.equal(partialDeleted.nextTrips.length, 1);
  assert.equal(partialDeleted.nextTrips[0].request_id, "trip_sync_1");
  assert.equal(partialDeleted.nextTrips[0].total_budget, 50000);
});

test("SavedTripsPanel renders management toolbar, expanded version lineage drawer, and delete confirmation", () => {
  const sampleProfile: UserTravelProfile = {
    profile_id: "prof_mgmt_1",
    display_name: "Dev",
    preferred_travel_types: ["Beaches"],
    preferred_destinations: ["Goa"],
    budget_range: null,
    preferred_currency: "INR",
    preferred_transport_modes: [],
    accommodation_preferences: {
      preferred_types: [],
      preferred_amenities: [],
      include_hotel_recommendations: null,
      notes: null,
    },
    interests_and_activities: [],
    dietary_preferences: [],
    accessibility_preferences: [],
    preferred_trip_pace: null,
    travel_style: null,
    created_at: "2026-12-07T10:00:00Z",
    updated_at: "2026-12-07T10:00:00Z",
    version: 1,
  };

  const tripV2: SavedTripSummary = {
    request_id: "trip_mgmt_v2",
    original_request_id: "trip_mgmt_v1",
    parent_request_id: "trip_mgmt_v1",
    profile_id: "prof_mgmt_1",
    version: 2,
    latest_version: 2,
    versions_count: 2,
    status: "completed",
    source: "Delhi (DEL)",
    destination: "Goa (GOI)",
    departure_date: "2026-12-20",
    return_date: "2026-12-24",
    trip_duration_days: 5,
    travelers: 2,
    total_budget: 55000,
    currency: "INR",
    summary_text: "Goa beach trip.",
    created_at: "2026-12-07T10:00:00Z",
    updated_at: "2026-12-07T11:00:00Z",
    has_modifications: true,
  };

  const v1 = makeCompleteResponse({ request_id: "trip_mgmt_v1" });
  const v2 = makeCompleteResponse({
    request_id: "trip_mgmt_v2",
    normalized_request: { ...SAMPLE_PAYLOAD, total_budget: 55000 },
  });

  const mgmtHtml = renderToStaticMarkup(
    React.createElement(SavedTripsPanel, {
      activeProfile: sampleProfile,
      initialTrips: [tripV2],
      initialLineageCache: {
        trip_mgmt_v1: {
          original_request_id: "trip_mgmt_v1",
          active_request_id: "trip_mgmt_v2",
          profile_id: "prof_mgmt_1",
          versions: [v1, v2],
          total_versions: 2,
          modification_history: [
            {
              modification_id: "mod_mgmt_1",
              timestamp: "2026-12-07T11:00:00Z",
              original_request_id: "trip_mgmt_v1",
              parent_request_id: "trip_mgmt_v1",
              resulting_request_id: "trip_mgmt_v2",
              version: 2,
              status: "completed",
              message: "Raise budget to 55000",
              changed_fields: ["total_budget"],
              changes: [],
              summary: "Created version 2",
            },
          ],
        },
      },
      initialExpandedTripId: "trip_mgmt_v1",
      initialConfirmDelete: {
        trip: tripV2,
        targetRequestId: "trip_mgmt_v2",
        versionLabel: "v2",
        deleteLineage: false,
      },
      onOpenTripLineage: () => undefined,
      onResumeClarificationSession: () => undefined,
      onNavigateToProfile: () => undefined,
      onNavigateToPlanner: () => undefined,
    })
  );

  assert.match(mgmtHtml, /saved-trips-toolbar/);
  assert.match(mgmtHtml, /Search Destination or Source/);
  assert.match(mgmtHtml, /Trip Organization/);
  assert.match(mgmtHtml, /Modified Version/);
  assert.match(mgmtHtml, /confirm-delete-dialog/);
  assert.match(mgmtHtml, /Confirm Delete v2/);
  assert.match(mgmtHtml, /trip-lineage-drawer-trip_mgmt_v1/);
  assert.match(mgmtHtml, /v1 \(Original\)/);
  assert.match(mgmtHtml, /v2 \(Modified\)/);
  assert.match(mgmtHtml, /Reopen v1/);
  assert.match(mgmtHtml, /Delete v2/);
  assert.match(mgmtHtml, /Raise budget to 55000/);
});

test("normalizeApiBaseUrl handles empty dev proxy, Render hosts, and trailing slashes", () => {
  assert.equal(normalizeApiBaseUrl(undefined), "");
  assert.equal(normalizeApiBaseUrl(""), "");
  assert.equal(normalizeApiBaseUrl("   "), "");
  assert.equal(
    normalizeApiBaseUrl("https://tripmate-ai-api.onrender.com/"),
    "https://tripmate-ai-api.onrender.com"
  );
  assert.equal(
    normalizeApiBaseUrl("tripmate-ai-api.onrender.com"),
    "https://tripmate-ai-api.onrender.com"
  );
  assert.equal(normalizeApiBaseUrl("localhost:8000/"), "http://localhost:8000");
});

test("Phase 9.4: transport details, Geoapify discovery stays, budget distinction, safe image caching, and map coordinates", () => {
  // 1. Safe media validation + image failure cache fallback
  assert.equal(isSafeMediaUrl("https://images.example.org/fort.jpg"), true);
  assert.equal(isSafeMediaUrl("javascript:alert(1)"), false);
  assert.equal(isSafeMediaUrl("data:text/html,bad"), false);

  const cachedUrl = "https://images.example.org/broken-hotel.jpg";
  recordImageLoadStatus(cachedUrl, false);
  assert.equal(hasCachedImageError(cachedUrl), true);
  const metaBroken = resolveDestinationVisual("Udaipur", cachedUrl);
  assert.equal(metaBroken.imageUrl, null);
  assert.equal(metaBroken.isVerifiedPhoto, false);

  // 2. Transport cards render carrier, service number, duration, stops, timezone, availability & strict mode filtering
  const richResp = makeCompleteResponse();
  richResp.normalized_request.transport_preference = "flight";
  if (richResp.final_response) {
    richResp.final_response.transport.options = [
      {
        mode: "flight",
        title: "Flight AI-881",
        provider_id: "serpapi",
        data_kind: "live_provider",
        carrier_or_operator: "Air India",
        service_number: "AI-881",
        route: "DEL -> GOI",
        departure_time: "2026-12-20T06:00:00",
        arrival_time: "2026-12-20T08:15:00",
        departure_timezone: "IST",
        arrival_timezone: "IST",
        duration_minutes: 135,
        stops: 0,
        travel_class: "Economy",
        price: 7200,
        currency: "INR",
        availability_status: "4 seat(s) left",
        external_url: "https://flights.example.com/ai881",
      },
      {
        mode: "train",
        title: "Train 12432",
        provider_id: "railcore",
        data_kind: "live_provider",
        carrier_or_operator: "Rajdhani",
        service_number: "12432",
        route: "NDLS -> MAO",
        departure_time: "11:00",
        arrival_time: "05:00",
        duration_minutes: 1080,
        price: 2500,
        currency: "INR",
        availability_status: "AVAILABLE-12",
        external_url: null,
      },
    ];
    richResp.final_response.hotels.accommodations = [
      {
        name: "Calangute Garden Stay",
        category: "accommodation.hotel",
        address: "Calangute Main Rd, Goa",
        coordinates: { latitude: 15.543, longitude: 73.758 },
        distance_meters: 1450,
        amenities: ["Wi-Fi", "Wheelchair Accessible"],
        stars: 4,
        phone: "+91-832-000111",
        website: "https://stay.example.com",
        image_url: "https://images.example.org/calangute-stay.jpg",
        provider_id: "geoapify",
        data_kind: "static_reference",
        is_bookable: false,
        price_available: false,
      },
    ];
    richResp.final_response.destination_activities.activities = [
      {
        name: "Aguada Fort Lookout",
        category: "tourism.sights",
        address: "Sinquerim, Goa",
        coordinates: { latitude: 15.492, longitude: 73.773 },
        distance_meters: 3100,
        opening_hours: "09:30-17:30",
        website: "https://fort.example.com",
        image_url: null,
        provider_id: "geoapify",
        data_kind: "static_reference",
      },
    ];
    richResp.final_response.budget.total_estimated = null;
    richResp.final_response.budget.within_budget = null;
    richResp.final_response.budget.budget_fit_status = "incomplete_pricing";
    richResp.final_response.budget.llm_guidance = "Verify nightly hotel tariffs prior to booking.";
    richResp.final_response.budget.categories.push({
      category: "accommodation",
      estimated_amount: 0,
      currency: "INR",
      status: "unknown",
      percentage: null,
      source_provider: "geoapify",
      notes: "Discovery only.",
    });
    richResp.final_response.itinerary.days = [
      {
        day_number: 1,
        date: "2026-12-20",
        title: "Coastline Day",
        weather_summary: "Sunny",
        accommodation_base: "Calangute Garden Stay",
        activities: ["Local Food Walk"],
        items: [
          {
            title: "Local Food Walk",
            category: "attraction",
            description: "General AI culinary suggestion.",
            start_time: "14:00",
            end_time: "16:00",
            duration_minutes: 120,
            location_name: null,
            address: null,
            coordinates: null,
            travel_distance_meters: null,
            travel_duration_seconds: null,
            source_place_id: null,
            source_provider: null,
            is_confirmed: false,
            data_source_note: "General AI travel suggestion.",
          },
        ],
        notes: null,
      },
    ];
  }

  const transportHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, { planResult: richResp, initialTab: "transport" })
  );
  assert.match(transportHtml, /Air India/);
  assert.match(transportHtml, /#AI-881/);
  assert.match(transportHtml, /Nonstop/);
  assert.match(transportHtml, /2h 15m/);
  assert.doesNotMatch(transportHtml, /4 seat\(s\) left/);
  assert.doesNotMatch(transportHtml, /Train 12432/);

  // 3. Stays & Places tab renders stars, amenities, verified image & honest Geoapify notice
  const staysHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, { planResult: richResp, initialTab: "stays" })
  );
  assert.match(staysHtml, /Geoapify Discovery Only/);
  assert.match(staysHtml, /4-Star/);
  assert.match(staysHtml, /Wi-Fi/);
  assert.match(staysHtml, /Wheelchair Accessible/);
  assert.match(staysHtml, /calangute-stay\.jpg/);
  assert.match(staysHtml, /1\.4 km away/);

  // 4. Budget tab distinguishes unpriced categories & omits misleading 0 total
  const budgetHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, { planResult: richResp, initialTab: "budget" })
  );
  assert.match(budgetHtml, /Unavailable \(No Quotes\)/);
  assert.match(budgetHtml, /Price Unavailable/);
  assert.match(budgetHtml, /Verify nightly hotel tariffs prior to booking\./);

  // 5. Map tab aggregates stay + attraction verified coordinates and separates unmapped AI suggestions
  const mapHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, { planResult: richResp, initialTab: "map" })
  );
  assert.match(mapHtml, /Calangute Garden Stay/);
  assert.match(mapHtml, /Aguada Fort Lookout/);
  assert.match(mapHtml, /General AI Suggestions \(No GPS Coordinates\)/);
  assert.match(mapHtml, /Local Food Walk/);

  const emptyMapHtml = renderToStaticMarkup(
    React.createElement(CoordinateMap, {
      destination: "Goa",
      points: [],
      unmappedSuggestions: [{ id: "u1", dayNumber: 1, title: "Sunset Beach Walk", timeWindow: "17:00-18:30" }],
    })
  );
  assert.match(emptyMapHtml, /Verified GPS Coordinates Unavailable/);
  assert.match(emptyMapHtml, /Sunset Beach Walk/);
});



test("Phase 9.5: optional budget & preferences UX, API use_profile_context query, and customer-friendly budget badges", async () => {
  // 1. TravelPlanningForm labels budget and preferences clearly as optional
  const formHtml = renderToStaticMarkup(
    React.createElement(TravelPlanningForm, {
      useProfileContext: true,
    })
  );
  assert.match(formHtml, /Budget \(Total, optional\)/);
  assert.match(formHtml, /Travel Preferences \(optional\)/);
  assert.match(formHtml, /Optional · auto-matched by destination/);
  assert.match(formHtml, /Optional \(e\.g\., 50000\)/);

  // 2. TripPlanResults distinguishes unavailable quotes vs estimates & unset budget cleanly
  const optResp = makeCompleteResponse();
  optResp.normalized_request.total_budget = null;
  optResp.normalized_request.travel_preferences = [];
  if (optResp.final_response) {
    optResp.final_response.trip_summary.total_budget = null;
    optResp.final_response.budget.user_budget = null;
    optResp.final_response.budget.total_estimated = null;
    optResp.final_response.budget.budget_fit_status = "no_budget_set";
    optResp.final_response.budget.categories = [
      {
        category: "flights",
        estimated_amount: 12000,
        currency: "INR",
        source_provider: "serpapi",
        status: "quoted",
        notes: "Quoted roundtrip fare.",
      },
      {
        category: "food",
        estimated_amount: 4500,
        currency: "INR",
        source_provider: "llm",
        status: "estimated",
        notes: "Indicative daily dining guidance.",
      },
      {
        category: "accommodation",
        estimated_amount: 0,
        currency: "INR",
        source_provider: null,
        status: "unknown",
        notes: "Hotel rates unavailable.",
      },
    ];
  }

  const overviewOptHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, {
      planResult: optResp,
      initialTab: "overview",
    })
  );
  assert.match(overviewOptHtml, /No Budget Cap Set/);
  assert.doesNotMatch(overviewOptHtml, /flight_research_agent/);

  const budgetOptHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, {
      planResult: optResp,
      initialTab: "budget",
    })
  );
  assert.match(budgetOptHtml, /Verified Quote/);
  assert.match(budgetOptHtml, /Estimated Guide/);
  assert.match(budgetOptHtml, /Unpriced/);
  assert.match(budgetOptHtml, /Not Set/);

  // 3. submitTravelPlanRequest sends total_budget: null, travel_preferences: [], and use_profile_context=false when paused
  const origFetch = globalThis.fetch;
  const capturedUrls: string[] = [];
  let capturedBody: unknown = null;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    capturedUrls.push(String(input));
    capturedBody = init?.body ? JSON.parse(String(init.body)) : null;
    return new Response(JSON.stringify(optResp), {
      status: 201,
      headers: { "Content-Type": "application/json" },
    });
  }) as typeof fetch;

  try {
    await submitTravelPlanRequest(
      {
        source: "Delhi",
        destination: "Goa",
        departure_date: "2027-02-01",
        return_date: "2027-02-04",
        travelers: 2,
        total_budget: null,
        currency: "INR",
        travel_preferences: [],
        transport_preference: "any",
        include_hotel_recommendations: true,
      },
      "p95_user",
      false
    );
    assert.match(capturedUrls[0], /profile_id=p95_user/);
    assert.match(capturedUrls[0], /use_profile_context=false/);
    assert.equal((capturedBody as { total_budget: number | null }).total_budget, null);
    assert.deepEqual((capturedBody as { travel_preferences: string[] }).travel_preferences, []);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("TravelPlanningForm hides form when results are active and shows Modify Trip action", () => {
  // 1. No active plan -> planning form is shown
  const formHtml = renderToStaticMarkup(React.createElement(TravelPlanningForm, {}));
  assert.match(formHtml, /Plan Your Next Trip/);
  assert.match(formHtml, /Generate Trip Plan/);

  // 2. Active trip result loaded -> planning form is hidden and results only render
  const resp = makeCompleteResponse();
  const resultsOnlyHtml = renderToStaticMarkup(
    React.createElement(TravelPlanningForm, {
      externalTripLineage: {
        original_request_id: resp.request_id,
        active_request_id: resp.request_id,
        profile_id: null,
        total_versions: 1,
        versions: [resp],
        modification_history: [],
      },
    })
  );
  assert.doesNotMatch(resultsOnlyHtml, /Plan Your Next Trip/);
  assert.doesNotMatch(resultsOnlyHtml, /Generate Trip Plan/);
  assert.match(resultsOnlyHtml, /Plan Ready/);
  assert.match(resultsOnlyHtml, /Modify Trip/);
  assert.match(resultsOnlyHtml, /Plan New Trip/);
});

test("Journey Overview renders Outbound + Return cards, Transport switch controls, and recalculates Budget live", () => {
  const resp = makeCompleteResponse();
  resp.normalized_request.source = "Goa (GOI)";
  resp.normalized_request.destination = "Mumbai (BOM)";
  resp.normalized_request.departure_date = "2026-12-10";
  resp.normalized_request.return_date = "2026-12-15";
  resp.normalized_request.travelers = 2;
  resp.normalized_request.total_budget = 60000;
  resp.normalized_request.transport_preference = "flight";

  if (resp.final_response) {
    resp.final_response.transport.options = [
      {
        mode: "flight",
        direction: "outbound",
        journey_date: "2026-12-10",
        title: "Flight IX-1052",
        provider_id: "serpapi",
        data_kind: "live_provider",
        carrier_or_operator: "Air India Express",
        service_number: "IX-1052",
        route: "GOI -> BOM",
        origin_name: "Dabolim Airport",
        destination_name: "Chhatrapati Shivaji Maharaj Airport",
        departure_time: "2026-12-10T14:15:00+05:30",
        arrival_time: "2026-12-10T15:35:00+05:30",
        duration_minutes: 80,
        stops: 0,
        price: 17826,
        fare_basis: "total",
        currency: "INR",
        availability_status: null,
        external_url: null,
      },
      {
        mode: "flight",
        direction: "outbound",
        journey_date: "2026-12-10",
        title: "Flight 6E-904",
        provider_id: "serpapi",
        data_kind: "live_provider",
        carrier_or_operator: "IndiGo",
        service_number: "6E-904",
        route: "GOI -> BOM",
        departure_time: "2026-12-10T18:00:00+05:30",
        arrival_time: "2026-12-10T19:25:00+05:30",
        duration_minutes: 85,
        stops: 0,
        price: 22400,
        fare_basis: "total",
        currency: "INR",
        availability_status: null,
        external_url: null,
      },
      {
        mode: "flight",
        direction: "return",
        journey_date: "2026-12-15",
        title: "Flight QP-1102",
        provider_id: "serpapi",
        data_kind: "live_provider",
        carrier_or_operator: "Akasa Air",
        service_number: "QP-1102",
        route: "BOM -> GOI",
        origin_name: "Chhatrapati Shivaji Maharaj Airport",
        destination_name: "Dabolim Airport",
        departure_time: "2026-12-15T18:40:00+05:30",
        arrival_time: "2026-12-15T19:55:00+05:30",
        duration_minutes: 75,
        stops: 0,
        price: 15700,
        fare_basis: "total",
        currency: "INR",
        availability_status: null,
        external_url: null,
      },
      {
        mode: "flight",
        direction: "return",
        journey_date: "2026-12-15",
        title: "Flight UK-842",
        provider_id: "serpapi",
        data_kind: "live_provider",
        carrier_or_operator: "Air India",
        service_number: "UK-842",
        route: "BOM -> GOI",
        departure_time: "2026-12-15T20:10:00+05:30",
        arrival_time: "2026-12-15T21:30:00+05:30",
        duration_minutes: 80,
        stops: 0,
        price: 30000,
        fare_basis: "total",
        currency: "INR",
        availability_status: null,
        external_url: null,
      },
    ];
    resp.final_response.budget.total_estimated = 33526;
    resp.final_response.budget.quoted_total = 33526;
    resp.final_response.budget.user_budget = 60000;
    resp.final_response.budget.budget_delta = 26474;
    resp.final_response.budget.within_budget = true;
    resp.final_response.budget.categories = [
      {
        category: "transport",
        estimated_amount: 33526,
        currency: "INR",
        status: "quoted",
        source_provider: "serpapi",
        notes: "Outbound + Return round-trip",
      },
    ];
  }

  // 1. Overview tab renders Outbound + Return Journey cards, Per-Person/Total Fares, Switch buttons, and Overall Summary
  const overviewHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, {
      planResult: resp,
      initialTab: "overview",
    })
  );
  assert.match(overviewHtml, /Journey &amp; Ticket Overview/);
  assert.match(overviewHtml, /Outbound Journey/);
  assert.match(overviewHtml, /Return Journey/);
  assert.match(overviewHtml, /Air India Express IX-1052/);
  assert.match(overviewHtml, /Akasa Air QP-1102/);
  assert.match(overviewHtml, /Switch Outbound \(2\)/);
  assert.match(overviewHtml, /Switch Return \(2\)/);
  assert.match(overviewHtml, /Overall Journey Summary/);
  assert.match(overviewHtml, /33,526/);

  // 2. Transport tab groups Outbound vs Return with interactive selection buttons
  const transportHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, {
      planResult: resp,
      initialTab: "transport",
    })
  );
  assert.match(transportHtml, /Outbound Options/);
  assert.match(transportHtml, /Return Options/);
  assert.match(transportHtml, /Selected Outbound/);
  assert.match(transportHtml, /Select as Outbound/);
  assert.match(transportHtml, /Selected Return/);
  assert.match(transportHtml, /Select as Return/);

  // 3. Switching outbound + return flights recalculates budget totals, delta, and within_budget cleanly
  const options = resp.final_response!.transport.options;
  const { outboundOptions, returnOptions } = splitTransportOptionsByDirection(
    options,
    resp.normalized_request.source,
    resp.normalized_request.destination
  );
  assert.equal(outboundOptions.length, 2);
  assert.equal(returnOptions.length, 2);
  const { defaultOutboundIdx, defaultReturnIdx } = pickDefaultSelection(outboundOptions, returnOptions);
  assert.equal(defaultOutboundIdx, 0);
  assert.equal(defaultReturnIdx, 2);
  assert.equal(computeOptionFare(options[0], 2).perPerson, 8913);

  const recalc = recalculateBudgetForSelection(
    resp.final_response!.budget,
    options[1], // 22400 outbound
    options[3], // 30000 return (total = 52400)
    options[0], // 17826
    options[2], // 15700
    2
  );
  assert.equal(recalc.transportChanged, true);
  assert.equal(recalc.roundTripTotal, 52400);
  assert.equal(recalc.budget.total_estimated, 52400);
  assert.equal(recalc.budget.per_person_estimated, 26200);
  assert.equal(recalc.budget.budget_delta, 7600);
  assert.equal(recalc.budget.within_budget, true);
});

test("pickDefaultSelection and sortTransportOptionsByAvailability push unavailable options last across flights and trains", () => {
  const resp = makeCompleteResponse();
  resp.normalized_request.transport_preference = "any";
  if (resp.final_response) {
    resp.final_response.transport.options = [
      // Outbound & Return flights where an unpriced ("Unavailable" fare) flight appears FIRST in raw payload
      {
        mode: "flight",
        direction: "return",
        journey_date: "2026-12-18",
        title: "Flight 6E 2268",
        provider_id: "serpapi",
        data_kind: "live_provider",
        carrier_or_operator: "IndiGo",
        service_number: "6E 2268",
        route: "BOM -> GOI",
        departure_time: "23:25",
        arrival_time: "00:40",
        duration_minutes: 75,
        stops: 0,
        price: null,
        currency: "INR",
      },
      {
        mode: "flight",
        direction: "return",
        journey_date: "2026-12-18",
        title: "Flight QP 1102",
        provider_id: "serpapi",
        data_kind: "live_provider",
        carrier_or_operator: "Akasa Air",
        service_number: "QP 1102",
        route: "BOM -> GOI",
        departure_time: "18:40",
        arrival_time: "19:55",
        duration_minutes: 75,
        stops: 0,
        price: 7850,
        currency: "INR",
      },
      // Trains where minimum ₹450 train is NOT AVAILABLE and ₹1850 train IS AVAILABLE
      {
        mode: "train",
        direction: "outbound",
        journey_date: "2026-12-10",
        title: "Train 12001 Full Exp",
        provider_id: "railcore",
        data_kind: "live_provider",
        carrier_or_operator: "Full Exp",
        service_number: "12001",
        route: "NDLS -> MAO",
        departure_time: "06:00",
        arrival_time: "20:00",
        travel_class: "SL",
        price: 450,
        fare_basis: "per_person",
        currency: "INR",
        availability_status: "NOT AVAILABLE",
      },
      {
        mode: "train",
        direction: "outbound",
        journey_date: "2026-12-10",
        title: "Train 12432 RAC Exp",
        provider_id: "railcore",
        data_kind: "live_provider",
        carrier_or_operator: "RAC Exp",
        service_number: "12432",
        route: "NDLS -> MAO",
        departure_time: "08:00",
        arrival_time: "22:00",
        travel_class: "3A",
        price: 1200,
        fare_basis: "per_person",
        currency: "INR",
        availability_status: "RAC 6",
      },
      {
        mode: "train",
        direction: "outbound",
        journey_date: "2026-12-10",
        title: "Train 12951 Rajdhani",
        provider_id: "railcore",
        data_kind: "live_provider",
        carrier_or_operator: "Rajdhani",
        service_number: "12951",
        route: "NDLS -> MAO",
        departure_time: "10:00",
        arrival_time: "23:00",
        travel_class: "3A",
        price: 1850,
        fare_basis: "per_person",
        currency: "INR",
        availability_status: "AVAILABLE-0020",
      },
      {
        mode: "train",
        direction: "outbound",
        journey_date: "2026-12-10",
        title: "Train 12999 Unpriced",
        provider_id: "railcore",
        data_kind: "live_provider",
        carrier_or_operator: "Unpriced Exp",
        service_number: "12999",
        route: "NDLS -> MAO",
        price: null,
        fare_basis: "per_person",
        currency: "INR",
      },
    ];
  }

  const options = resp.final_response!.transport.options;
  const { outboundOptions, returnOptions } = splitTransportOptionsByDirection(
    options,
    resp.normalized_request.source,
    resp.normalized_request.destination
  );
  // Outbound train ranking: AVAILABLE (12951) -> RAC (12432) -> NOT AVAILABLE (12001) -> Unpriced (12999)
  assert.deepEqual(
    sortTransportOptionsByAvailability(outboundOptions).map((x) => x.option.service_number),
    ["12951", "12432", "12001", "12999"]
  );
  // Return flight ranking: priced QP 1102 MUST beat unpriced 6E 2268 even when 6E 2268 was first in API array
  assert.deepEqual(
    returnOptions.map((x) => x.option.service_number),
    ["QP 1102", "6E 2268"]
  );

  const { defaultOutboundIdx, defaultReturnIdx } = pickDefaultSelection(outboundOptions, returnOptions);
  assert.equal(options[defaultOutboundIdx!].service_number, "12951");
  assert.equal(options[defaultReturnIdx!].service_number, "QP 1102");

  const overviewHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, {
      planResult: resp,
      initialTab: "overview",
    })
  );
  assert.match(overviewHtml, /Akasa Air QP 1102/);
  assert.match(overviewHtml, /7,850/);

  const itineraryHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, {
      planResult: resp,
      initialTab: "itinerary",
    })
  );
  assert.match(itineraryHtml, /Day Navigator/);
  assert.match(itineraryHtml, /itinerary-workspace/);
  assert.doesNotMatch(itineraryHtml, /tm-itin-minimap/);

  // Dynamic thumbnail query builder maps lake, lunch, pizza, dinner, and generic stops accurately
  assert.match(
    buildItineraryStopImageQuery("Pakka Lake", "attraction", "natural.water", "Delhi (DEL)").primary,
    /Pakka Lake Delhi/
  );
  assert.match(
    buildItineraryStopImageQuery("Lunch Break", "meal", "midday meal", "Delhi (DEL)").primary,
    /Indian thali/i
  );
  assert.match(
    buildItineraryStopImageQuery("Rocker's Pizza", "attraction", "catering", "Delhi (DEL)").fallback,
    /pizza/i
  );
  assert.match(
    buildItineraryStopImageQuery("Evening Leisure & Dinner", "free_time", "evening dining", "Delhi (DEL)").primary,
    /night market/i
  );

  // Stays & Places renders "Price unavailable" for null-price hotel, hides hex IDs and natural/building tags
  if (resp.final_response) {
    resp.final_response.hotels.accommodations = [
      {
        name: "Sea Breeze Inn",
        category: "Guest House",
        address: "Goa",
        coordinates: { latitude: 15.51, longitude: 73.81 },
        distance_meters: 2400,
        website: null,
        provider_id: "geoapify",
        data_kind: "static_reference",
        is_bookable: false,
        price_available: false,
      },
      {
        name: "Taj Resort Goa",
        category: "Hotel",
        address: "Dona Paula, Goa",
        coordinates: { latitude: 15.46, longitude: 73.80 },
        distance_meters: 3500,
        stars: 5,
        rating: 4.8,
        reviews: 920,
        price_per_night: 8500,
        total_price: 25500,
        currency: "INR",
        website: "https://taj.example.com",
        provider_id: "serpapi",
        data_kind: "live_provider",
        is_bookable: true,
        price_available: true,
      },
      {
        name: "510a3a3630c9595340598c0658ada7ac3c40f00102f901a380ae1100000000",
        category: "natural",
        address: null,
        website: null,
        provider_id: "geoapify",
        data_kind: "static_reference",
        is_bookable: false,
        price_available: false,
      },
    ];
  }
  const staysHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, {
      planResult: resp,
      initialTab: "stays",
    })
  );
  assert.match(staysHtml, /Sea Breeze Inn/);
  assert.match(staysHtml, /Price unavailable/);
  assert.match(staysHtml, /8,500 \/ night/);
  assert.match(staysHtml, /25,500 total/);
  assert.match(staysHtml, /Open in Maps/);
  assert.match(staysHtml, /https:\/\/www\.google\.com\/maps\?q=15\.46,73\.8/);
  // Priced Taj Resort sorts before unpriced Sea Breeze Inn
  assert.ok(staysHtml.indexOf("Taj Resort Goa") < staysHtml.indexOf("Sea Breeze Inn"));
  assert.match(staysHtml, /geoapify/);
  assert.doesNotMatch(staysHtml, /510a3a3630c9595340598c06/);
});

test("Unpriced flights never show Live Fare badge and trip total equals outbound plus return", () => {
  const resp = makeCompleteResponse();
  if (resp.final_response) {
    resp.final_response.transport.options = [
      {
        mode: "flight",
        direction: "outbound",
        title: "Flight IX 1247",
        provider_id: "serpapi",
        data_kind: "live_provider",
        service_number: "IX 1247",
        route: "GOI -> DEL",
        price: 5100,
        currency: "INR",
      },
      {
        mode: "flight",
        direction: "return",
        title: "Flight IX 1219",
        provider_id: "serpapi",
        data_kind: "live_provider",
        service_number: "IX 1219",
        route: "DEL -> GOI",
        price: 7400,
        currency: "INR",
      },
      {
        mode: "flight",
        direction: "return",
        title: "Schedule 6E 999",
        provider_id: "aviationstack",
        data_kind: "live_provider",
        service_number: "6E 999",
        route: "DEL -> GOI",
        price: null,
        currency: "INR",
      },
    ];
  }

  const transportHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, {
      planResult: resp,
      initialTab: "transport",
    })
  );
  // Schedule-only unpriced flight must say "Schedule only - price not available" and only 2 priced cards have "Live Fare"
  assert.match(transportHtml, /Schedule only - price not available/);
  const liveFareMatches = transportHtml.match(/Live Fare/g) || [];
  assert.equal(liveFareMatches.length, 2);

  // Overview round-trip total = 5100 + 7400 = 12,500
  const overviewHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, {
      planResult: resp,
      initialTab: "overview",
    })
  );
  assert.match(overviewHtml, /12,500/);
});

test("Transport tab renders live availability badges for trains and buses only, never flights", () => {
  const resp = makeCompleteResponse();
  if (resp.final_response) {
    resp.final_response.trip_summary.transport_preference = "any";
    resp.final_response.transport.options = [
      {
        mode: "flight",
        direction: "outbound",
        title: "Flight 6E 204",
        provider_id: "serpapi",
        data_kind: "live_provider",
        carrier_or_operator: "IndiGo",
        service_number: "6E 204",
        route: "BOM -> DEL",
        price: 5400,
        currency: "INR",
        availability_status: "UNKNOWN",
      },
      {
        mode: "train",
        direction: "outbound",
        title: "Train 12951 Rajdhani",
        provider_id: "railcore",
        data_kind: "live_provider",
        carrier_or_operator: "Rajdhani Express",
        service_number: "12951",
        travel_class: "3A",
        route: "MMCT -> NDLS",
        price: 2200,
        currency: "INR",
        availability_status: "RAC",
        availability_detail: "RAC 12",
        availability_provider: "railcore",
        availability_checked_at: "2026-12-13T05:31:00Z",
      },
      {
        mode: "bus",
        direction: "outbound",
        title: "Bus IntrCity",
        provider_id: "apify",
        data_kind: "live_provider",
        carrier_or_operator: "IntrCity",
        route: "BOM -> DEL",
        price: 1500,
        currency: "INR",
        availability_status: "UNKNOWN",
      },
    ];
  }

  const html = renderToStaticMarkup(
    React.createElement(TripPlanResults, {
      planResult: resp,
      initialTab: "transport",
    })
  );

  // Train & Bus availability strips rendered; Flight seat availability must NOT be shown
  assert.match(html, /data-testid="transport-availability-train"/);
  assert.match(html, /data-testid="transport-availability-bus"/);
  assert.match(html, /tm-badge--warning">RAC 12/);
  assert.match(html, /tm-badge--muted">Unknown/);
  assert.match(html, /via railcore/);

  assert.doesNotMatch(html, /data-testid="transport-availability-flight"/);
  assert.doesNotMatch(html, /Recheck Availability/);
});

test("TripPlanResults and chat API handle context-reduction warnings, partial plans, failures, and legacy payloads safely", async () => {
  // 1. Normal response -> no context-reduction notice
  const normalResp = makeCompleteResponse();
  const normalHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, { planResult: normalResp })
  );
  assert.doesNotMatch(normalHtml, /data-testid="context-reduction-notice"/);

  // 2. Success with context-reduction warning -> renders non-misleading informational notice
  const reducedResp = makeCompleteResponse();
  reducedResp.warnings = [
    "Optional itinerary context was trimmed to fit AI prompt limits; core trip constraints were preserved.",
  ];
  const reducedHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, { planResult: reducedResp })
  );
  assert.match(reducedHtml, /data-testid="context-reduction-notice"/);
  assert.match(reducedHtml, /Optional background context was trimmed to fit AI processing limits/);
  assert.doesNotMatch(reducedHtml, /131072|estimated_tokens|openrouter|groq/i);

  // 3. Partial trip data + context warning -> preserves partial status badge and distinguishes notice
  const partialResp = makeCompleteResponse();
  partialResp.status = "completed_with_warnings";
  partialResp.warnings = [
    "Optional budget context was trimmed to fit AI prompt limits; verified totals were preserved.",
  ];
  const partialHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, { planResult: partialResp })
  );
  assert.match(partialHtml, /Plan Ready/);
  assert.match(partialHtml, /Some Estimates/);
  assert.match(partialHtml, /data-testid="context-reduction-notice"/);

  // 4. Failed response -> shows error banner, never shows context-reduction notice as success
  const failedResp = makeCompleteResponse();
  failedResp.status = "failed";
  failedResp.message = "Unable to plan trip.";
  failedResp.warnings = [
    "Optional itinerary context was trimmed to fit AI prompt limits; core trip constraints were preserved.",
  ];
  const failedHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, { planResult: failedResp })
  );
  assert.match(failedHtml, /We couldn’t finish building your plan/);
  assert.doesNotMatch(failedHtml, /data-testid="context-reduction-notice"/);

  // 5. Older response payload missing optional warnings arrays -> renders cleanly
  const legacyResp = makeCompleteResponse();
  delete (legacyResp as unknown as Record<string, unknown>).warnings;
  if (legacyResp.final_response) {
    delete (legacyResp.final_response as unknown as Record<string, unknown>).warnings;
  }
  const legacyHtml = renderToStaticMarkup(
    React.createElement(TripPlanResults, { planResult: legacyResp })
  );
  assert.match(legacyHtml, /Goa \(GOI\)/);
  assert.doesNotMatch(legacyHtml, /data-testid="context-reduction-notice"/);

  // 6. Chat API with and without optional warning field
  const origFetch = globalThis.fetch;
  try {
    globalThis.fetch = (async () =>
      new Response(
        JSON.stringify({ reply: "Pack light.", provider_id: "openrouter" }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      )) as typeof fetch;
    const chatNormal = await sendBuddyChatMessage({ message: "Hi", history: [] });
    assert.equal(chatNormal.reply, "Pack light.");
    assert.equal(chatNormal.warning, undefined);

    globalThis.fetch = (async () =>
      new Response(
        JSON.stringify({
          reply: "Pack light.",
          provider_id: "openrouter",
          warning: "History trimmed.",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      )) as typeof fetch;
    const chatWarn = await sendBuddyChatMessage({ message: "Hi", history: [] });
    assert.equal(chatWarn.warning, "History trimmed.");
  } finally {
    globalThis.fetch = origFetch;
  }
});

