import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertCircle,
  AlertTriangle,
  ArrowRight,
  Building2,
  CalendarDays,
  Compass,
  FolderOpen,
  History,
  Loader2,
  MapPin,
  Plane,
  RefreshCw,
  Sparkles,
  User,
  Wallet,
} from "lucide-react";
import {
  fetchProfileRecommendations,
  fetchProfileTripLineage,
  fetchProfileTrips,
  TripApiError,
} from "../services/api";
import type {
  RecommendationResponse,
  SavedTripSummary,
  TripLineageResponse,
  UserTravelProfile,
  WorkflowStatus,
} from "../types/trip";
import {
  buildInteractiveTripOverview,
  computeDashboardTravelStats,
} from "../utils/dashboardStats";
import { Badge, type BadgeVariant } from "./ui/Badge";
import { Button } from "./ui/Button";
import { Card, StatTile } from "./ui/Card";
import { DestinationVisual } from "./ui/DestinationVisual";

interface TravelDashboardProps {
  activeProfile: UserTravelProfile | null;
  sharedTrips?: SavedTripSummary[];
  sharedRecommendations?: RecommendationResponse | null;
  sharedLineageCache?: Record<string, TripLineageResponse>;
  sharedLoading?: boolean;
  sharedError?: string | null;
  sharedRecWarning?: string | null;
  onRefreshRequested?: () => Promise<void>;
  onLoadLineage?: (requestId: string) => Promise<TripLineageResponse>;
  initialTrips?: SavedTripSummary[];
  initialRecommendations?: RecommendationResponse | null;
  initialSelectedLineage?: TripLineageResponse | null;
  initialLoading?: boolean;
  initialError?: string | null;
  onStartNewTrip: (destination?: string) => void;
  onOpenTripLineage: (lineage: TripLineageResponse) => void;
  onNavigateToExplore: () => void;
  onNavigateToSavedTrips: () => void;
  onNavigateToProfile: () => void;
}

function statusBadgeMeta(status: WorkflowStatus): { label: string; variant: BadgeVariant } {
  switch (status) {
    case "completed":
      return { label: "Completed", variant: "success" };
    case "completed_with_warnings":
      return { label: "With Warnings", variant: "warning" };
    case "failed":
      return { label: "Failed", variant: "error" };
    default:
      return { label: "Initialized", variant: "violet" };
  }
}

function statusBarColor(status: WorkflowStatus): string {
  switch (status) {
    case "completed":
      return "#22c55e";
    case "completed_with_warnings":
      return "#f59e0b";
    case "failed":
      return "#ef4444";
    default:
      return "#5b46f6";
  }
}

function formatMoney(amount: number, currency: string): string {
  try {
    return new Intl.NumberFormat(currency === "INR" ? "en-IN" : "en-US", {
      style: "currency",
      currency,
      minimumFractionDigits: 0,
      maximumFractionDigits: 2,
    }).format(amount);
  } catch {
    return `${currency} ${amount}`;
  }
}

function formatDateTime(raw: string): string {
  const parsed = new Date(raw);
  if (Number.isNaN(parsed.getTime())) return raw;
  return parsed.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export const TravelDashboard: React.FC<TravelDashboardProps> = ({
  activeProfile,
  sharedTrips,
  sharedRecommendations,
  sharedLineageCache,
  sharedLoading,
  sharedError,
  sharedRecWarning,
  onRefreshRequested,
  onLoadLineage,
  initialTrips,
  initialRecommendations,
  initialSelectedLineage = null,
  initialLoading = false,
  initialError = null,
  onStartNewTrip,
  onOpenTripLineage,
  onNavigateToExplore,
  onNavigateToSavedTrips,
  onNavigateToProfile,
}) => {
  const [localTrips, setLocalTrips] = useState<SavedTripSummary[]>(initialTrips ?? []);
  const [localRecommendations, setLocalRecommendations] =
    useState<RecommendationResponse | null>(initialRecommendations ?? null);
  const [selectedRootId, setSelectedRootId] = useState<string | null>(
    initialSelectedLineage?.original_request_id ?? null
  );
  const [localSelectedLineage, setLocalSelectedLineage] = useState<TripLineageResponse | null>(
    initialSelectedLineage
  );
  const [selectedVersionId, setSelectedVersionId] = useState<string | null>(
    initialSelectedLineage?.active_request_id ?? null
  );
  const [showModificationHistory, setShowModificationHistory] = useState(false);

  const [localLoading, setLocalLoading] = useState<boolean>(initialLoading);
  const [isInspectingTripId, setIsInspectingTripId] = useState<string | null>(null);
  const [localError, setLocalError] = useState<string | null>(initialError);
  const [localRecWarning, setLocalRecWarning] = useState<string | null>(null);

  const trips = sharedTrips ?? localTrips;
  const recommendations =
    sharedRecommendations !== undefined ? sharedRecommendations : localRecommendations;
  const isLoading = sharedLoading ?? localLoading;
  const errorMessage = localError ?? sharedError ?? null;
  const recWarning = sharedRecWarning ?? localRecWarning;

  const selectedLineage = useMemo(() => {
    if (sharedLineageCache) {
      if (selectedRootId && sharedLineageCache[selectedRootId]) {
        return sharedLineageCache[selectedRootId];
      }
      if (trips.length > 0 && sharedLineageCache[trips[0].original_request_id]) {
        return sharedLineageCache[trips[0].original_request_id];
      }
    }
    return localSelectedLineage;
  }, [sharedLineageCache, selectedRootId, trips, localSelectedLineage]);

  const loadDashboardData = useCallback(async () => {
    if (!activeProfile) return;
    if (onRefreshRequested) {
      setLocalError(null);
      await onRefreshRequested();
      return;
    }
    setLocalLoading(true);
    setLocalError(null);
    setLocalRecWarning(null);

    const [tripsResult, recResult] = await Promise.allSettled([
      fetchProfileTrips(activeProfile.profile_id),
      fetchProfileRecommendations(activeProfile.profile_id),
    ]);

    if (tripsResult.status === "fulfilled") {
      const loadedTrips = tripsResult.value.trips;
      setLocalTrips(loadedTrips);

      if (loadedTrips.length > 0) {
        try {
          const targetId = loadedTrips[0].request_id;
          const lineage = await fetchProfileTripLineage(activeProfile.profile_id, targetId);
          setLocalSelectedLineage(lineage);
          setSelectedRootId(lineage.original_request_id);
          setSelectedVersionId(lineage.active_request_id);
        } catch {
          setLocalSelectedLineage(null);
          setSelectedRootId(null);
          setSelectedVersionId(null);
        }
      } else {
        setLocalSelectedLineage(null);
        setSelectedRootId(null);
        setSelectedVersionId(null);
      }
    } else {
      const reason = tripsResult.reason;
      setLocalError(
        reason instanceof TripApiError
          ? reason.message
          : "Unable to load saved trip records for the dashboard."
      );
    }

    if (recResult.status === "fulfilled") {
      setLocalRecommendations(recResult.value);
    } else {
      setLocalRecommendations(null);
      setLocalRecWarning(
        "Personalized destination recommendations are temporarily unavailable."
      );
    }

    setLocalLoading(false);
  }, [activeProfile, onRefreshRequested]);

  useEffect(() => {
    if (!activeProfile) return;
    if (sharedTrips !== undefined) {
      // Auto-load overview once for the newest synced trip when not yet cached
      if (
        trips.length > 0 &&
        onLoadLineage &&
        sharedLineageCache &&
        !sharedLineageCache[trips[0].original_request_id] &&
        isInspectingTripId === null
      ) {
        const target = trips[0];
        onLoadLineage(target.request_id)
          .then((lineage) => {
            setSelectedRootId((prev) => prev ?? lineage.original_request_id);
            setSelectedVersionId((prev) => prev ?? lineage.active_request_id);
          })
          .catch(() => {
            // Non-blocking overview fetch
          });
      }
      return;
    }
    if (
      initialTrips !== undefined ||
      initialRecommendations !== undefined ||
      initialSelectedLineage !== null ||
      initialLoading ||
      initialError !== null
    ) {
      return;
    }
    loadDashboardData();
  }, [
    activeProfile,
    sharedTrips,
    sharedLineageCache,
    trips,
    onLoadLineage,
    isInspectingTripId,
    initialTrips,
    initialRecommendations,
    initialSelectedLineage,
    initialLoading,
    initialError,
    loadDashboardData,
  ]);

  const stats = useMemo(() => computeDashboardTravelStats(trips), [trips]);
  const tripOverview = useMemo(
    () => buildInteractiveTripOverview(selectedLineage, selectedVersionId),
    [selectedLineage, selectedVersionId]
  );

  const handleInspectTrip = async (trip: SavedTripSummary) => {
    if (!activeProfile) return;
    setSelectedRootId(trip.original_request_id);
    setShowModificationHistory(false);

    if (sharedLineageCache?.[trip.original_request_id]) {
      setSelectedVersionId(sharedLineageCache[trip.original_request_id].active_request_id);
      return;
    }

    setIsInspectingTripId(trip.request_id);
    setLocalError(null);
    try {
      const lineage = onLoadLineage
        ? await onLoadLineage(trip.request_id)
        : await fetchProfileTripLineage(activeProfile.profile_id, trip.request_id);
      setLocalSelectedLineage(lineage);
      setSelectedRootId(lineage.original_request_id);
      setSelectedVersionId(lineage.active_request_id);
    } catch (err) {
      setLocalError(
        err instanceof TripApiError ? err.message : "Unable to load trip overview details."
      );
    } finally {
      setIsInspectingTripId(null);
    }
  };

  const budgetBarMax = useMemo(() => {
    if (!tripOverview || tripOverview.budgetCategories.length === 0) return 0;
    return Math.max(
      ...tripOverview.budgetCategories.map((c) => Math.max(0, c.estimated_amount)),
      1
    );
  }, [tripOverview]);

  return (
    <section
      className="tm-planner-stage"
      id="travel-dashboard-section"
      data-testid="travel-dashboard"
    >
      <div className="tm-planner-stage__backdrop" aria-hidden="true" />

      {/* 1. Welcome & Travel Profile Summary */}
      <div className="tm-planner-heading">
        <h2>
          {activeProfile?.display_name
            ? `Welcome Back, ${activeProfile.display_name}`
            : "Your Interactive Travel Dashboard"}
        </h2>
        <p>
          Review your travel preferences, track saved &amp; upcoming trips, explore personalized
          matches, and inspect itinerary or budget summaries at a glance.
        </p>
      </div>

      <Card className="tm-form-card">
        {errorMessage && (
          <div className="tm-alert tm-alert--error" role="alert">
            <AlertCircle size={18} style={{ flexShrink: 0, marginTop: 1 }} />
            <span>{errorMessage}</span>
          </div>
        )}

        {recWarning && (
          <div className="tm-alert tm-alert--warning">
            <AlertTriangle size={18} style={{ flexShrink: 0, marginTop: 1 }} />
            <span>{recWarning}</span>
          </div>
        )}

        <div className="tm-dashboard-welcome">
          <div>
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <User size={18} color="#5B46F6" />
              <h3 className="tm-results-header__title" style={{ fontSize: "1.15rem" }}>
                {activeProfile
                  ? activeProfile.display_name || "Saved Travel Profile"
                  : "No Travel Profile Selected"}
              </h3>
              {activeProfile ? (
                <Badge variant="violet">ID: {activeProfile.profile_id}</Badge>
              ) : (
                <Badge variant="muted">Guest View</Badge>
              )}
            </div>

            {activeProfile ? (
              <div className="tm-profile-context-bar__meta" style={{ marginTop: 8 }}>
                {activeProfile.preferred_currency && (
                  <span>Currency: {activeProfile.preferred_currency}</span>
                )}
                {activeProfile.travel_style && <span>Style: {activeProfile.travel_style}</span>}
                {activeProfile.preferred_trip_pace && (
                  <span>Pace: {activeProfile.preferred_trip_pace}</span>
                )}
                {activeProfile.preferred_travel_types.length > 0 && (
                  <span>
                    Interests: {activeProfile.preferred_travel_types.slice(0, 4).join(", ")}
                  </span>
                )}
                {activeProfile.preferred_destinations.length > 0 && (
                  <span>
                    Wishlist: {activeProfile.preferred_destinations.slice(0, 4).join(", ")}
                  </span>
                )}
              </div>
            ) : (
              <p className="tm-note-text" style={{ marginTop: 6 }}>
                Create a Travel Profile to persist your trip history, unlock travel statistics, and
                enable personalized recommendations across sessions.
              </p>
            )}
          </div>

          <div className="tm-nl-actions">
            <Button type="button" variant="primary" size="sm" onClick={() => onStartNewTrip()}>
              <Sparkles size={15} />
              Start a New Trip
            </Button>
            <Button type="button" variant="secondary" size="sm" onClick={onNavigateToExplore}>
              <Compass size={15} />
              Explore
            </Button>
            <Button type="button" variant="secondary" size="sm" onClick={onNavigateToSavedTrips}>
              <History size={15} />
              Saved Trips
            </Button>
            <Button type="button" variant="outline" size="sm" onClick={onNavigateToProfile}>
              <User size={15} />
              Profile
            </Button>
            {activeProfile && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={loadDashboardData}
                disabled={isLoading}
                aria-label="Refresh Dashboard"
              >
                <RefreshCw size={14} className={isLoading ? "tm-spin" : ""} />
                Refresh
              </Button>
            )}
          </div>
        </div>

        {/* Loading indicator */}
        {isLoading && (
          <div className="tm-alert tm-alert--violet" role="status" style={{ marginTop: 16, marginBottom: 0 }}>
            <Loader2 size={18} className="tm-spin" />
            <span>Loading saved trips, recommendations, and travel statistics...</span>
          </div>
        )}

        {/* 2. Real Travel Statistics Derived Strictly from Saved Records */}
        <div className="tm-section" style={{ marginTop: 18, paddingTop: 18 }}>
          <div className="tm-section__header">
            <h4 className="tm-section__title">Travel Statistics Overview</h4>
            <Badge variant="muted">Derived from saved trips only</Badge>
          </div>

          <div className="tm-result-meta-grid">
            <StatTile
              label="Saved Trips"
              value={
                <span>
                  {stats.totalTrips}{" "}
                  <span style={{ fontSize: "0.78rem", fontWeight: 500, color: "var(--color-text-secondary)" }}>
                    ({stats.upcomingCount} upcoming)
                  </span>
                </span>
              }
            />
            <StatTile
              label="Destinations Planned"
              value={stats.uniqueDestinations.length}
            />
            <StatTile
              label="Planned Days & Versions"
              value={`${stats.totalPlannedDays}d · ${stats.totalVersions} v`}
            />
            <StatTile
              label="Planned Budgets"
              value={
                stats.budgetByCurrency.length > 0
                  ? stats.budgetByCurrency
                      .map((b) => formatMoney(b.totalBudget, b.currency))
                      .join(" + ")
                  : "No trips yet"
              }
            />
          </div>

          {/* Lightweight Trip Status Proportional Bar (only rendered when trips exist) */}
          {stats.statusDistribution.length > 0 && (
            <div className="tm-dashboard-status-bar-wrap" data-testid="dashboard-status-chart">
              <div className="tm-dashboard-bar" role="img" aria-label="Trip status distribution">
                {stats.statusDistribution.map((item) => (
                  <div
                    key={item.status}
                    style={{
                      width: `${Math.max(item.percentage, 4)}%`,
                      backgroundColor: statusBarColor(item.status),
                    }}
                    title={`${item.label}: ${item.count} (${item.percentage}%)`}
                  />
                ))}
              </div>
              <div className="tm-dashboard-legend">
                {stats.statusDistribution.map((item) => (
                  <span key={item.status} className="tm-dashboard-legend__item">
                    <span
                      className="tm-dashboard-legend__dot"
                      style={{ backgroundColor: statusBarColor(item.status) }}
                    />
                    {item.label}: {item.count} ({item.percentage}%)
                  </span>
                ))}
              </div>
            </div>
          )}
        </div>
      </Card>

      {/* 3. Saved Trips & Personalized Recommendations 2-Column Grid */}
      <div className="tm-results-shell" style={{ marginTop: 22 }}>
        <div className="tm-dashboard-two-col">
          {/* Left Column: Recent & Upcoming Saved Trips */}
          <Card>
            <div className="tm-section__header">
              <h3 className="tm-section__title" style={{ fontSize: "1.1rem" }}>
                <History size={17} color="#5B46F6" />
                Recent &amp; Upcoming Trips
              </h3>
              <Button type="button" variant="outline" size="sm" onClick={onNavigateToSavedTrips}>
                All Trips
                <ArrowRight size={13} />
              </Button>
            </div>

            {!activeProfile ? (
              <div className="tm-empty-state">
                <p style={{ margin: "0 0 10px" }}>
                  No active profile yet. Create a Travel Profile or start planning a trip right away.
                </p>
                <Button type="button" variant="secondary" size="sm" onClick={onNavigateToProfile}>
                  Open Travel Profile
                </Button>
              </div>
            ) : stats.recentTrips.length === 0 ? (
              <div className="tm-empty-state" data-testid="dashboard-trips-empty">
                <p style={{ margin: "0 0 10px" }}>
                  No saved trips yet for <strong>{activeProfile.profile_id}</strong>.
                </p>
                <Button type="button" variant="primary" size="sm" onClick={() => onStartNewTrip()}>
                  Plan Your First Trip
                </Button>
              </div>
            ) : (
              <div className="tm-itinerary-list">
                {stats.recentTrips.slice(0, 4).map((trip) => {
                  const meta = statusBadgeMeta(trip.status);
                  const isUpcoming = stats.upcomingTrips.some((u) => u.request_id === trip.request_id);
                  const isActiveOverview = tripOverview?.originalRequestId === trip.original_request_id;
                  return (
                    <div
                      key={trip.request_id}
                      className={`tm-item-card ${isActiveOverview ? "is-highlighted" : ""}`}
                      data-testid={`dashboard-trip-${trip.request_id}`}
                    >
                      <div className="tm-item-card__top">
                        <strong className="tm-item-card__title">
                          {trip.source} → {trip.destination}
                        </strong>
                        <Badge variant={meta.variant}>{meta.label}</Badge>
                      </div>

                      <div className="tm-item-card__badges">
                        {isUpcoming && <Badge variant="violet">Upcoming</Badge>}
                        <Badge variant="muted">
                          {trip.versions_count > 1
                            ? `v${trip.version} (${trip.versions_count} versions)`
                            : `v${trip.version}`}
                        </Badge>
                        <Badge variant="muted">
                          {trip.total_budget != null
                            ? formatMoney(trip.total_budget, trip.currency)
                            : "No budget cap"}
                        </Badge>
                      </div>

                      <div className="tm-item-card__meta">
                        <CalendarDays size={12} style={{ verticalAlign: "text-bottom", marginRight: 4 }} />
                        {trip.departure_date} to {trip.return_date} · {trip.trip_duration_days}d
                      </div>

                      <div className="tm-nl-actions" style={{ marginTop: 4 }}>
                        <Button
                          type="button"
                          variant="secondary"
                          size="sm"
                          onClick={() => handleInspectTrip(trip)}
                          disabled={isInspectingTripId !== null}
                        >
                          {isInspectingTripId === trip.request_id ? (
                            <Loader2 size={13} className="tm-spin" />
                          ) : (
                            <FolderOpen size={13} />
                          )}
                          Inspect Overview
                        </Button>
                        {isActiveOverview && selectedLineage && (
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            onClick={() => onOpenTripLineage(selectedLineage)}
                          >
                            Open Full Plan
                            <ArrowRight size={13} />
                          </Button>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </Card>

          {/* Right Column: Personalized Destination Recommendations */}
          <Card>
            <div className="tm-section__header">
              <h3 className="tm-section__title" style={{ fontSize: "1.1rem" }}>
                <Compass size={17} color="#5B46F6" />
                Personalized Recommendations
              </h3>
              <Button type="button" variant="outline" size="sm" onClick={onNavigateToExplore}>
                Explore All
                <ArrowRight size={13} />
              </Button>
            </div>

            {!recommendations || recommendations.status === "insufficient_data" ? (
              <div className="tm-empty-state" data-testid="dashboard-recs-empty">
                <p style={{ margin: "0 0 10px" }}>
                  {recommendations?.insufficient_data_reasons[0] ??
                    "Add travel interests or open Explore to generate deterministic destination matches."}
                </p>
                <Button type="button" variant="secondary" size="sm" onClick={onNavigateToExplore}>
                  Open Explore
                </Button>
              </div>
            ) : recommendations.destinations.length === 0 ? (
              <div className="tm-empty-state">
                No destination matches found yet. Try updating your Travel Profile preferences.
              </div>
            ) : (
              <div className="tm-itinerary-list">
                {recommendations.destinations.slice(0, 4).map((dest) => (
                  <div
                    key={dest.destination}
                    className="tm-visual-card"
                    data-testid={`dashboard-rec-${dest.destination}`}
                  >
                    <DestinationVisual
                      destination={dest.destination}
                      subtitle={dest.country_or_region}
                      badgeText={`${dest.match_score}% Match`}
                      height={112}
                    />
                    <div className="tm-visual-card__body">
                      <div className="tm-item-card__top">
                        <strong className="tm-item-card__title">
                          <MapPin size={14} color="#5B46F6" style={{ verticalAlign: "text-bottom", marginRight: 4 }} />
                          {dest.destination}{" "}
                          <span style={{ fontWeight: 500, color: "var(--color-text-secondary)", fontSize: "0.8rem" }}>
                            ({dest.country_or_region})
                          </span>
                        </strong>
                        <Badge variant={dest.match_score >= 70 ? "success" : "violet"}>
                          {dest.match_score}% Match
                        </Badge>
                      </div>

                      <div className="tm-item-card__badges">
                        {dest.previously_visited && <Badge variant="muted">Previously Visited</Badge>}
                        {dest.matched_preferences.slice(0, 3).map((pref) => (
                          <Badge key={pref} variant="violet">
                            {pref}
                          </Badge>
                        ))}
                      </div>

                      <p className="tm-note-text" style={{ marginTop: 0, color: "var(--color-text-primary)" }}>
                        {dest.explanation}
                      </p>

                      <div className="tm-visual-card__footer">
                        <Button
                          type="button"
                          variant="secondary"
                          size="sm"
                          onClick={() => onStartNewTrip(dest.destination)}
                        >
                          Plan Trip Here
                        </Button>
                        <Button type="button" variant="outline" size="sm" onClick={onNavigateToExplore}>
                          Explore Places
                        </Button>
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </Card>
        </div>

        {/* 4. Interactive Selected Trip Overview */}
        {tripOverview && (
          <Card>
            <DestinationVisual
              destination={tripOverview.destination}
              subtitle={`${tripOverview.source} → ${tripOverview.destination} · ${tripOverview.departureDate} to ${tripOverview.returnDate}`}
              badgeText={`v${tripOverview.activeVersionNumber} of ${tripOverview.totalVersions}`}
              height={138}
            />
            <div className="tm-profile-header" data-testid="dashboard-trip-overview" style={{ marginTop: 14 }}>
              <div>
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <h3 className="tm-results-header__title" style={{ fontSize: "1.2rem" }}>
                    Trip Overview: {tripOverview.source} → {tripOverview.destination}
                  </h3>
                  <Badge variant={statusBadgeMeta(tripOverview.status).variant}>
                    {statusBadgeMeta(tripOverview.status).label}
                  </Badge>
                  <Badge variant="violet">
                    v{tripOverview.activeVersionNumber} of {tripOverview.totalVersions}
                  </Badge>
                </div>
                <p className="tm-note-text" style={{ marginTop: 4 }}>
                  {tripOverview.departureDate} to {tripOverview.returnDate} ·{" "}
                  {tripOverview.tripDurationDays} day(s) · {tripOverview.travelers} traveler(s) ·{" "}
                  {tripOverview.summaryText}
                </p>
              </div>

              <div className="tm-nl-actions">
                {tripOverview.modificationHistory.length > 0 && (
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    onClick={() => setShowModificationHistory((prev) => !prev)}
                  >
                    <History size={14} />
                    {showModificationHistory
                      ? "Hide Modification History"
                      : `View Modification History (${tripOverview.modificationHistory.length})`}
                  </Button>
                )}
                {selectedLineage && (
                  <Button
                    type="button"
                    variant="primary"
                    size="sm"
                    onClick={() => onOpenTripLineage(selectedLineage)}
                  >
                    Open Full Trip &amp; Modify
                    <ArrowRight size={14} />
                  </Button>
                )}
              </div>
            </div>

            {/* Version Switcher Pills */}
            {tripOverview.totalVersions > 1 && (
              <div className="tm-version-pills" style={{ marginTop: 12 }}>
                <span className="tm-note-text" style={{ margin: 0 }}>
                  Inspect Version:
                </span>
                {tripOverview.versions.map((ver, idx) => (
                  <button
                    key={ver.request_id}
                    type="button"
                    className={`tm-chip ${
                      ver.request_id === tripOverview.requestId ? "is-selected" : ""
                    }`}
                    style={{ padding: "5px 12px", fontSize: "0.8rem" }}
                    onClick={() => setSelectedVersionId(ver.request_id)}
                  >
                    {idx === 0 ? "v1 (Original)" : `v${idx + 1}`}
                  </button>
                ))}
              </div>
            )}

            {/* Warnings & Unavailable Sections */}
            {(tripOverview.warnings.length > 0 || tripOverview.unavailableSections.length > 0) && (
              <div className="tm-alert tm-alert--warning" style={{ marginTop: 14, marginBottom: 0 }}>
                <AlertTriangle size={17} style={{ flexShrink: 0, marginTop: 2 }} />
                <div>
                  <strong>Notices &amp; Unavailable Sections</strong>
                  <ul style={{ margin: "6px 0 0", paddingLeft: 18 }}>
                    {tripOverview.warnings.map((w, i) => (
                      <li key={`w-${i}`}>{w}</li>
                    ))}
                    {tripOverview.unavailableSections.map((sec, i) => (
                      <li key={`u-${i}`}>
                        <strong>{sec.section}</strong> ({sec.status}): {sec.reason}
                      </li>
                    ))}
                  </ul>
                </div>
              </div>
            )}

            {/* Modification History Drawer */}
            {showModificationHistory && tripOverview.modificationHistory.length > 0 && (
              <div className="tm-mod-preview-card" data-testid="dashboard-mod-history">
                <h4 className="tm-section__title" style={{ fontSize: "0.95rem", marginBottom: 10 }}>
                  Modification History
                </h4>
                <div className="tm-mod-diff-list" style={{ marginBottom: 0 }}>
                  {tripOverview.modificationHistory.map((entry) => (
                    <div key={entry.modification_id} className="tm-mod-diff-row">
                      <div>
                        <strong>v{entry.version}</strong> · {entry.message}
                        <div className="tm-item-card__meta">
                          {entry.summary} · {formatDateTime(entry.timestamp)}
                        </div>
                      </div>
                      <Badge variant={entry.status === "failed" ? "error" : "success"}>
                        {entry.status}
                      </Badge>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Interactive Summaries Grid: Transport, Stays, Itinerary, Budget */}
            <div className="tm-dashboard-two-col" style={{ marginTop: 18 }}>
              {/* Transport & Hotels */}
              <div className="tm-dashboard-subcard">
                <h4 className="tm-section__title" style={{ fontSize: "0.95rem", marginBottom: 10 }}>
                  <Plane size={15} color="#5B46F6" />
                  Transport &amp; Accommodation Summary
                </h4>
                <div className="tm-itinerary-list">
                  <div className="tm-slot-row">
                    <div className="tm-item-card__top">
                      <strong>Transport ({tripOverview.transportOptionsCount} options)</strong>
                      <Badge variant="muted">{tripOverview.transportStatus}</Badge>
                    </div>
                    <span className="tm-item-card__meta">
                      Flights: {tripOverview.transportFlightsStatus} · Trains:{" "}
                      {tripOverview.transportTrainsStatus} · Buses: {tripOverview.transportBusesStatus}
                    </span>
                  </div>

                  <div className="tm-slot-row">
                    <div className="tm-item-card__top">
                      <strong>
                        <Building2 size={13} style={{ verticalAlign: "text-bottom", marginRight: 4 }} />
                        Accommodations ({tripOverview.hotelsFound} found)
                      </strong>
                      <Badge variant="muted">{tripOverview.hotelsStatus}</Badge>
                    </div>
                    <span className="tm-item-card__meta">
                      {tripOverview.hotelNamesPreview.length > 0
                        ? `Sample listings: ${tripOverview.hotelNamesPreview.join(", ")}`
                        : "Place discovery data not available for this trip."}
                      {!tripOverview.hotelsSupportsLivePricing &&
                        " · Live room pricing/booking not supported"}
                    </span>
                  </div>
                </div>
              </div>

              {/* Budget Breakdown */}
              <div className="tm-dashboard-subcard">
                <h4 className="tm-section__title" style={{ fontSize: "0.95rem", marginBottom: 10 }}>
                  <Wallet size={15} color="#5B46F6" />
                  Budget Breakdown
                </h4>
                <div className="tm-item-card__meta" style={{ marginBottom: 8 }}>
                  User budget:{" "}
                  <strong>
                    {tripOverview.budgetUserAmount !== null
                      ? formatMoney(tripOverview.budgetUserAmount, tripOverview.budgetCurrency)
                      : "Not set"}
                  </strong>{" "}
                  · Estimated total:{" "}
                  <strong>
                    {tripOverview.budgetEstimatedTotal !== null
                      ? formatMoney(tripOverview.budgetEstimatedTotal, tripOverview.budgetCurrency)
                      : "Incomplete pricing"}
                  </strong>
                  {tripOverview.budgetFitStatus && ` (${tripOverview.budgetFitStatus})`}
                </div>

                {tripOverview.budgetCategories.length === 0 ? (
                  <div className="tm-empty-state" style={{ padding: 12 }}>
                    No quoted or estimated cost categories recorded for this trip.
                  </div>
                ) : (
                  <div className="tm-itinerary-list">
                    {tripOverview.budgetCategories.map((cat) => {
                      const pctWidth =
                        budgetBarMax > 0
                          ? Math.min(100, Math.round((Math.max(0, cat.estimated_amount) / budgetBarMax) * 100))
                          : 0;
                      return (
                        <div key={cat.category} className="tm-slot-row">
                          <div className="tm-item-card__top">
                            <span style={{ textTransform: "capitalize", fontWeight: 600, fontSize: "0.85rem" }}>
                              {cat.category}
                            </span>
                            <span className="tabular-nums" style={{ fontSize: "0.85rem", fontWeight: 600 }}>
                              {formatMoney(cat.estimated_amount, cat.currency)} ({cat.status})
                            </span>
                          </div>
                          {cat.estimated_amount > 0 && (
                            <div className="tm-mini-progress">
                              <div style={{ width: `${pctWidth}%` }} />
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}

                {tripOverview.budgetMissingCategories.length > 0 && (
                  <p className="tm-note-text">
                    Unquoted categories: {tripOverview.budgetMissingCategories.join(", ")}
                  </p>
                )}
              </div>
            </div>

            {/* Day-Wise Itinerary Overview */}
            <div className="tm-section">
              <div className="tm-section__header">
                <h4 className="tm-section__title" style={{ fontSize: "0.95rem" }}>
                  <CalendarDays size={15} color="#5B46F6" />
                  Day-Wise Itinerary Overview
                </h4>
                <Badge variant="muted">{tripOverview.itineraryStatus}</Badge>
              </div>

              {tripOverview.itineraryDays.length === 0 ? (
                <div className="tm-empty-state" style={{ padding: 14 }}>
                  No itinerary days available for this trip version.
                </div>
              ) : (
                <div className="tm-item-grid">
                  {tripOverview.itineraryDays.map((day) => (
                    <div key={day.dayNumber} className="tm-item-card">
                      <div className="tm-item-card__top">
                        <strong className="tm-item-card__title">
                          Day {day.dayNumber}: {day.title}
                        </strong>
                        <Badge variant="muted">{day.activitiesCount} item(s)</Badge>
                      </div>
                      {day.date && <div className="tm-item-card__meta">{day.date}</div>}
                      {day.weatherSummary && (
                        <div className="tm-item-card__meta">Weather: {day.weatherSummary}</div>
                      )}
                      {day.previewActivities.length > 0 && (
                        <div className="tm-note-text" style={{ marginTop: 2 }}>
                          Highlights: {day.previewActivities.join(" · ")}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          </Card>
        )}
      </div>
    </section>
  );
};

