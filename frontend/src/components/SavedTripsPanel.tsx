import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertCircle,
  AlertTriangle,
  ArrowRight,
  CalendarDays,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  Filter,
  FolderOpen,
  GitBranch,
  History,
  Loader2,
  MapPin,
  MessageSquare,
  RefreshCw,
  Search,
  Trash2,
  User,
} from "lucide-react";
import {
  deleteProfileTrip,
  fetchClarificationSession,
  fetchProfileClarifications,
  fetchProfileTripLineage,
  fetchProfileTrips,
  TripApiError,
} from "../services/api";
import type {
  ClarificationSessionResponse,
  ClarificationSessionSummary,
  SavedTripSummary,
  TripLineageResponse,
  UserTravelProfile,
  WorkflowStatus,
} from "../types/trip";
import {
  classifyTripLabels,
  DEFAULT_TRIP_FILTER_CRITERIA,
  extractUniqueTripDestinations,
  filterAndSortTrips,
  type TripCategoryFilter,
  type TripFilterCriteria,
  type TripSortBy,
} from "../utils/tripManagement";
import { Badge, type BadgeVariant } from "./ui/Badge";
import { Button } from "./ui/Button";
import { Card } from "./ui/Card";
import { formatPlaceWithCode } from "../utils/journeyOverview";

interface DeleteConfirmationTarget {
  trip: SavedTripSummary;
  targetRequestId: string;
  versionLabel: string;
  deleteLineage: boolean;
}

interface SavedTripsPanelProps {
  activeProfile: UserTravelProfile | null;
  sharedTrips?: SavedTripSummary[];
  sharedSessions?: ClarificationSessionSummary[];
  sharedLineageCache?: Record<string, TripLineageResponse>;
  sharedLoading?: boolean;
  sharedError?: string | null;
  initialTrips?: SavedTripSummary[];
  initialSessions?: ClarificationSessionSummary[];
  initialLineageCache?: Record<string, TripLineageResponse>;
  initialExpandedTripId?: string | null;
  initialConfirmDelete?: DeleteConfirmationTarget | null;
  initialError?: string | null;
  initialNotice?: string | null;
  onRefreshRequested?: () => Promise<void>;
  onLoadLineage?: (requestId: string) => Promise<TripLineageResponse>;
  onDeleteTripSuccess?: (
    trip: SavedTripSummary,
    deletedIds: string[],
    deleteLineage: boolean
  ) => Promise<void> | void;
  onOpenTripLineage: (lineage: TripLineageResponse) => void;
  onResumeClarificationSession: (session: ClarificationSessionResponse) => void;
  onNavigateToProfile: () => void;
  onNavigateToPlanner: () => void;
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

function clarificationBadgeMeta(status: string): { label: string; variant: BadgeVariant } {
  if (status === "ready") return { label: "Ready", variant: "success" };
  if (status === "expired") return { label: "Expired", variant: "error" };
  return { label: "Active", variant: "violet" };
}

function formatDateTime(raw: string): string {
  const parsed = new Date(raw);
  if (Number.isNaN(parsed.getTime())) return raw;
  return parsed.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export const SavedTripsPanel: React.FC<SavedTripsPanelProps> = ({
  activeProfile,
  sharedTrips,
  sharedSessions,
  sharedLineageCache,
  sharedLoading,
  sharedError,
  initialTrips,
  initialSessions,
  initialLineageCache,
  initialExpandedTripId = null,
  initialConfirmDelete = null,
  initialError = null,
  initialNotice = null,
  onRefreshRequested,
  onLoadLineage,
  onDeleteTripSuccess,
  onOpenTripLineage,
  onResumeClarificationSession,
  onNavigateToProfile,
  onNavigateToPlanner,
}) => {
  const [localTrips, setLocalTrips] = useState<SavedTripSummary[]>(initialTrips ?? []);
  const [localSessions, setLocalSessions] = useState<ClarificationSessionSummary[]>(
    initialSessions ?? []
  );
  const [localLineageCache, setLocalLineageCache] = useState<Record<string, TripLineageResponse>>(
    initialLineageCache ?? {}
  );
  const [localLoading, setLocalLoading] = useState(false);
  const [localError, setLocalError] = useState<string | null>(initialError);

  const trips = sharedTrips ?? localTrips;
  const sessions = sharedSessions ?? localSessions;
  const lineageCache = sharedLineageCache ?? localLineageCache;
  const isLoading = sharedLoading ?? localLoading;
  const errorMessage = localError ?? sharedError ?? null;

  const [criteria, setCriteria] = useState<TripFilterCriteria>(DEFAULT_TRIP_FILTER_CRITERIA);
  const [expandedRootId, setExpandedRootId] = useState<string | null>(initialExpandedTripId);
  const [confirmDeleteTarget, setConfirmDeleteTarget] =
    useState<DeleteConfirmationTarget | null>(initialConfirmDelete);
  const [busyItemId, setBusyItemId] = useState<string | null>(null);
  const [noticeMessage, setNoticeMessage] = useState<string | null>(initialNotice);

  const loadHistoryStandalone = useCallback(async () => {
    if (!activeProfile) return;
    if (onRefreshRequested) {
      setLocalError(null);
      await onRefreshRequested();
      return;
    }
    setLocalLoading(true);
    setLocalError(null);
    try {
      const [tripsRes, sessionsRes] = await Promise.all([
        fetchProfileTrips(activeProfile.profile_id),
        fetchProfileClarifications(activeProfile.profile_id),
      ]);
      setLocalTrips(tripsRes.trips);
      setLocalSessions(sessionsRes.sessions);
    } catch (err) {
      setLocalError(
        err instanceof TripApiError
          ? err.message
          : "Unable to load saved trips from persistent storage."
      );
    } finally {
      setLocalLoading(false);
    }
  }, [activeProfile, onRefreshRequested]);

  useEffect(() => {
    if (!activeProfile) return;
    if (sharedTrips !== undefined || initialTrips !== undefined || initialSessions !== undefined) {
      return;
    }
    loadHistoryStandalone();
  }, [activeProfile, sharedTrips, initialTrips, initialSessions, loadHistoryStandalone]);

  const destinationOptions = useMemo(() => extractUniqueTripDestinations(trips), [trips]);
  const filteredTrips = useMemo(
    () => filterAndSortTrips(trips, criteria),
    [trips, criteria]
  );

  const hasActiveFilters = useMemo(
    () =>
      criteria.searchQuery.trim() !== "" ||
      criteria.statusFilter !== "all" ||
      criteria.destinationFilter !== "all" ||
      criteria.categoryFilter !== "all" ||
      criteria.dateFrom !== "" ||
      criteria.dateTo !== "" ||
      criteria.sortBy !== "updated_desc",
    [criteria]
  );

  const resolveLineage = async (requestId: string, rootId: string): Promise<TripLineageResponse> => {
    const cached = lineageCache[rootId];
    if (cached && cached.versions.some((v) => v.request_id === requestId)) {
      return cached;
    }
    if (onLoadLineage) {
      return onLoadLineage(requestId);
    }
    if (!activeProfile) {
      throw new TripApiError("Active travel profile is required.", 400);
    }
    const fetched = await fetchProfileTripLineage(activeProfile.profile_id, requestId);
    setLocalLineageCache((prev) => ({ ...prev, [fetched.original_request_id]: fetched }));
    return fetched;
  };

  const handleToggleDetails = async (trip: SavedTripSummary) => {
    const rootId = trip.original_request_id;
    if (expandedRootId === rootId) {
      setExpandedRootId(null);
      return;
    }
    setLocalError(null);
    if (!lineageCache[rootId]) {
      setBusyItemId(trip.request_id);
      try {
        await resolveLineage(trip.request_id, rootId);
      } catch (err) {
        setLocalError(
          err instanceof TripApiError ? err.message : "Unable to load version lineage details."
        );
        return;
      } finally {
        setBusyItemId(null);
      }
    }
    setExpandedRootId(rootId);
  };

  const handleOpenTripVersion = async (
    trip: SavedTripSummary,
    targetRequestId?: string
  ) => {
    if (!activeProfile) return;
    const reqId = targetRequestId ?? trip.request_id;
    setLocalError(null);
    setBusyItemId(reqId);
    try {
      const lineage = await resolveLineage(reqId, trip.original_request_id);
      onOpenTripLineage({
        ...lineage,
        active_request_id: reqId,
      });
    } catch (err) {
      setLocalError(
        err instanceof TripApiError ? err.message : "Unable to reopen saved trip version."
      );
    } finally {
      setBusyItemId(null);
    }
  };

  const handleConfirmDelete = async () => {
    if (!activeProfile || !confirmDeleteTarget) return;
    const { trip, targetRequestId, deleteLineage, versionLabel } = confirmDeleteTarget;

    setLocalError(null);
    setNoticeMessage(null);
    setBusyItemId(targetRequestId);
    try {
      const res = await deleteProfileTrip(
        activeProfile.profile_id,
        targetRequestId,
        deleteLineage
      );
      if (onDeleteTripSuccess) {
        await onDeleteTripSuccess(trip, res.deleted_request_ids, deleteLineage);
      } else {
        setLocalTrips((prev) =>
          deleteLineage || trip.versions_count <= 1
            ? prev.filter((item) => item.original_request_id !== trip.original_request_id)
            : prev.filter((item) => !res.deleted_request_ids.includes(item.request_id))
        );
      }
      if (deleteLineage) {
        setExpandedRootId((prev) => (prev === trip.original_request_id ? null : prev));
      }
      setConfirmDeleteTarget(null);
      setNoticeMessage(
        deleteLineage
          ? `Deleted saved trip (${trip.source} → ${trip.destination}) and its history.`
          : `Deleted version ${versionLabel} (${targetRequestId}). Remaining versions preserved.`
      );
    } catch (err) {
      setLocalError(
        err instanceof TripApiError ? err.message : "Unable to delete saved trip record."
      );
    } finally {
      setBusyItemId(null);
    }
  };

  const handleResumeSession = async (session: ClarificationSessionSummary) => {
    if (!activeProfile || session.status === "expired") return;
    setLocalError(null);
    setBusyItemId(session.session_id);
    try {
      const fullSession = await fetchClarificationSession(
        session.session_id,
        activeProfile.profile_id
      );
      if (fullSession.status === "expired") {
        setLocalSessions((prev) =>
          prev.map((s) =>
            s.session_id === session.session_id ? { ...s, status: "expired", ready: false } : s
          )
        );
        setLocalError("This clarification session has expired and can no longer be resumed.");
        return;
      }
      onResumeClarificationSession(fullSession);
    } catch (err) {
      setLocalError(
        err instanceof TripApiError ? err.message : "Unable to resume clarification session."
      );
    } finally {
      setBusyItemId(null);
    }
  };

  return (
    <main className="tm-planner-stage" data-testid="saved-trips-panel">
      <div className="tm-saved-layout">
        <div className="tm-saved-hero">
          <div className="tm-saved-hero__copy">
            <div className="tm-planner-hero__eyebrow">
              <History size={14} />
              <span>Trip History &amp; Version Control</span>
            </div>
            <h2>Saved Trips &amp; Version Management</h2>
            <p>
              Search, filter, organize, inspect version history, reopen any saved version, or safely
              delete individual versions and trip lineages.
            </p>
          </div>
          {activeProfile && (
            <div className="tm-saved-hero__actions">
              <Button
                type="button"
                variant="secondary"
                size="sm"
                onClick={loadHistoryStandalone}
                disabled={isLoading || busyItemId !== null}
              >
                <RefreshCw size={14} className={isLoading ? "tm-spin" : ""} />
                Refresh
              </Button>
              <Button type="button" variant="primary" size="sm" onClick={onNavigateToPlanner}>
                Plan New Trip
                <ArrowRight size={14} />
              </Button>
            </div>
          )}
        </div>

        <Card className="tm-saved-shell-card">
        {errorMessage && (
          <div className="tm-alert tm-alert--error" role="alert">
            <AlertCircle size={18} style={{ flexShrink: 0, marginTop: 1 }} />
            <span>{errorMessage}</span>
          </div>
        )}

        {noticeMessage && (
          <div className="tm-alert tm-alert--success" role="status">
            <CheckCircle2 size={18} style={{ flexShrink: 0, marginTop: 1 }} />
            <span>{noticeMessage}</span>
          </div>
        )}

        {!activeProfile ? (
          <div className="tm-profile-empty" data-testid="saved-trips-no-profile">
            <div className="tm-profile-empty__header">
              <div className="tm-profile-empty__icon">
                <User size={24} color="#5B46F6" />
              </div>
              <div>
                <h3 className="tm-results-header__title" style={{ fontSize: "1.2rem" }}>
                  Select or Create a Travel Profile First
                </h3>
                <p className="tm-results-header__sub">
                  Trip history and clarification sessions are isolated per Travel Profile ID so your
                  saved trips persist across restarts without exposing other users&apos; plans.
                </p>
              </div>
            </div>
            <div className="tm-confirm-actions">
              <Button type="button" variant="primary" onClick={onNavigateToProfile}>
                <User size={16} />
                Open Travel Profile
              </Button>
              <Button type="button" variant="secondary" onClick={onNavigateToPlanner}>
                Plan a Trip
              </Button>
            </div>
          </div>
        ) : (
          <div>
              <div className="tm-saved-library-bar">
                <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                  <h3 className="tm-results-header__title" style={{ fontSize: "1.15rem", margin: 0 }}>
                    <History size={18} color="#5B46F6" style={{ verticalAlign: "middle", marginRight: 6 }} />
                    Saved Trip Library
                  </h3>
                  <Badge variant="violet">Profile: {activeProfile.profile_id}</Badge>
                  <Badge variant="muted">
                    {filteredTrips.length} of {trips.length} trip(s)
                  </Badge>
                </div>
              </div>

            {/* Search, Filter & Sort Toolbar */}
            <div className="tm-trip-toolbar" data-testid="saved-trips-toolbar">
              <div className="tm-trip-toolbar__row">
                <div className="tm-field" style={{ flex: 2, minWidth: 220 }}>
                  <label className="tm-label" htmlFor="tm-trips-search">
                    Search Destination or Source
                  </label>
                  <div className="tm-input-wrap">
                    <span className="tm-input-icon">
                      <Search size={15} />
                    </span>
                    <input
                      id="tm-trips-search"
                      type="text"
                      className="tm-input tm-input--with-icon"
                      placeholder="Filter by city, airport, or summary..."
                      value={criteria.searchQuery}
                      onChange={(e) =>
                        setCriteria((prev) => ({ ...prev, searchQuery: e.target.value }))
                      }
                    />
                  </div>
                </div>

                <div className="tm-field" style={{ flex: 1, minWidth: 150 }}>
                  <label className="tm-label" htmlFor="tm-trips-status">
                    Status
                  </label>
                  <select
                    id="tm-trips-status"
                    className="tm-select"
                    value={criteria.statusFilter}
                    onChange={(e) =>
                      setCriteria((prev) => ({
                        ...prev,
                        statusFilter: e.target.value as TripFilterCriteria["statusFilter"],
                      }))
                    }
                  >
                    <option value="all">All Statuses</option>
                    <option value="completed">Completed</option>
                    <option value="completed_with_warnings">Plan Ready (Partial)</option>
                    <option value="initialized">Initialized</option>
                    <option value="failed">Failed</option>
                  </select>
                </div>

                <div className="tm-field" style={{ flex: 1, minWidth: 160 }}>
                  <label className="tm-label" htmlFor="tm-trips-category">
                    Trip Organization
                  </label>
                  <select
                    id="tm-trips-category"
                    className="tm-select"
                    value={criteria.categoryFilter}
                    onChange={(e) =>
                      setCriteria((prev) => ({
                        ...prev,
                        categoryFilter: e.target.value as TripCategoryFilter,
                      }))
                    }
                  >
                    <option value="all">All Categories</option>
                    <option value="upcoming">Upcoming Trips</option>
                    <option value="past">Past Trips</option>
                    <option value="original">Original Trips</option>
                    <option value="modified">Modified Versions</option>
                    <option value="incomplete_or_failed">Incomplete / Failed</option>
                  </select>
                </div>
              </div>

              <div className="tm-trip-toolbar__row">
                <div className="tm-field" style={{ flex: 1, minWidth: 160 }}>
                  <label className="tm-label" htmlFor="tm-trips-dest-filter">
                    Destination
                  </label>
                  <select
                    id="tm-trips-dest-filter"
                    className="tm-select"
                    value={criteria.destinationFilter}
                    onChange={(e) =>
                      setCriteria((prev) => ({ ...prev, destinationFilter: e.target.value }))
                    }
                  >
                    <option value="all">All Destinations</option>
                    {destinationOptions.map((dest) => (
                      <option key={dest} value={dest}>
                        {dest}
                      </option>
                    ))}
                  </select>
                </div>

                <div className="tm-field" style={{ flex: 1, minWidth: 140 }}>
                  <label className="tm-label" htmlFor="tm-trips-date-from">
                    Departure From
                  </label>
                  <input
                    id="tm-trips-date-from"
                    type="date"
                    className="tm-input"
                    value={criteria.dateFrom}
                    onChange={(e) =>
                      setCriteria((prev) => ({ ...prev, dateFrom: e.target.value }))
                    }
                  />
                </div>

                <div className="tm-field" style={{ flex: 1, minWidth: 140 }}>
                  <label className="tm-label" htmlFor="tm-trips-date-to">
                    Departure To
                  </label>
                  <input
                    id="tm-trips-date-to"
                    type="date"
                    className="tm-input"
                    value={criteria.dateTo}
                    onChange={(e) =>
                      setCriteria((prev) => ({ ...prev, dateTo: e.target.value }))
                    }
                  />
                </div>

                <div className="tm-field" style={{ flex: 1, minWidth: 170 }}>
                  <label className="tm-label" htmlFor="tm-trips-sort">
                    Sort By
                  </label>
                  <select
                    id="tm-trips-sort"
                    className="tm-select"
                    value={criteria.sortBy}
                    onChange={(e) =>
                      setCriteria((prev) => ({ ...prev, sortBy: e.target.value as TripSortBy }))
                    }
                  >
                    <option value="updated_desc">Latest Modification</option>
                    <option value="created_desc">Creation Date (Newest)</option>
                    <option value="created_asc">Creation Date (Oldest)</option>
                    <option value="departure_asc">Departure Date (Soonest)</option>
                    <option value="departure_desc">Departure Date (Latest)</option>
                  </select>
                </div>
              </div>

              {hasActiveFilters && (
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
                  <span className="tm-note-text" style={{ margin: 0 }}>
                    <Filter size={13} style={{ verticalAlign: "text-bottom", marginRight: 4 }} />
                    Showing {filteredTrips.length} matching trip(s).
                  </span>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={() => setCriteria(DEFAULT_TRIP_FILTER_CRITERIA)}
                  >
                    Clear Filters
                  </Button>
                </div>
              )}
            </div>

            {/* Destructive Delete Confirmation Modal */}
            {confirmDeleteTarget && (
              <div className="tm-confirm-modal-backdrop" role="presentation">
                <div
                  className="tm-confirm-modal tm-alert tm-alert--error"
                  role="alertdialog"
                  aria-modal="true"
                  aria-label="Confirm trip deletion"
                  data-testid="confirm-delete-dialog"
                >
                  <div style={{ display: "flex", alignItems: "flex-start", gap: 10 }}>
                    <AlertTriangle size={20} style={{ flexShrink: 0, marginTop: 2 }} />
                    <div>
                      <strong style={{ fontSize: "1rem" }}>Confirm Permanent Deletion</strong>
                      <div style={{ marginTop: 4, lineHeight: 1.5 }}>
                        {confirmDeleteTarget.deleteLineage
                          ? `Delete the entire trip lineage "${confirmDeleteTarget.trip.source} → ${confirmDeleteTarget.trip.destination}" including all ${confirmDeleteTarget.trip.versions_count} version(s) and modification history?`
                          : `Delete only version ${confirmDeleteTarget.versionLabel} (${confirmDeleteTarget.targetRequestId}) of "${confirmDeleteTarget.trip.source} → ${confirmDeleteTarget.trip.destination}"? Other versions will remain intact.`}
                      </div>
                    </div>
                  </div>
                  <div className="tm-nl-actions" style={{ justifyContent: "flex-end", marginTop: 4 }}>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() => setConfirmDeleteTarget(null)}
                      disabled={busyItemId !== null}
                    >
                      Cancel
                    </Button>
                    <Button
                      type="button"
                      variant="primary"
                      size="sm"
                      onClick={handleConfirmDelete}
                      disabled={busyItemId !== null}
                    >
                      {busyItemId ? (
                        <Loader2 size={14} className="tm-spin" />
                      ) : (
                        <Trash2 size={14} />
                      )}
                      {confirmDeleteTarget.deleteLineage
                        ? `Confirm Delete Trip (${confirmDeleteTarget.trip.versions_count}v)`
                        : `Confirm Delete ${confirmDeleteTarget.versionLabel}`}
                    </Button>
                  </div>
                </div>
              </div>
            )}

            {isLoading && trips.length === 0 ? (
              <div className="tm-alert tm-alert--violet" role="status" style={{ marginTop: 16 }}>
                <Loader2 size={18} className="tm-spin" />
                <span>Loading saved trips...</span>
              </div>
            ) : trips.length === 0 ? (
              <div
                className="tm-empty-state"
                style={{ marginTop: 16 }}
                data-testid="saved-trips-empty"
              >
                <p style={{ margin: "0 0 12px" }}>
                  No saved trips found for profile <strong>{activeProfile.profile_id}</strong> yet.
                </p>
                <Button type="button" variant="secondary" size="sm" onClick={onNavigateToPlanner}>
                  Plan Your First Trip
                </Button>
              </div>
            ) : filteredTrips.length === 0 ? (
              <div
                className="tm-empty-state"
                style={{ marginTop: 16 }}
                data-testid="saved-trips-filter-empty"
              >
                <p style={{ margin: "0 0 12px" }}>
                  No trips matched your current search or filter criteria.
                </p>
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  onClick={() => setCriteria(DEFAULT_TRIP_FILTER_CRITERIA)}
                >
                  Reset Search &amp; Filters
                </Button>
              </div>
            ) : (
              <div className="tm-saved-list" style={{ marginTop: 18 }}>
                {filteredTrips.map((trip) => {
                  const statusMeta = statusBadgeMeta(trip.status);
                  const labels = classifyTripLabels(trip);
                  const isItemBusy = busyItemId === trip.request_id;
                  const rootId = trip.original_request_id;
                  const isExpanded = expandedRootId === rootId;
                  const lineage = lineageCache[rootId];

                  return (
                    <article
                      key={trip.request_id}
                      className="tm-saved-row-card"
                      data-testid={`saved-trip-card-${trip.request_id}`}
                    >
                      <div className="tm-saved-row-card__top">
                        <div className="tm-saved-row-card__route-wrap">
                          <strong className="tm-place-title-rich tm-saved-row-card__route">
                            <span className="tm-place-pin" aria-hidden="true">
                              <MapPin size={15} />
                            </span>
                            <span>{formatPlaceWithCode(trip.source)}</span>
                            <ArrowRight size={15} color="#5B46F6" />
                            <span className="tm-route-headline__dest">
                              {formatPlaceWithCode(trip.destination)}
                            </span>
                          </strong>
                          <div className="tm-item-card__badges">
                            <Badge variant={statusMeta.variant}>{statusMeta.label}</Badge>
                            <Badge variant={labels.lineageLabel === "Original" ? "muted" : "violet"}>
                              {labels.lineageLabel}
                            </Badge>
                            <Badge
                              variant={
                                labels.timeLabel === "Past"
                                  ? "muted"
                                  : labels.timeLabel === "In Progress"
                                  ? "success"
                                  : "violet"
                              }
                            >
                              {labels.timeLabel}
                            </Badge>
                            <Badge variant="muted">
                              {trip.versions_count > 1
                                ? `v${trip.version} (${trip.versions_count} versions)`
                                : `v${trip.version}`}
                            </Badge>
                          </div>
                        </div>

                        <div className="tm-saved-row-card__actions">
                          <Button
                            type="button"
                            variant="primary"
                            size="sm"
                            onClick={() => handleOpenTripVersion(trip)}
                            disabled={busyItemId !== null}
                          >
                            {isItemBusy ? (
                              <Loader2 size={14} className="tm-spin" />
                            ) : (
                              <FolderOpen size={14} />
                            )}
                            Reopen Trip
                          </Button>
                          <Button
                            type="button"
                            variant="secondary"
                            size="sm"
                            onClick={() => handleToggleDetails(trip)}
                            disabled={busyItemId !== null}
                          >
                            <GitBranch size={14} />
                            {isExpanded ? (
                              <>
                                Hide Versions <ChevronUp size={13} />
                              </>
                            ) : (
                              <>
                                Versions ({trip.versions_count}) <ChevronDown size={13} />
                              </>
                            )}
                          </Button>
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            onClick={() =>
                              setConfirmDeleteTarget({
                                trip,
                                targetRequestId: trip.request_id,
                                versionLabel: `v${trip.version}`,
                                deleteLineage: true,
                              })
                            }
                            disabled={busyItemId !== null}
                          >
                            <Trash2 size={14} />
                            Delete Trip
                          </Button>
                        </div>
                      </div>

                      <div className="tm-saved-row-card__metrics">
                        <div className="tm-saved-metric">
                          <small>Travel Dates</small>
                          <strong className="tabular-nums">
                            <CalendarDays
                              size={13}
                              style={{ verticalAlign: "text-bottom", marginRight: 5, color: "#5B46F6" }}
                            />
                            {trip.departure_date} to {trip.return_date}
                          </strong>
                        </div>
                        <div className="tm-saved-metric">
                          <small>Duration &amp; Group</small>
                          <strong className="tabular-nums">
                            {trip.trip_duration_days}d · {trip.travelers} traveler(s)
                          </strong>
                        </div>
                        <div className="tm-saved-metric">
                          <small>Budget</small>
                          <strong className="tabular-nums">
                            {trip.total_budget != null
                              ? `${trip.total_budget.toLocaleString()} ${trip.currency}`
                              : `No cap (${trip.currency})`}
                          </strong>
                        </div>
                        <div className="tm-saved-metric">
                          <small>Last Updated</small>
                          <strong>{formatDateTime(trip.updated_at)}</strong>
                        </div>
                      </div>

                      {trip.summary_text && (
                        <p className="tm-saved-row-card__summary">{trip.summary_text}</p>
                      )}

                      <div className="tm-saved-row-card__timestamps">
                        Created: {formatDateTime(trip.created_at)} · Updated: {formatDateTime(trip.updated_at)}
                      </div>

                      {/* Expanded Version Lineage & Modification History Drawer */}
                      {isExpanded && lineage && (
                        <div
                          className="tm-mod-preview-card"
                          data-testid={`trip-lineage-drawer-${rootId}`}
                          style={{ marginTop: 14 }}
                        >
                          <div className="tm-item-card__top" style={{ marginBottom: 8 }}>
                            <strong style={{ fontSize: "0.85rem" }}>
                              Version History ({lineage.total_versions} version(s))
                            </strong>
                            <Badge variant="muted">Root: {lineage.original_request_id}</Badge>
                          </div>

                          <div className="tm-mod-diff-list">
                            {lineage.versions.map((ver, idx) => {
                              const vNum = idx + 1;
                              const isOriginal = idx === 0;
                              const req = ver.normalized_request;
                              return (
                                <div key={ver.request_id} className="tm-mod-diff-row">
                                  <div>
                                    <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                                      <strong>{isOriginal ? "v1 (Original)" : `v${vNum} (Modified)`}</strong>
                                      <Badge variant={statusBadgeMeta(ver.status).variant}>
                                        {statusBadgeMeta(ver.status).label}
                                      </Badge>
                                    </div>
                                    <div className="tm-item-card__meta">
                                      {formatPlaceWithCode(req.source)} →{" "}
                                      {formatPlaceWithCode(req.destination)} · {req.departure_date} to{" "}
                                      {req.return_date} ·{" "}
                                      {req.total_budget != null
                                        ? `${req.total_budget} ${req.currency}`
                                        : "No budget cap"}
                                    </div>
                                    <div className="tm-item-card__meta">
                                      ID: {ver.request_id} · {formatDateTime(ver.created_at)}
                                    </div>
                                  </div>
                                  <div className="tm-nl-actions">
                                    <Button
                                      type="button"
                                      variant="secondary"
                                      size="sm"
                                      onClick={() => handleOpenTripVersion(trip, ver.request_id)}
                                      disabled={busyItemId !== null}
                                    >
                                      Reopen v{vNum}
                                    </Button>
                                    <Button
                                      type="button"
                                      variant="outline"
                                      size="sm"
                                      onClick={() =>
                                        setConfirmDeleteTarget({
                                          trip,
                                          targetRequestId: ver.request_id,
                                          versionLabel: `v${vNum}`,
                                          deleteLineage: lineage.versions.length <= 1,
                                        })
                                      }
                                      disabled={busyItemId !== null}
                                    >
                                      <Trash2 size={13} />
                                      Delete v{vNum}
                                    </Button>
                                  </div>
                                </div>
                              );
                            })}
                          </div>

                          {lineage.modification_history.length > 0 && (
                            <div style={{ marginTop: 10 }}>
                              <strong style={{ fontSize: "0.8rem", color: "var(--color-text-secondary)" }}>
                                Modification Log ({lineage.modification_history.length})
                              </strong>
                              <ul className="tm-note-text" style={{ paddingLeft: 18 }}>
                                {lineage.modification_history.map((entry) => (
                                  <li key={entry.modification_id}>
                                    <strong>v{entry.version}</strong>: &ldquo;{entry.message}&rdquo; —{" "}
                                    {entry.summary}
                                  </li>
                                ))}
                              </ul>
                            </div>
                          )}
                        </div>
                      )}
                    </article>
                  );
                })}
              </div>
            )}

            {/* Saved Clarification Sessions */}
            <div className="tm-section">
              <div className="tm-section__header">
                <h4 className="tm-section__title">
                  <MessageSquare size={16} color="#5B46F6" />
                  Saved Clarification Sessions
                </h4>
                <Badge variant="muted">{sessions.length} session(s)</Badge>
              </div>

              {sessions.length === 0 ? (
                <div className="tm-empty-state">
                  No clarification sessions recorded for this profile yet.
                </div>
              ) : (
                <div className="tm-item-grid">
                  {sessions.map((session) => {
                    const meta = clarificationBadgeMeta(session.status);
                    const isExpired = session.status === "expired";
                    return (
                      <article
                        key={session.session_id}
                        className="tm-item-card"
                        data-testid={`saved-session-card-${session.session_id}`}
                      >
                        <div className="tm-item-card__top">
                          <strong className="tm-item-card__title">
                            {session.destination
                              ? `Trip to ${session.destination}`
                              : "In-Progress Request"}
                          </strong>
                          <Badge variant={meta.variant}>{meta.label}</Badge>
                        </div>

                        <div
                          className="tm-item-card__meta"
                          style={{ color: "var(--color-text-primary)" }}
                        >
                          &ldquo;{session.original_query}&rdquo;
                        </div>

                        <div className="tm-item-card__meta">
                          <Clock
                            size={12}
                            style={{ verticalAlign: "text-bottom", marginRight: 4 }}
                          />
                          {isExpired
                            ? `Expired at ${formatDateTime(session.expires_at)}`
                            : `Active until ${formatDateTime(session.expires_at)}`}
                        </div>

                        <div className="tm-nl-actions" style={{ marginTop: 6 }}>
                          {isExpired ? (
                            <Button type="button" variant="outline" size="sm" disabled>
                              Expired (Cannot Resume)
                            </Button>
                          ) : (
                            <Button
                              type="button"
                              variant="secondary"
                              size="sm"
                              onClick={() => handleResumeSession(session)}
                              disabled={busyItemId !== null}
                            >
                              <MessageSquare size={14} />
                              Resume Session
                            </Button>
                          )}
                        </div>
                      </article>
                    );
                  })}
                </div>
              )}
            </div>
          </div>
        )}
        </Card>
      </div>
    </main>
  );
};
