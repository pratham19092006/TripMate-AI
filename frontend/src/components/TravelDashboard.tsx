import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertCircle,
  AlertTriangle,
  ArrowRight,
  Building2,
  CalendarDays,
  CheckCircle2,
  Clock,
  Compass,
  CreditCard,
  History,
  Loader2,
  Map as MapIcon,
  MapPin,
  Plane,
  RefreshCw,
  Rocket,
  ShieldCheck,
  Sparkles,
  TrainFront,
  User,
  Users,
  Wallet,
  Zap,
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
import { formatPlaceWithCode, parseRouteEndpoints } from "../utils/journeyOverview";
import { Badge, type BadgeVariant } from "./ui/Badge";
import { Button } from "./ui/Button";
import { Card } from "./ui/Card";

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
      return { label: "Plan Ready", variant: "success" };
    case "failed":
      return { label: "Failed", variant: "error" };
    default:
      return { label: "Initialized", variant: "violet" };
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
  const [recPhotos, setRecPhotos] = useState<Record<string, string>>({});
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

  useEffect(() => {
    if (typeof window === "undefined" || !recommendations?.destinations?.length) return;
    let cancelled = false;
    const missing = recommendations.destinations
      .slice(0, 4)
      .map((d) => d.destination)
      .filter((name) => name && !recPhotos[name]);
    if (missing.length === 0) return;

    Promise.all(
      missing.map(async (destName) => {
        try {
          const title = encodeURIComponent(destName.split(",")[0].trim());
          const resp = await fetch(
            `https://en.wikipedia.org/w/api.php?action=query&titles=${title}&prop=pageimages&format=json&pithumbsize=520&origin=*`
          );
          if (!resp.ok) return null;
          const data = await resp.json();
          const pages = data?.query?.pages || {};
          const first = Object.values(pages)[0] as { thumbnail?: { source?: string } } | undefined;
          const src = first?.thumbnail?.source;
          return src ? ([destName, src] as const) : null;
        } catch {
          return null;
        }
      })
    ).then((results) => {
      if (cancelled) return;
      const next: Record<string, string> = {};
      for (const pair of results) {
        if (pair) next[pair[0]] = pair[1];
      }
      if (Object.keys(next).length > 0) {
        setRecPhotos((prev) => ({ ...prev, ...next }));
      }
    });
    return () => {
      cancelled = true;
    };
  }, [recommendations]);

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

  const stats = useMemo(() => computeDashboardTravelStats(trips), [trips]);
  const nextUpcomingTrip = stats.upcomingTrips[0] ?? null;
  const [nowMs, setNowMs] = useState<number>(() => Date.now());

  useEffect(() => {
    if (!nextUpcomingTrip) return;
    setNowMs(Date.now());
    const timer = window.setInterval(() => {
      setNowMs(Date.now());
    }, 1000);
    return () => window.clearInterval(timer);
  }, [nextUpcomingTrip?.request_id, nextUpcomingTrip?.departure_date]);

  const countdown = useMemo(() => {
    if (!nextUpcomingTrip) return null;
    const targetMs = new Date(`${nextUpcomingTrip.departure_date}T00:00:00`).getTime();
    if (!Number.isFinite(targetMs)) return null;
    const diff = targetMs - nowMs;
    if (diff <= 0) {
      return { days: 0, hours: 0, minutes: 0, seconds: 0, isDepartingToday: true };
    }
    const totalSeconds = Math.floor(diff / 1000);
    const days = Math.floor(totalSeconds / 86400);
    const hours = Math.floor((totalSeconds % 86400) / 3600);
    const minutes = Math.floor((totalSeconds % 3600) / 60);
    const seconds = totalSeconds % 60;
    return { days, hours, minutes, seconds, isDepartingToday: false };
  }, [nextUpcomingTrip, nowMs]);

  useEffect(() => {
    if (!activeProfile) return;
    if (sharedTrips !== undefined) {
      // Auto-load overview once for the next upcoming trip (or newest trip) when not yet cached
      const target = stats.upcomingTrips[0] ?? trips[0];
      if (
        target &&
        onLoadLineage &&
        sharedLineageCache &&
        !sharedLineageCache[target.original_request_id] &&
        isInspectingTripId === null
      ) {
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

      {/* Accessible heading preserved; visual heading lives in HeroLanding */}
      <h2 className="tm-sr-only">
        {activeProfile?.display_name
          ? `Welcome Back, ${activeProfile.display_name}`
          : "Your Interactive Travel Dashboard"}
      </h2>

      <div className="tm-results-shell" style={{ display: "flex", flexDirection: "column", gap: 18 }}>
        <Card className="tm-dashboard-profile-card">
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

          <div className="tm-dashboard-profile-top">
            <div className="tm-dashboard-profile-id">
              <div className="tm-dashboard-profile-avatar">
                <User size={24} color="#5B46F6" />
                <span className="tm-dashboard-profile-dot" aria-hidden="true" />
              </div>
              <div>
                <h3 className="tm-results-header__title" style={{ fontSize: "1.18rem", margin: 0 }}>
                  {activeProfile
                    ? activeProfile.display_name || "Saved Travel Profile"
                    : "No Travel Profile Selected"}
                </h3>
                <div style={{ marginTop: 4 }}>
                  {activeProfile ? (
                    <Badge variant="violet">ID: {activeProfile.profile_id}</Badge>
                  ) : (
                    <Badge variant="muted">Guest View</Badge>
                  )}
                </div>
                {activeProfile?.created_at && (
                  <div className="tm-profile-verified-row">
                    <ShieldCheck size={13} color="#475569" />
                    <span>
                      Verified Explorer • Member since{" "}
                      {new Date(activeProfile.created_at).getFullYear()}
                    </span>
                  </div>
                )}
              </div>
            </div>

            {activeProfile ? (
              <div className="tm-profile-right-stack">
                <div className="tm-profile-section-head">
                  <span>Traveler Profile</span>
                  <button
                    type="button"
                    className="tm-icon-refresh-btn"
                    onClick={loadDashboardData}
                    disabled={isLoading}
                    aria-label="Refresh Dashboard"
                    title="Refresh Dashboard"
                  >
                    <RefreshCw size={12} className={isLoading ? "tm-spin" : ""} />
                  </button>
                </div>
                <div className="tm-profile-stat-boxes">
                  {activeProfile.preferred_currency && (
                    <div className="tm-profile-stat-box">
                      <span>Currency</span>
                      <strong>{activeProfile.preferred_currency}</strong>
                    </div>
                  )}
                  {activeProfile.travel_style && (
                    <div className="tm-profile-stat-box">
                      <span>Travel Style</span>
                      <strong>
                        {activeProfile.travel_style
                          .replace(/_/g, " ")
                          .replace(/\b\w/g, (c) => c.toUpperCase())}
                      </strong>
                    </div>
                  )}
                  {activeProfile.preferred_trip_pace && (
                    <div className="tm-profile-stat-box">
                      <span>Pace</span>
                      <strong>
                        {activeProfile.preferred_trip_pace
                          .replace(/_/g, " ")
                          .replace(/\b\w/g, (c) => c.toUpperCase())}{" "}
                        Pace
                      </strong>
                    </div>
                  )}
                </div>

                {activeProfile.preferred_travel_types.length > 0 && (
                  <div style={{ marginTop: 8 }}>
                    <div className="tm-profile-section-head" style={{ marginBottom: 5 }}>
                      <span>Interests</span>
                    </div>
                    <div className="tm-interest-pills">
                      {activeProfile.preferred_travel_types.slice(0, 4).map((t, idx) => (
                        <span key={t} className={`tm-interest-pill tm-interest-pill--${idx % 4}`}>
                          {t}
                        </span>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                <p className="tm-note-text" style={{ margin: 0 }}>
                  Create a Travel Profile to persist your trip history, unlock travel statistics,
                  and enable personalized recommendations across sessions.
                </p>
                <div className="tm-nl-actions">
                  <Button type="button" variant="primary" size="sm" onClick={() => onStartNewTrip()}>
                    <Sparkles size={15} />
                    Start a New Trip
                  </Button>
                  <Button type="button" variant="outline" size="sm" onClick={onNavigateToProfile}>
                    <User size={15} />
                    Profile
                  </Button>
                </div>
              </div>
            )}
          </div>

          {isLoading && (
            <div className="tm-alert tm-alert--violet" role="status" style={{ marginTop: 14, marginBottom: 0 }}>
              <Loader2 size={18} className="tm-spin" />
              <span>Loading saved trips, recommendations, and travel statistics...</span>
            </div>
          )}
        </Card>
      </div>

      {/* 3. Saved Trips & Personalized Recommendations 2-Column Grid */}
      <div className="tm-results-shell" style={{ marginTop: 22 }}>
        <div className="tm-dashboard-two-col">
          {/* Left Column: Next Upcoming Trip Only with Live Countdown */}
          <Card className="tm-next-trip-outer">
            <div className="tm-section__header">
              <h3 className="tm-next-trip-eyebrow">
                <Clock size={16} color="#5B46F6" />
                <span>NEXT UPCOMING TRIP</span>
              </h3>
              <Button type="button" variant="outline" size="sm" onClick={onNavigateToSavedTrips}>
                View All Trips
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
            ) : !nextUpcomingTrip ? (
              <div className="tm-empty-trips-card" data-testid="dashboard-trips-empty">
                <div>
                  <strong style={{ display: "block", fontSize: "0.95rem", color: "#0f172a" }}>
                    {trips.length > 0 ? "No upcoming trips scheduled." : "No saved trips yet."}
                  </strong>
                  <p style={{ margin: "4px 0 12px", fontSize: "0.82rem", color: "#64748b" }}>
                    Ready to design your next journey? ({activeProfile.profile_id})
                  </p>
                  <Button type="button" variant="primary" size="sm" onClick={() => onStartNewTrip()}>
                    <Sparkles size={14} />
                    {trips.length > 0 ? "Plan Next Trip" : "Plan Your First Trip"}
                  </Button>
                </div>
                <div className="tm-empty-trips-card__art" aria-hidden="true">
                  <Compass size={32} color="#5B46F6" />
                </div>
              </div>
            ) : (
              (() => {
                const trip = nextUpcomingTrip;
                const meta = statusBadgeMeta(trip.status);
                const isActiveOverview = tripOverview?.originalRequestId === trip.original_request_id;
                const pad2 = (n: number) => String(n).padStart(2, "0");
                const formatPrettyRange = (dep: string, ret: string) => {
                  const d1 = new Date(`${dep}T00:00:00`);
                  const d2 = new Date(`${ret}T00:00:00`);
                  if (Number.isNaN(d1.getTime()) || Number.isNaN(d2.getTime())) {
                    return `${dep} – ${ret}`;
                  }
                  const left = d1.toLocaleDateString("en-US", { month: "short", day: "numeric" });
                  const right = d2.toLocaleDateString("en-US", {
                    month: "short",
                    day: "numeric",
                    year: "numeric",
                  });
                  return `${left} – ${right}`;
                };
                const openPlan = () => {
                  if (isActiveOverview && selectedLineage) {
                    onOpenTripLineage(selectedLineage);
                  } else {
                    handleInspectTrip(trip);
                  }
                };
                const staysCount = isActiveOverview ? tripOverview?.hotelsFound ?? null : null;
                const activeVer = isActiveOverview
                  ? selectedLineage?.versions.find((v) => v.request_id === tripOverview?.requestId) ??
                    selectedLineage?.versions[selectedLineage.versions.length - 1]
                  : null;
                const firstOutRoute = activeVer?.final_response?.transport?.options?.[0]?.route;
                const outEndpoints = parseRouteEndpoints(firstOutRoute, "", "");

                return (
                  <div
                    key={trip.request_id}
                    className="tm-next-trip-card"
                    data-testid={`dashboard-trip-${trip.request_id}`}
                  >
                    <div className="tm-next-trip-grid">
                      {/* Left Details */}
                      <div className="tm-next-trip-left">
                        <div className="tm-next-trip-route">
                          <span>{formatPlaceWithCode(trip.source, outEndpoints.originLabel)}</span>
                          <Plane size={20} color="#5B46F6" className="tm-next-trip-plane" />
                          <span>{formatPlaceWithCode(trip.destination, outEndpoints.destinationLabel)}</span>
                        </div>

                        <div className="tm-next-trip-pills">
                          <span className="tm-next-pill tm-next-pill--green">
                            <CheckCircle2 size={13} />
                            {meta.label}
                          </span>
                          <span className="tm-next-pill tm-next-pill--violet">Upcoming</span>
                          <span className="tm-next-pill tm-next-pill--muted">
                            {trip.versions_count > 1
                              ? `v${trip.version} (${trip.versions_count} versions)`
                              : `v${trip.version}`}
                          </span>
                          <span className="tm-next-pill tm-next-pill--dark tabular-nums">
                            {trip.total_budget != null
                              ? formatMoney(trip.total_budget, trip.currency)
                              : "No budget cap"}
                          </span>
                        </div>

                        <div className="tm-next-trip-meta tabular-nums">
                          <span>
                            <CalendarDays size={14} />
                            {formatPrettyRange(trip.departure_date, trip.return_date)}
                          </span>
                          <span>•</span>
                          <span>
                            <Clock size={14} />
                            {trip.trip_duration_days} Days
                          </span>
                          <span>•</span>
                          <span>
                            <Users size={14} />
                            {trip.travelers} Traveler{trip.travelers === 1 ? "" : "s"}
                          </span>
                        </div>

                        {trip.summary_text && (
                          <p className="tm-next-trip-summary">{trip.summary_text}</p>
                        )}

                        <div className="tm-next-trip-cta-row">
                          <Button
                            type="button"
                            variant="primary"
                            onClick={openPlan}
                            disabled={isInspectingTripId !== null}
                          >
                            {isInspectingTripId === trip.request_id ? (
                              <Loader2 size={15} className="tm-spin" />
                            ) : (
                              <Rocket size={15} />
                            )}
                            Open Full Plan
                            <ArrowRight size={14} />
                          </Button>
                        </div>
                      </div>

                      {/* Right Countdown + Quick Section Pills */}
                      <div className="tm-next-trip-right">
                        {countdown && (
                          <div className="tm-next-countdown-box" data-testid="next-trip-countdown">
                            <div className="tm-next-countdown-heading">
                              {countdown.isDepartingToday ? "DEPARTING TODAY" : "DEPARTS IN"}
                            </div>
                            {!countdown.isDepartingToday && (
                              <div className="tm-next-countdown-tiles tabular-nums">
                                <div className="tm-next-countdown-tile">
                                  <strong>{pad2(countdown.days)}</strong>
                                  <span>Days</span>
                                </div>
                                <div className="tm-next-countdown-tile">
                                  <strong>{pad2(countdown.hours)}</strong>
                                  <span>Hours</span>
                                </div>
                                <div className="tm-next-countdown-tile">
                                  <strong>{pad2(countdown.minutes)}</strong>
                                  <span>Min</span>
                                </div>
                                <div className="tm-next-countdown-tile">
                                  <strong>{pad2(countdown.seconds)}</strong>
                                  <span>Sec</span>
                                </div>
                              </div>
                            )}
                          </div>
                        )}

                        <div className="tm-next-quick-pills">
                          <button type="button" className="tm-next-quick-btn" onClick={openPlan}>
                            <MapIcon size={14} />
                            Itinerary
                          </button>
                          <button type="button" className="tm-next-quick-btn" onClick={openPlan}>
                            <Building2 size={14} />
                            {staysCount !== null ? `${staysCount} Stays` : "Stays"}
                          </button>
                          <button type="button" className="tm-next-quick-btn" onClick={openPlan}>
                            <CreditCard size={14} />
                            Budget
                          </button>
                        </div>
                      </div>
                    </div>
                  </div>
                );
              })()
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
              <div className="tm-rec-cards-grid">
                {recommendations.destinations.slice(0, 4).map((dest) => {
                  const photoUrl = recPhotos[dest.destination];
                  return (
                  <div
                    key={dest.destination}
                    className="tm-visual-card tm-rec-card"
                    data-testid={`dashboard-rec-${dest.destination}`}
                  >
                    <div className="tm-rec-card__media">
                      {photoUrl ? (
                        <img src={photoUrl} alt={dest.destination} loading="lazy" />
                      ) : (
                        <div className="tm-rec-card__media-fallback">
                          <MapPin size={24} />
                        </div>
                      )}
                      <div className="tm-rec-card__overlay">
                        <strong>{dest.destination}</strong>
                        {dest.country_or_region && <span>{dest.country_or_region}</span>}
                      </div>
                      <span className="tm-rec-card__match">
                        <Badge variant={dest.match_score >= 70 ? "success" : "violet"}>
                          {dest.match_score}% Match
                        </Badge>
                      </span>
                    </div>
                    <div className="tm-visual-card__body">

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
                          variant="primary"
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
                  );
                })}
              </div>
            )}
          </Card>
        </div>

        {/* 4. Interactive Selected Trip Overview */}
        {tripOverview && (
          <Card>
            <div className="tm-profile-header" data-testid="dashboard-trip-overview">
              <div>
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <Badge variant={statusBadgeMeta(tripOverview.status).variant}>
                    {statusBadgeMeta(tripOverview.status).label}
                  </Badge>
                  <Badge variant="violet">
                    v{tripOverview.activeVersionNumber} of {tripOverview.totalVersions}
                  </Badge>
                </div>
                <h3 className="tm-route-headline" style={{ fontSize: "1.3rem" }}>
                  {(() => {
                    const activeVer =
                      selectedLineage?.versions.find((v) => v.request_id === tripOverview.requestId) ??
                      selectedLineage?.versions[selectedLineage.versions.length - 1];
                    const endpoints = parseRouteEndpoints(
                      activeVer?.final_response?.transport?.options?.[0]?.route,
                      "",
                      ""
                    );
                    return (
                      <>
                        <span className="tm-route-headline__origin">
                          {formatPlaceWithCode(tripOverview.source, endpoints.originLabel)}
                        </span>
                        <span className="tm-route-headline__arrow" aria-hidden="true">
                          <ArrowRight size={14} />
                        </span>
                        <span className="tm-route-headline__dest">
                          {formatPlaceWithCode(tripOverview.destination, endpoints.destinationLabel)}
                        </span>
                      </>
                    );
                  })()}
                </h3>
                <p className="tm-route-meta-row" style={{ marginTop: 4 }}>
                  <span className="tm-route-meta-item tabular-nums">
                    <CalendarDays size={14} color="#5B46F6" />
                    {tripOverview.departureDate} to {tripOverview.returnDate}
                  </span>
                  <span>•</span>
                  <span>
                    {tripOverview.tripDurationDays} day(s) · {tripOverview.travelers} traveler(s) ·{" "}
                    {tripOverview.summaryText}
                  </span>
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

            {/* Interactive Summaries Grid: Stays, Itinerary, Budget */}
            <div className="tm-dashboard-two-col" style={{ marginTop: 18 }}>
              {/* Hotels */}
              <div className="tm-dashboard-subcard">
                <h4 className="tm-section__title" style={{ fontSize: "0.95rem", marginBottom: 10 }}>
                  <Building2 size={15} color="#5B46F6" />
                  Accommodation Summary
                </h4>
                <div className="tm-itinerary-list">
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

        {/* 5. Powered by TripMate AI Feature Strip */}
        <Card className="tm-powered-card">
          <div className="tm-powered-card__head">
            <Zap size={16} color="#f59e0b" fill="#f59e0b" />
            <span>Powered by TripMate AI</span>
          </div>
          <div className="tm-powered-card__grid">
            <div className="tm-powered-item">
              <span className="tm-powered-item__icon">
                <Plane size={18} color="#5B46F6" />
              </span>
              <div>
                <strong>AI Itinerary Generator</strong>
                <p>Day-wise schedules grounded in verified attractions, local timing, and travel pace.</p>
              </div>
            </div>
            <div className="tm-powered-item">
              <span className="tm-powered-item__icon">
                <Wallet size={18} color="#5B46F6" />
              </span>
              <div>
                <strong>Smart Budget Tracker</strong>
                <p>Live outbound and return fares combined with stay estimates and category breakdowns.</p>
              </div>
            </div>
            <div className="tm-powered-item">
              <span className="tm-powered-item__icon">
                <TrainFront size={18} color="#5B46F6" />
              </span>
              <div>
                <strong>Multi-Transport Router</strong>
                <p>Compare flights, trains, and stays side by side with instant budget recalculation.</p>
              </div>
            </div>
          </div>
        </Card>

        <footer className="tm-home-footer">
          <div className="tm-home-footer__links">
            <button type="button" onClick={() => window.scrollTo({ top: 0, behavior: "smooth" })}>
              Home
            </button>
            <button type="button" onClick={() => onStartNewTrip()}>
              Plan Trip
            </button>
            <button type="button" onClick={onNavigateToExplore}>
              Explore
            </button>
            <button type="button" onClick={onNavigateToSavedTrips}>
              Saved Trips
            </button>
            <button type="button" onClick={onNavigateToProfile}>
              Travel Profile
            </button>
          </div>
          <p className="tm-home-footer__copy">
            © 2026 TripMate AI. All rights reserved. · Discovery &amp; trip planning assistant
          </p>
        </footer>
      </div>
    </section>
  );
};

