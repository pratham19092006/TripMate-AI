import type {
  BudgetCategoryItem,
  SavedTripSummary,
  TravelPlanResponse,
  TripLineageResponse,
  TripModificationHistoryEntry,
  UnavailableSectionInfo,
  WorkflowStatus,
} from "../types/trip";

export interface CurrencyBudgetTotal {
  currency: string;
  totalBudget: number;
  tripCount: number;
}

export interface StatusDistributionItem {
  status: WorkflowStatus;
  label: string;
  count: number;
  percentage: number;
}

export interface DashboardTravelStats {
  totalTrips: number;
  upcomingCount: number;
  pastCount: number;
  completedCount: number;
  warningsCount: number;
  failedCount: number;
  totalVersions: number;
  totalPlannedDays: number;
  uniqueDestinations: string[];
  upcomingTrips: SavedTripSummary[];
  recentTrips: SavedTripSummary[];
  budgetByCurrency: CurrencyBudgetTotal[];
  statusDistribution: StatusDistributionItem[];
}

export interface InteractiveItineraryDayOverview {
  dayNumber: number;
  date: string | null;
  title: string;
  weatherSummary: string | null;
  activitiesCount: number;
  previewActivities: string[];
}

export interface InteractiveTripOverview {
  requestId: string;
  originalRequestId: string;
  source: string;
  destination: string;
  departureDate: string;
  returnDate: string;
  tripDurationDays: number;
  travelers: number;
  totalBudget: number | null;
  currency: string;
  status: WorkflowStatus;
  activeVersionNumber: number;
  totalVersions: number;
  versions: TravelPlanResponse[];
  summaryText: string;
  transportStatus: string;
  transportFlightsStatus: string;
  transportTrainsStatus: string;
  transportBusesStatus: string;
  transportOptionsCount: number;
  hotelsStatus: string;
  hotelsFound: number;
  hotelsSupportsLivePricing: boolean;
  hotelNamesPreview: string[];
  itineraryStatus: string;
  itineraryDays: InteractiveItineraryDayOverview[];
  budgetStatus: string;
  budgetUserAmount: number | null;
  budgetEstimatedTotal: number | null;
  budgetFitStatus: string | null;
  budgetCurrency: string;
  budgetCategories: BudgetCategoryItem[];
  budgetMissingCategories: string[];
  budgetUnconvertedTotals: Record<string, number>;
  warnings: string[];
  unavailableSections: UnavailableSectionInfo[];
  modificationHistory: TripModificationHistoryEntry[];
}

function getLocalTodayIso(): string {
  const now = new Date();
  const offset = now.getTimezoneOffset();
  return new Date(now.getTime() - offset * 60_000).toISOString().slice(0, 10);
}

/**
 * Compute travel statistics strictly from persisted SavedTripSummary records.
 * Never fabricates trips, cross-currency conversions, or estimated spending.
 */
export function computeDashboardTravelStats(
  trips: SavedTripSummary[],
  todayIso: string = getLocalTodayIso()
): DashboardTravelStats {
  const uniqueDestinations: string[] = [];
  const destSeen = new Set<string>();
  const currencyMap = new Map<string, CurrencyBudgetTotal>();

  let upcomingCount = 0;
  let pastCount = 0;
  let completedCount = 0;
  let warningsCount = 0;
  let failedCount = 0;
  let initializedCount = 0;
  let totalVersions = 0;
  let totalPlannedDays = 0;

  const upcomingTrips: SavedTripSummary[] = [];

  for (const trip of trips) {
    if (trip.departure_date >= todayIso) {
      upcomingCount += 1;
      upcomingTrips.push(trip);
    } else if (trip.return_date < todayIso) {
      pastCount += 1;
    }

    if (trip.status === "completed") completedCount += 1;
    else if (trip.status === "completed_with_warnings") warningsCount += 1;
    else if (trip.status === "failed") failedCount += 1;
    else initializedCount += 1;

    totalVersions += Math.max(1, trip.versions_count || 1);
    totalPlannedDays += Math.max(0, trip.trip_duration_days || 0);

    const destClean = trip.destination.trim();
    const destKey = destClean.toLowerCase();
    if (destClean && !destSeen.has(destKey)) {
      destSeen.add(destKey);
      uniqueDestinations.push(destClean);
    }

    const curr = trip.currency;
    const prevCurr = currencyMap.get(curr) ?? {
      currency: curr,
      totalBudget: 0,
      tripCount: 0,
    };
    currencyMap.set(curr, {
      currency: curr,
      totalBudget: Math.round((prevCurr.totalBudget + Number(trip.total_budget || 0)) * 100) / 100,
      tripCount: prevCurr.tripCount + 1,
    });
  }

  upcomingTrips.sort((a, b) => a.departure_date.localeCompare(b.departure_date));
  const recentTrips = [...trips].sort((a, b) => b.updated_at.localeCompare(a.updated_at));

  const totalTrips = trips.length;
  const rawStatuses: Array<{ status: WorkflowStatus; label: string; count: number }> = [
    { status: "completed", label: "Completed", count: completedCount },
    { status: "completed_with_warnings", label: "With Warnings", count: warningsCount },
    { status: "initialized", label: "Initialized", count: initializedCount },
    { status: "failed", label: "Failed", count: failedCount },
  ];

  const statusDistribution: StatusDistributionItem[] = rawStatuses
    .filter((item) => item.count > 0 && totalTrips > 0)
    .map((item) => ({
      ...item,
      percentage: Math.round((item.count / totalTrips) * 100),
    }));

  return {
    totalTrips,
    upcomingCount,
    pastCount,
    completedCount,
    warningsCount,
    failedCount,
    totalVersions,
    totalPlannedDays,
    uniqueDestinations,
    upcomingTrips,
    recentTrips,
    budgetByCurrency: Array.from(currencyMap.values()),
    statusDistribution,
  };
}

/**
 * Extract an interactive trip overview strictly from actual TravelPlanResponse & lineage records.
 */
export function buildInteractiveTripOverview(
  lineage: TripLineageResponse | null | undefined,
  selectedRequestId?: string | null
): InteractiveTripOverview | null {
  if (!lineage || lineage.versions.length === 0) return null;

  const targetId = selectedRequestId ?? lineage.active_request_id;
  const activeIdx = lineage.versions.findIndex((v) => v.request_id === targetId);
  const resolvedIdx = activeIdx >= 0 ? activeIdx : lineage.versions.length - 1;
  const plan = lineage.versions[resolvedIdx];
  const req = plan.normalized_request;
  const finalResp = plan.final_response ?? null;

  const warnings = Array.from(
    new Set([...(plan.warnings ?? []), ...(finalResp?.warnings ?? [])])
  );

  const itineraryDays: InteractiveItineraryDayOverview[] = (finalResp?.itinerary?.days ?? []).map(
    (day) => {
      const titles =
        day.items && day.items.length > 0
          ? day.items.map((item) => item.title)
          : day.activities ?? [];
      return {
        dayNumber: day.day_number,
        date: day.date,
        title: day.title,
        weatherSummary: day.weather_summary,
        activitiesCount: titles.length,
        previewActivities: titles.slice(0, 2),
      };
    }
  );

  return {
    requestId: plan.request_id,
    originalRequestId: lineage.original_request_id,
    source: req.source,
    destination: req.destination,
    departureDate: req.departure_date,
    returnDate: req.return_date,
    tripDurationDays: plan.trip_duration_days,
    travelers: req.travelers,
    totalBudget: req.total_budget,
    currency: req.currency,
    status: plan.status,
    activeVersionNumber: resolvedIdx + 1,
    totalVersions: lineage.versions.length,
    versions: lineage.versions,
    summaryText: finalResp?.summary_text ?? plan.message,
    transportStatus: finalResp?.transport?.status ?? "unavailable",
    transportFlightsStatus: finalResp?.transport?.flights_status ?? "unavailable",
    transportTrainsStatus: finalResp?.transport?.trains_status ?? "unavailable",
    transportBusesStatus: finalResp?.transport?.buses_status ?? "unavailable",
    transportOptionsCount: finalResp?.transport?.options?.length ?? 0,
    hotelsStatus: finalResp?.hotels?.status ?? "unavailable",
    hotelsFound: finalResp?.hotels?.total_found ?? 0,
    hotelsSupportsLivePricing: finalResp?.hotels?.supports_live_pricing ?? false,
    hotelNamesPreview: (finalResp?.hotels?.accommodations ?? [])
      .slice(0, 3)
      .map((h) => h.name),
    itineraryStatus: finalResp?.itinerary?.status ?? "unavailable",
    itineraryDays,
    budgetStatus: finalResp?.budget?.status ?? "unavailable",
    budgetUserAmount: finalResp?.budget?.user_budget ?? req.total_budget,
    budgetEstimatedTotal: finalResp?.budget?.total_estimated ?? null,
    budgetFitStatus: finalResp?.budget?.budget_fit_status ?? null,
    budgetCurrency: finalResp?.budget?.currency ?? req.currency,
    budgetCategories: finalResp?.budget?.categories ?? [],
    budgetMissingCategories: finalResp?.budget?.missing_cost_categories ?? [],
    budgetUnconvertedTotals: finalResp?.budget?.unconverted_totals ?? {},
    warnings,
    unavailableSections: finalResp?.unavailable_sections ?? [],
    modificationHistory: lineage.modification_history ?? [],
  };
}

