import type {
  SavedTripSummary,
  TravelPlanResponse,
  TripLineageResponse,
  TripModificationResponse,
  WorkflowStatus,
} from "../types/trip";

export type TripSortBy =
  | "updated_desc"
  | "created_desc"
  | "created_asc"
  | "departure_asc"
  | "departure_desc";

export type TripCategoryFilter =
  | "all"
  | "upcoming"
  | "past"
  | "original"
  | "modified"
  | "incomplete_or_failed";

export interface TripFilterCriteria {
  searchQuery: string;
  statusFilter: "all" | WorkflowStatus;
  destinationFilter: string;
  categoryFilter: TripCategoryFilter;
  dateFrom: string;
  dateTo: string;
  sortBy: TripSortBy;
}

export interface TripOrganizationLabels {
  lineageLabel: "Original" | "Modified Version";
  timeLabel: "Upcoming" | "In Progress" | "Past";
  healthLabel: "Completed" | "With Warnings" | "Incomplete / Failed";
}

export const DEFAULT_TRIP_FILTER_CRITERIA: TripFilterCriteria = {
  searchQuery: "",
  statusFilter: "all",
  destinationFilter: "all",
  categoryFilter: "all",
  dateFrom: "",
  dateTo: "",
  sortBy: "updated_desc",
};

function getTodayIso(): string {
  const now = new Date();
  const offset = now.getTimezoneOffset();
  return new Date(now.getTime() - offset * 60_000).toISOString().slice(0, 10);
}

/**
 * Derive honest organization labels from persisted trip metadata without fabricating state.
 */
export function classifyTripLabels(
  trip: SavedTripSummary,
  todayIso: string = getTodayIso()
): TripOrganizationLabels {
  const isModified = trip.version > 1 || trip.versions_count > 1 || trip.has_modifications;
  const lineageLabel = isModified ? "Modified Version" : "Original";

  let timeLabel: "Upcoming" | "In Progress" | "Past" = "Upcoming";
  if (trip.return_date < todayIso) {
    timeLabel = "Past";
  } else if (trip.departure_date <= todayIso && trip.return_date >= todayIso) {
    timeLabel = "In Progress";
  }

  let healthLabel: "Completed" | "With Warnings" | "Incomplete / Failed" = "Completed";
  if (trip.status === "completed_with_warnings") {
    healthLabel = "With Warnings";
  } else if (trip.status === "failed" || trip.status === "initialized") {
    healthLabel = "Incomplete / Failed";
  }

  return { lineageLabel, timeLabel, healthLabel };
}

/**
 * Collect unique sorted destination options present in the user's saved trips.
 */
export function extractUniqueTripDestinations(trips: SavedTripSummary[]): string[] {
  const seen = new Set<string>();
  const destinations: string[] = [];
  for (const trip of trips) {
    const clean = trip.destination.trim();
    const key = clean.toLowerCase();
    if (clean && !seen.has(key)) {
      seen.add(key);
      destinations.push(clean);
    }
  }
  return destinations.sort((a, b) => a.localeCompare(b));
}

/**
 * Filter and sort saved trips deterministically without triggering redundant API calls.
 */
export function filterAndSortTrips(
  trips: SavedTripSummary[],
  criteria: TripFilterCriteria,
  todayIso: string = getTodayIso()
): SavedTripSummary[] {
  const q = criteria.searchQuery.trim().toLowerCase();
  const destTarget =
    criteria.destinationFilter && criteria.destinationFilter !== "all"
      ? criteria.destinationFilter.trim().toLowerCase()
      : null;

  const filtered = trips.filter((trip) => {
    if (q) {
      const haystack =
        `${trip.source} ${trip.destination} ${trip.summary_text} ${trip.request_id}`.toLowerCase();
      if (!haystack.includes(q)) return false;
    }

    if (criteria.statusFilter !== "all" && trip.status !== criteria.statusFilter) {
      return false;
    }

    if (destTarget && trip.destination.trim().toLowerCase() !== destTarget) {
      return false;
    }

    if (criteria.dateFrom && trip.departure_date < criteria.dateFrom) {
      return false;
    }
    if (criteria.dateTo && trip.departure_date > criteria.dateTo) {
      return false;
    }

    if (criteria.categoryFilter !== "all") {
      const labels = classifyTripLabels(trip, todayIso);
      if (criteria.categoryFilter === "upcoming" && trip.departure_date < todayIso) {
        return false;
      }
      if (criteria.categoryFilter === "past" && labels.timeLabel !== "Past") {
        return false;
      }
      if (criteria.categoryFilter === "original" && labels.lineageLabel !== "Original") {
        return false;
      }
      if (criteria.categoryFilter === "modified" && labels.lineageLabel !== "Modified Version") {
        return false;
      }
      if (
        criteria.categoryFilter === "incomplete_or_failed" &&
        labels.healthLabel !== "Incomplete / Failed"
      ) {
        return false;
      }
    }

    return true;
  });

  const sorted = [...filtered];
  sorted.sort((a, b) => {
    switch (criteria.sortBy) {
      case "created_asc":
        return a.created_at.localeCompare(b.created_at);
      case "created_desc":
        return b.created_at.localeCompare(a.created_at);
      case "departure_asc":
        return a.departure_date.localeCompare(b.departure_date);
      case "departure_desc":
        return b.departure_date.localeCompare(a.departure_date);
      case "updated_desc":
      default:
        return b.updated_at.localeCompare(a.updated_at) || b.version - a.version;
    }
  });
  return sorted;
}

export function buildSavedSummaryFromPlan(
  plan: TravelPlanResponse,
  options: {
    originalRequestId?: string;
    parentRequestId?: string | null;
    version?: number;
    latestVersion?: number;
    versionsCount?: number;
    hasModifications?: boolean;
    updatedAt?: string;
  } = {}
): SavedTripSummary {
  const req = plan.normalized_request;
  const origId = options.originalRequestId ?? plan.request_id;
  const ver = options.version ?? 1;
  const versionsCount = options.versionsCount ?? 1;
  return {
    request_id: plan.request_id,
    original_request_id: origId,
    parent_request_id: options.parentRequestId ?? null,
    profile_id: plan.profile_id ?? null,
    version: ver,
    latest_version: options.latestVersion ?? ver,
    versions_count: versionsCount,
    status: plan.status,
    source: req.source,
    destination: req.destination,
    departure_date: req.departure_date,
    return_date: req.return_date,
    trip_duration_days: plan.trip_duration_days,
    travelers: req.travelers,
    total_budget: req.total_budget,
    currency: req.currency,
    summary_text: plan.final_response?.summary_text ?? plan.message,
    created_at: plan.created_at,
    updated_at: options.updatedAt ?? plan.created_at,
    has_modifications: options.hasModifications ?? versionsCount > 1,
  };
}

/**
 * Synchronize saved trip list & lineage cache after creating or modifying a trip.
 */
export function syncTripCreationInCache(
  trips: SavedTripSummary[],
  lineageCache: Record<string, TripLineageResponse>,
  plan: TravelPlanResponse
): {
  nextTrips: SavedTripSummary[];
  nextLineageCache: Record<string, TripLineageResponse>;
} {
  const summary = buildSavedSummaryFromPlan(plan);
  const nextTrips = [
    summary,
    ...trips.filter((t) => t.original_request_id !== summary.original_request_id),
  ];
  const nextLineageCache = {
    ...lineageCache,
    [plan.request_id]: {
      original_request_id: plan.request_id,
      active_request_id: plan.request_id,
      profile_id: plan.profile_id ?? null,
      versions: [plan],
      modification_history: [],
      total_versions: 1,
    },
  };
  return { nextTrips, nextLineageCache };
}

export function syncTripModificationInCache(
  trips: SavedTripSummary[],
  lineageCache: Record<string, TripLineageResponse>,
  modResult: TripModificationResponse
): {
  nextTrips: SavedTripSummary[];
  nextLineageCache: Record<string, TripLineageResponse>;
} {
  const updatedPlan = modResult.updated_plan;
  if (!updatedPlan) {
    return { nextTrips: trips, nextLineageCache: lineageCache };
  }

  const rootId = modResult.original_request_id;
  const existingLineage = lineageCache[rootId];
  const existingVersions = existingLineage?.versions ?? [];
  const nextVersions = existingVersions.some((v) => v.request_id === updatedPlan.request_id)
    ? existingVersions
    : [...existingVersions, updatedPlan];

  const nextLineage: TripLineageResponse = {
    original_request_id: rootId,
    active_request_id: updatedPlan.request_id,
    profile_id: updatedPlan.profile_id ?? existingLineage?.profile_id ?? null,
    versions: nextVersions,
    modification_history: modResult.modification_history ?? [],
    total_versions: nextVersions.length,
  };

  const prevSummary = trips.find((t) => t.original_request_id === rootId);
  const nextCount = Math.max((prevSummary?.versions_count ?? 1) + 1, nextVersions.length);
  const nextVer = Math.max(modResult.version, nextCount);

  const updatedSummary = buildSavedSummaryFromPlan(updatedPlan, {
    originalRequestId: rootId,
    parentRequestId: modResult.parent_request_id,
    version: nextVer,
    latestVersion: nextVer,
    versionsCount: nextCount,
    hasModifications: true,
    updatedAt: modResult.created_at,
  });

  const nextTrips = [
    updatedSummary,
    ...trips.filter((t) => t.original_request_id !== rootId),
  ];

  return {
    nextTrips,
    nextLineageCache: {
      ...lineageCache,
      [rootId]: nextLineage,
    },
  };
}

export function syncTripDeletionInCache(
  trips: SavedTripSummary[],
  lineageCache: Record<string, TripLineageResponse>,
  targetTrip: SavedTripSummary,
  deletedIds: string[],
  deleteLineage: boolean
): {
  nextTrips: SavedTripSummary[];
  nextLineageCache: Record<string, TripLineageResponse>;
  needsServerRefresh: boolean;
} {
  const rootId = targetTrip.original_request_id;
  const deletedSet = new Set(deletedIds);

  if (deleteLineage || targetTrip.versions_count <= 1) {
    const nextLineageCache = { ...lineageCache };
    delete nextLineageCache[rootId];
    return {
      nextTrips: trips.filter((t) => t.original_request_id !== rootId),
      nextLineageCache,
      needsServerRefresh: false,
    };
  }

  const cachedLineage = lineageCache[rootId];
  if (!cachedLineage) {
    return {
      nextTrips: trips.filter((t) => !deletedSet.has(t.request_id)),
      nextLineageCache: lineageCache,
      needsServerRefresh: true,
    };
  }

  const surviving = cachedLineage.versions.filter((v) => !deletedSet.has(v.request_id));
  if (surviving.length === 0) {
    const nextLineageCache = { ...lineageCache };
    delete nextLineageCache[rootId];
    return {
      nextTrips: trips.filter((t) => t.original_request_id !== rootId),
      nextLineageCache,
      needsServerRefresh: false,
    };
  }

  const newRootId = deletedSet.has(rootId) ? surviving[0].request_id : rootId;
  const latestPlan = surviving[surviving.length - 1];
  const filteredHistory = cachedLineage.modification_history.map((entry) => ({
    ...entry,
    original_request_id: newRootId,
    resulting_request_id:
      entry.resulting_request_id && deletedSet.has(entry.resulting_request_id)
        ? null
        : entry.resulting_request_id,
  }));

  const updatedLineage: TripLineageResponse = {
    original_request_id: newRootId,
    active_request_id: latestPlan.request_id,
    profile_id: cachedLineage.profile_id,
    versions: surviving,
    modification_history: filteredHistory,
    total_versions: surviving.length,
  };

  const nextLineageCache = { ...lineageCache };
  delete nextLineageCache[rootId];
  nextLineageCache[newRootId] = updatedLineage;

  const replacementSummary = buildSavedSummaryFromPlan(latestPlan, {
    originalRequestId: newRootId,
    parentRequestId: surviving.length > 1 ? surviving[surviving.length - 2].request_id : null,
    version: surviving.length,
    latestVersion: surviving.length,
    versionsCount: surviving.length,
    hasModifications: surviving.length > 1 || filteredHistory.length > 0,
    updatedAt: latestPlan.created_at,
  });

  const nextTrips = trips.map((t) =>
    t.original_request_id === rootId ? replacementSummary : t
  );

  return {
    nextTrips,
    nextLineageCache,
    needsServerRefresh: false,
  };
}

