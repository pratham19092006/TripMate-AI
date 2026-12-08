import React, { useMemo, useState } from "react";
import {
  AlertCircle,
  ArrowRight,
  BedDouble,
  Bus,
  CalendarDays,
  CheckCircle2,
  Clock,
  Compass,
  ExternalLink,
  Map as MapIcon,
  MapPin,
  PencilLine,
  Phone,
  Plane,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Star,
  TrainFront,
  Users,
  Wallet,
} from "lucide-react";
import type {
  DataKind,
  TravelPlanResponse,
  TripModificationHistoryEntry,
  TripModificationResponse,
  WorkflowStatus,
} from "../types/trip";
import {
  hasCachedImageError,
  isSafeMediaUrl,
  recordImageLoadStatus,
} from "../utils/destinationMedia";
import { TripModificationPanel } from "./TripModificationPanel";
import { Badge, type BadgeVariant } from "./ui/Badge";
import { Button } from "./ui/Button";
import { Card } from "./ui/Card";
import {
  CoordinateMap,
  type MapStopPoint,
  type UnmappedSuggestionItem,
} from "./ui/CoordinateMap";
import { DestinationVisual } from "./ui/DestinationVisual";
import { UnderlineTabs, type UnderlineTabItem } from "./ui/Tabs";

export type TripResultsTab =
  | "overview"
  | "itinerary"
  | "transport"
  | "stays"
  | "budget"
  | "map";

interface TripPlanResultsProps {
  planResult: TravelPlanResponse;
  isRefreshing?: boolean;
  onRefreshTrip?: (requestId: string) => void;
  versions?: TravelPlanResponse[];
  activeVersionNumber?: number;
  originalRequestId?: string;
  modificationHistory?: TripModificationHistoryEntry[];
  onSelectVersion?: (requestId: string) => void;
  onModificationComplete?: (result: TripModificationResponse) => void;
  onHistoryLoaded?: (history: TripModificationHistoryEntry[]) => void;
  onRequestModifyForm?: () => void;
  onPlanNewTrip?: () => void;
  initialModificationPreview?: TripModificationResponse | null;
  initialTab?: TripResultsTab;
  initialShowModify?: boolean;
}

function formatMoney(amount: number, currency: string): string {
  try {
    return new Intl.NumberFormat(currency === "INR" ? "en-IN" : "en-US", {
      style: "currency",
      currency,
      minimumFractionDigits: 0,
      maximumFractionDigits: 0,
    }).format(amount);
  } catch {
    return `${currency} ${amount}`;
  }
}

function formatDurationMinutes(minutes?: number | null): string | null {
  if (typeof minutes !== "number" || !Number.isFinite(minutes) || minutes <= 0) return null;
  const hrs = Math.floor(minutes / 60);
  const mins = Math.round(minutes % 60);
  if (hrs > 0 && mins > 0) return `${hrs}h ${mins}m`;
  if (hrs > 0) return `${hrs}h`;
  return `${mins}m`;
}

function formatDistanceMeters(meters?: number | null): string | null {
  if (typeof meters !== "number" || !Number.isFinite(meters) || meters < 0) return null;
  if (meters >= 1000) return `${(meters / 1000).toFixed(1)} km away`;
  return `${Math.round(meters)} m away`;
}

function customerStatusMeta(status: WorkflowStatus): { label: string; variant: BadgeVariant } {
  switch (status) {
    case "completed":
      return { label: "Plan Ready", variant: "success" };
    case "completed_with_warnings":
      return { label: "Plan Ready • Some Estimates", variant: "warning" };
    case "failed":
      return { label: "Unable to Complete", variant: "error" };
    default:
      return { label: "In Progress", variant: "violet" };
  }
}

function dataKindBadge(kind: DataKind): { label: string; variant: BadgeVariant } {
  switch (kind) {
    case "live_provider":
      return { label: "Live Fare", variant: "success" };
    case "estimate":
      return { label: "Estimated", variant: "warning" };
    case "static_reference":
      return { label: "Discovery Listing", variant: "muted" };
    default:
      return { label: "Limited Data", variant: "muted" };
  }
}

function sanitizeCustomerNote(raw: string): string | null {
  const cleaned = raw
    .replace(/^\[[a-z0-9_:-]+\]\s*/i, "")
    .replace(/provider[_\s]id\s*[:=]\s*[a-z0-9_-]+/gi, "")
    .trim();
  if (!cleaned) return null;
  if (/trace|exception|stack|schema|validator|skipped because not requested/i.test(cleaned)) {
    return null;
  }
  return cleaned;
}

function resolveSelectedModes(pref: string): Set<string> | null {
  const norm = (pref || "").trim().toLowerCase();
  if (!norm || norm === "any" || norm === "all" || norm === "flexible" || norm === "multimodal") {
    return null;
  }
  const tokens = norm.split(/[,/+\s]+/).filter(Boolean);
  const selected = new Set<string>();
  for (const token of tokens) {
    if (token.startsWith("flight") || token === "air") selected.add("flight");
    else if (token.startsWith("train") || token === "rail") selected.add("train");
    else if (token.startsWith("bus") || token === "coach") selected.add("bus");
    else if (token === "car" || token === "drive" || token === "road") {
      selected.add("car");
      selected.add("bus");
    } else if (token.includes("transit")) selected.add("public_transit");
    else selected.add(token);
  }
  return selected.size > 0 ? selected : null;
}

function transportModeIcon(mode: string): React.ReactNode {
  const normalized = mode.toLowerCase();
  if (normalized === "flight") return <Plane size={15} color="#5B46F6" />;
  if (normalized === "train") return <TrainFront size={15} color="#5B46F6" />;
  return <Bus size={15} color="#5B46F6" />;
}

function formatModeLabel(mode: string): string {
  if (mode === "public_transit") return "Local Transit";
  return mode.charAt(0).toUpperCase() + mode.slice(1);
}

function budgetFitBadgeMeta(
  withinBudget: boolean | null | undefined,
  fitStatus: string | null | undefined
): { label: string; variant: BadgeVariant } {
  if (withinBudget === true || fitStatus === "within_budget") {
    return { label: "Within Budget", variant: "success" };
  }
  if (withinBudget === false || fitStatus === "over_budget") {
    return { label: "Over Budget", variant: "warning" };
  }
  if (fitStatus === "no_budget_set") {
    return { label: "No Budget Cap Set", variant: "muted" };
  }
  return { label: "Incomplete Pricing (Unconfirmed)", variant: "warning" };
}

const VerifiedPlaceMedia: React.FC<{ imageUrl?: string | null; title: string }> = ({
  imageUrl,
  title,
}) => {
  const [failed, setFailed] = useState(false);
  const canShow =
    Boolean(imageUrl) &&
    isSafeMediaUrl(imageUrl) &&
    !hasCachedImageError(imageUrl) &&
    !failed;

  if (!canShow) return null;

  return (
    <div
      style={{
        height: 118,
        borderRadius: 8,
        overflow: "hidden",
        marginBottom: 8,
        background: "#F1F5F9",
      }}
    >
      <img
        src={imageUrl!}
        alt={`${title} verified place`}
        style={{ width: "100%", height: "100%", objectFit: "cover", display: "block" }}
        loading="lazy"
        decoding="async"
        onLoad={() => recordImageLoadStatus(imageUrl!, true)}
        onError={() => {
          recordImageLoadStatus(imageUrl!, false);
          setFailed(true);
        }}
      />
    </div>
  );
};

export const TripPlanResults: React.FC<TripPlanResultsProps> = ({
  planResult,
  isRefreshing = false,
  onRefreshTrip,
  versions,
  activeVersionNumber = 1,
  originalRequestId,
  modificationHistory = [],
  onSelectVersion,
  onModificationComplete,
  onHistoryLoaded,
  onRequestModifyForm,
  onPlanNewTrip,
  initialModificationPreview = null,
  initialTab = "overview",
  initialShowModify = false,
}) => {
  const [activeTab, setActiveTab] = useState<TripResultsTab>(initialTab);
  const [showModifyPanel, setShowModifyPanel] = useState<boolean>(
    initialShowModify || Boolean(initialModificationPreview)
  );

  const finalResp = planResult.final_response ?? null;
  const req = planResult.normalized_request;
  const statusMeta = customerStatusMeta(planResult.status);

  const canModify =
    planResult.status === "completed" ||
    planResult.status === "completed_with_warnings" ||
    Boolean(initialModificationPreview) ||
    Boolean(versions && versions.length > 1);

  const selectedModesSet = useMemo(
    () => resolveSelectedModes(req.transport_preference),
    [req.transport_preference]
  );

  const visibleTransportOptions = useMemo(() => {
    if (!finalResp) return [];
    const options = finalResp.transport.options;
    if (!selectedModesSet) return options;
    return options.filter((opt) => selectedModesSet.has(opt.mode.toLowerCase()));
  }, [finalResp, selectedModesSet]);

  const activeTransportStatuses = useMemo(() => {
    if (!finalResp) return [];
    const candidates = [
      { key: "flight", label: "Flights", status: finalResp.transport.flights_status },
      { key: "train", label: "Trains", status: finalResp.transport.trains_status },
      { key: "bus", label: "Buses", status: finalResp.transport.buses_status },
    ];
    return candidates.filter((entry) => {
      if (selectedModesSet && !selectedModesSet.has(entry.key)) return false;
      if (entry.status === "skipped" || entry.status === "not_requested") return false;
      return true;
    });
  }, [finalResp, selectedModesSet]);

  const { mapPoints, unmappedSuggestions, verifiedStopCount, aiSuggestionCount } = useMemo(() => {
    if (!finalResp) {
      return {
        mapPoints: [] as MapStopPoint[],
        unmappedSuggestions: [] as UnmappedSuggestionItem[],
        verifiedStopCount: 0,
        aiSuggestionCount: 0,
      };
    }

    const pts: MapStopPoint[] = [];
    const aiOnly: UnmappedSuggestionItem[] = [];
    const seenKeys = new Set<string>();
    let verifiedCount = 0;
    let suggestionCount = 0;

    finalResp.itinerary.days.forEach((day) => {
      day.items.forEach((item, idx) => {
        if (item.is_confirmed) verifiedCount += 1;
        else if (item.category === "attraction") suggestionCount += 1;

        if (
          item.coordinates &&
          Number.isFinite(item.coordinates.latitude) &&
          Number.isFinite(item.coordinates.longitude)
        ) {
          const dedup = `itin:${item.title.toLowerCase()}:${item.coordinates.latitude.toFixed(4)}`;
          seenKeys.add(dedup);
          pts.push({
            id: `d${day.day_number}-i${idx}-${item.title}`,
            title: item.title,
            subtitle: item.location_name || day.title,
            dayNumber: day.day_number,
            category: item.is_confirmed ? "Verified Stop" : "Suggested Stop",
            group: "itinerary",
            verified: item.is_confirmed,
            coordinates: item.coordinates,
            timeWindow: `${item.start_time}–${item.end_time}`,
          });
        } else if (!item.is_confirmed && item.category === "attraction") {
          aiOnly.push({
            id: `ai-d${day.day_number}-i${idx}`,
            dayNumber: day.day_number,
            title: item.title,
            timeWindow: `${item.start_time}–${item.end_time}`,
          });
        }
      });
    });

    finalResp.hotels.accommodations.forEach((acc, idx) => {
      if (
        acc.coordinates &&
        Number.isFinite(acc.coordinates.latitude) &&
        Number.isFinite(acc.coordinates.longitude)
      ) {
        const key = `${acc.name.toLowerCase()}:${acc.coordinates.latitude.toFixed(4)}`;
        if (!seenKeys.has(key)) {
          seenKeys.add(key);
          pts.push({
            id: `stay-${idx}-${acc.name}`,
            title: acc.name,
            subtitle: acc.address || "Accommodation (Discovery)",
            category: "Stay",
            group: "stay",
            verified: true,
            coordinates: acc.coordinates,
          });
        }
      }
    });

    finalResp.destination_activities.activities.forEach((act, idx) => {
      if (
        act.coordinates &&
        Number.isFinite(act.coordinates.latitude) &&
        Number.isFinite(act.coordinates.longitude)
      ) {
        const key = `itin:${act.name.toLowerCase()}:${act.coordinates.latitude.toFixed(4)}`;
        if (!seenKeys.has(key)) {
          seenKeys.add(key);
          pts.push({
            id: `poi-${idx}-${act.name}`,
            title: act.name,
            subtitle: act.address || act.category || "Discovered Attraction",
            category: "Attraction",
            group: "attraction",
            verified: true,
            coordinates: act.coordinates,
          });
        }
      }
    });

    return {
      mapPoints: pts,
      unmappedSuggestions: aiOnly,
      verifiedStopCount: verifiedCount,
      aiSuggestionCount: suggestionCount,
    };
  }, [finalResp]);

  const heroVerifiedPhoto = useMemo(() => {
    if (!finalResp) return null;
    for (const act of finalResp.destination_activities.activities) {
      if (act.image_url && isSafeMediaUrl(act.image_url) && !hasCachedImageError(act.image_url)) {
        return act.image_url;
      }
    }
    for (const acc of finalResp.hotels.accommodations) {
      if (acc.image_url && isSafeMediaUrl(acc.image_url) && !hasCachedImageError(acc.image_url)) {
        return acc.image_url;
      }
    }
    return null;
  }, [finalResp]);

  const showStaysTab = Boolean(
    finalResp &&
      (req.include_hotel_recommendations ||
        finalResp.hotels.accommodations.length > 0 ||
        finalResp.destination_activities.activities.length > 0)
  );

  const tabs: UnderlineTabItem<TripResultsTab>[] = [
    { id: "overview", label: "Overview", icon: <Compass size={15} /> },
    {
      id: "itinerary",
      label: "Itinerary",
      count: finalResp?.itinerary.days.length,
      icon: <CalendarDays size={15} />,
    },
    {
      id: "transport",
      label: "Transport",
      count: visibleTransportOptions.length || undefined,
      icon: transportModeIcon(req.transport_preference || "flight"),
    },
    ...(showStaysTab
      ? [
          {
            id: "stays" as TripResultsTab,
            label: "Stays & Places",
            count:
              (finalResp?.hotels.accommodations.length ?? 0) +
                (finalResp?.destination_activities.activities.length ?? 0) ||
              undefined,
            icon: <BedDouble size={15} />,
          },
        ]
      : []),
    { id: "budget", label: "Budget", icon: <Wallet size={15} /> },
    {
      id: "map",
      label: "Map",
      count: mapPoints.length || undefined,
      icon: <MapIcon size={15} />,
    },
  ];

  const totalBudget = req.total_budget ?? null;
  const estimatedTotal = finalResp?.budget.total_estimated ?? null;
  const currency = finalResp?.budget.currency ?? req.currency;
  const quotedTotal = finalResp?.budget.quoted_total ?? null;
  const estimatedGuidanceTotal = finalResp?.budget.estimated_guidance_total ?? null;
  const budgetPct =
    estimatedTotal != null && totalBudget != null && totalBudget > 0
      ? Math.min(100, Math.round((estimatedTotal / totalBudget) * 100))
      : 0;
  const fitBadge = budgetFitBadgeMeta(
    finalResp?.budget.within_budget,
    finalResp?.budget.budget_fit_status
  );

  return (
    <Card className="tm-result-card tm-result-card--wide">
      <DestinationVisual
        destination={req.destination}
        subtitle={`${req.source} to ${req.destination} • ${req.departure_date} – ${req.return_date}`}
        badgeText={statusMeta.label}
        verifiedPhotoUrl={heroVerifiedPhoto}
        height={176}
      />

      {/* Customer Title & Primary Action Bar */}
      <div className="tm-result-header" style={{ marginTop: 18 }}>
        <div>
          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <Badge variant={statusMeta.variant}>{statusMeta.label}</Badge>
            <Badge variant="muted">Version {activeVersionNumber}</Badge>
            <Badge variant="muted">
              {req.transport_preference === "any"
                ? "Flexible Transport"
                : `${formatModeLabel(req.transport_preference)} Selected`}
            </Badge>
          </div>
          <h3 style={{ margin: "8px 0 4px", fontSize: "1.35rem" }}>
            {req.source} &rarr; {req.destination}
          </h3>
          <p className="tm-subtitle" style={{ fontSize: "0.875rem" }}>
            {planResult.trip_duration_days} day{planResult.trip_duration_days === 1 ? "" : "s"} •{" "}
            {req.travelers} traveler{req.travelers === 1 ? "" : "s"} •{" "}
            {totalBudget != null ? (
              <>
                Target budget{" "}
                <strong className="tabular-nums">{formatMoney(totalBudget, req.currency)}</strong>
              </>
            ) : (
              <strong>No Budget Cap Set</strong>
            )}
          </p>
        </div>

        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
          {canModify && (
            <Button
              type="button"
              variant={!onRequestModifyForm && showModifyPanel ? "secondary" : "primary"}
              onClick={() => {
                if (onRequestModifyForm) {
                  onRequestModifyForm();
                } else {
                  setShowModifyPanel((prev) => !prev);
                }
              }}
            >
              <PencilLine size={15} />
              {!onRequestModifyForm && showModifyPanel ? "Hide Modify Trip" : "Modify Trip"}
            </Button>
          )}
          {onPlanNewTrip && (
            <Button type="button" variant="secondary" onClick={onPlanNewTrip}>
              Plan New Trip
            </Button>
          )}
          {onRefreshTrip && (
            <Button
              type="button"
              variant="outline"
              disabled={isRefreshing}
              onClick={() => onRefreshTrip(planResult.request_id)}
            >
              <RefreshCw size={14} className={isRefreshing ? "tm-spin" : undefined} />
              {isRefreshing ? "Refreshing..." : "Refresh"}
            </Button>
          )}
        </div>
      </div>

      {/* Inline Trip Modification Panel */}
      {canModify && showModifyPanel && (
        <div style={{ marginBottom: 20 }}>
          <TripModificationPanel
            planResult={planResult}
            versions={versions}
            activeVersionNumber={activeVersionNumber}
            originalRequestId={originalRequestId}
            modificationHistory={modificationHistory}
            onSelectVersion={onSelectVersion}
            onModificationComplete={onModificationComplete}
            onHistoryLoaded={onHistoryLoaded}
            initialPreview={initialModificationPreview}
          />
        </div>
      )}

      {/* Clean Status Banner */}
      {planResult.status === "failed" ? (
        <div className="tm-alert tm-alert--error" role="alert">
          <AlertCircle size={18} style={{ flexShrink: 0, marginTop: 2 }} />
          <div>
            <strong>We couldn’t finish building your plan.</strong>{" "}
            {sanitizeCustomerNote(planResult.message) ||
              "Please adjust your travel dates or preferences and try again."}
          </div>
        </div>
      ) : (
        finalResp?.summary_text && (
          <div className="tm-alert tm-alert--success" role="status">
            <CheckCircle2 size={18} style={{ flexShrink: 0, marginTop: 2 }} />
            <div>{finalResp.summary_text}</div>
          </div>
        )
      )}

      {/* Horizontal Customer Navigation */}
      {finalResp && (
        <>
          <UnderlineTabs
            tabs={tabs}
            activeTab={activeTab}
            onChange={setActiveTab}
            ariaLabel="Trip plan sections"
          />

          {/* OVERVIEW TAB */}
          {activeTab === "overview" && (
            <div>
              <div className="tm-summary-kpi-grid">
                <div className="tm-summary-kpi">
                  <span className="tm-summary-kpi__label">
                    <Wallet size={13} color="#5B46F6" /> Quoted / Estimated
                  </span>
                  <span className="tm-summary-kpi__value tabular-nums">
                    {estimatedTotal != null
                      ? formatMoney(estimatedTotal, currency)
                      : "Pending Quotes"}
                  </span>
                </div>
                <div className="tm-summary-kpi">
                  <span className="tm-summary-kpi__label">
                    <CalendarDays size={13} color="#5B46F6" /> Travel Window
                  </span>
                  <span className="tm-summary-kpi__value tabular-nums">
                    {req.departure_date} → {req.return_date}
                  </span>
                </div>
                <div className="tm-summary-kpi">
                  <span className="tm-summary-kpi__label">
                    <Users size={13} color="#5B46F6" /> Party &amp; Mode
                  </span>
                  <span className="tm-summary-kpi__value">
                    {req.travelers} Traveler(s) •{" "}
                    {req.transport_preference === "any"
                      ? "Any Mode"
                      : formatModeLabel(req.transport_preference)}
                  </span>
                </div>
                <div className="tm-summary-kpi">
                  <span className="tm-summary-kpi__label">
                    <MapPin size={13} color="#5B46F6" /> Schedule &amp; Map
                  </span>
                  <span className="tm-summary-kpi__value tabular-nums">
                    {verifiedStopCount} Verified • {aiSuggestionCount} AI Picks
                  </span>
                </div>
              </div>

              {(finalResp.trip_summary.highlights.length > 0 || req.travel_preferences.length > 0) && (
                <div style={{ marginBottom: 18 }}>
                  <div
                    style={{
                      fontSize: "0.82rem",
                      fontWeight: 600,
                      color: "var(--color-text-secondary)",
                      marginBottom: 8,
                    }}
                  >
                    Highlights &amp; Trip Focus
                  </div>
                  <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                    {finalResp.trip_summary.highlights.map((item) => (
                      <Badge key={item} variant="violet">
                        {item}
                      </Badge>
                    ))}
                    {req.travel_preferences.map((pref) => (
                      <Badge key={pref} variant="muted">
                        {pref}
                      </Badge>
                    ))}
                  </div>
                </div>
              )}

              <div className="tm-item-grid">
                <div className="tm-item-card">
                  <div className="tm-item-card__top">
                    <span
                      className="tm-item-card__title"
                      style={{ display: "inline-flex", alignItems: "center", gap: 6 }}
                    >
                      {transportModeIcon(req.transport_preference || "flight")}
                      Top Transport Match
                    </span>
                    <Badge variant="violet">{visibleTransportOptions.length} found</Badge>
                  </div>
                  {visibleTransportOptions[0] ? (
                    <div className="tm-item-card__meta">
                      <strong>{visibleTransportOptions[0].title}</strong>
                      {visibleTransportOptions[0].price != null &&
                      visibleTransportOptions[0].currency
                        ? ` — ${formatMoney(
                            visibleTransportOptions[0].price,
                            visibleTransportOptions[0].currency
                          )}`
                        : " — Fare unavailable"}
                    </div>
                  ) : (
                    <div className="tm-item-card__meta">
                      Open the Transport tab to inspect route notes and links.
                    </div>
                  )}
                  <button
                    type="button"
                    className="tm-ext-link"
                    style={{ background: "none", border: "none", padding: 0, cursor: "pointer" }}
                    onClick={() => setActiveTab("transport")}
                  >
                    View transport details <ArrowRight size={13} />
                  </button>
                </div>

                <div className="tm-item-card">
                  <div className="tm-item-card__top">
                    <span
                      className="tm-item-card__title"
                      style={{ display: "inline-flex", alignItems: "center", gap: 6 }}
                    >
                      <CalendarDays size={15} color="#5B46F6" />
                      Day 1 Snapshot
                    </span>
                    <Badge variant="muted">{finalResp.itinerary.days.length} days</Badge>
                  </div>
                  {finalResp.itinerary.days[0] ? (
                    <div className="tm-item-card__meta">
                      <strong>{finalResp.itinerary.days[0].title}</strong> —{" "}
                      {finalResp.itinerary.days[0].items.length} planned stop(s)
                    </div>
                  ) : (
                    <div className="tm-item-card__meta">
                      Open the Itinerary tab to explore the schedule.
                    </div>
                  )}
                  <button
                    type="button"
                    className="tm-ext-link"
                    style={{ background: "none", border: "none", padding: 0, cursor: "pointer" }}
                    onClick={() => setActiveTab("itinerary")}
                  >
                    Open full itinerary <ArrowRight size={13} />
                  </button>
                </div>
              </div>
            </div>
          )}

          {/* ITINERARY TAB */}
          {activeTab === "itinerary" && (
            <div>
              {finalResp.itinerary.days.length > 0 ? (
                finalResp.itinerary.days.map((day) => (
                  <div key={day.day_number} className="tm-day-card">
                    <div className="tm-day-card__header">
                      <div>
                        <strong style={{ fontSize: "1rem" }}>
                          Day {day.day_number}: {day.title}
                        </strong>
                        {day.date && (
                          <span className="tm-item-card__meta" style={{ marginLeft: 8 }}>
                            {day.date}
                          </span>
                        )}
                      </div>
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                        {day.weather_summary && <Badge variant="muted">{day.weather_summary}</Badge>}
                        {day.accommodation_base && (
                          <Badge variant="violet">Base: {day.accommodation_base}</Badge>
                        )}
                      </div>
                    </div>

                    <div className="tm-timeline-rail">
                      {day.items.map((item, idx) => {
                        const isVerified = Boolean(item.is_confirmed && item.source_place_id);
                        return (
                          <div
                            key={`${day.day_number}-${idx}-${item.title}`}
                            className="tm-timeline-stop"
                          >
                            <div className="tm-item-card__top">
                              <div>
                                <div className="tm-timeline-time tabular-nums">
                                  {item.start_time} – {item.end_time}
                                </div>
                                <div className="tm-item-card__title">{item.title}</div>
                              </div>
                              {isVerified ? (
                                <Badge variant="success">
                                  <ShieldCheck size={12} style={{ marginRight: 3 }} />
                                  Verified Place
                                </Badge>
                              ) : (
                                <Badge variant="warning">
                                  <Sparkles size={12} style={{ marginRight: 3 }} />
                                  {item.category === "attraction"
                                    ? "General AI Suggestion"
                                    : "Suggested"}
                                </Badge>
                              )}
                            </div>
                            <div className="tm-item-card__meta">{item.description}</div>
                            {(item.location_name || item.travel_distance_meters != null) && (
                              <div
                                className="tm-item-card__meta"
                                style={{
                                  display: "flex",
                                  gap: 8,
                                  alignItems: "center",
                                  flexWrap: "wrap",
                                }}
                              >
                                {item.location_name && (
                                  <span style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                                    <MapPin size={12} color="#5B46F6" />
                                    {item.location_name}
                                  </span>
                                )}
                                {item.travel_distance_meters != null && (
                                  <span className="tabular-nums">
                                    • ~{(item.travel_distance_meters / 1000).toFixed(1)} km transfer
                                  </span>
                                )}
                              </div>
                            )}
                            {item.data_source_note && (
                              <div className="tm-item-card__meta" style={{ fontSize: "0.75rem" }}>
                                {item.data_source_note}
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>

                    {day.notes && <p className="tm-note-text">{day.notes}</p>}
                  </div>
                ))
              ) : (
                <div className="tm-empty-visual">
                  <CalendarDays size={28} color="#5B46F6" />
                  <strong>Itinerary Schedule Unavailable</strong>
                  <p className="tm-note-text">
                    Detailed day-by-day activities were not generated for this request. Try clicking
                    Modify Trip to refine dates or interests.
                  </p>
                </div>
              )}
            </div>
          )}

          {/* TRANSPORT TAB */}
          {activeTab === "transport" && (
            <div>
              {activeTransportStatuses.length > 0 && (
                <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 14 }}>
                  {activeTransportStatuses.map((entry) => (
                    <Badge key={entry.key} variant="muted">
                      {entry.label}: {entry.status}
                    </Badge>
                  ))}
                </div>
              )}

              {visibleTransportOptions.length > 0 ? (
                <div className="tm-item-grid">
                  {visibleTransportOptions.map((opt, idx) => {
                    const kind = dataKindBadge(opt.data_kind);
                    const durationLabel = formatDurationMinutes(opt.duration_minutes);
                    const stopsLabel =
                      typeof opt.stops === "number"
                        ? opt.stops === 0
                          ? "Nonstop"
                          : `${opt.stops} stop${opt.stops === 1 ? "" : "s"}`
                        : null;
                    return (
                      <div key={`${opt.mode}-${opt.title}-${idx}`} className="tm-item-card">
                        <div className="tm-item-card__top">
                          <span
                            className="tm-item-card__title"
                            style={{ display: "inline-flex", alignItems: "center", gap: 6 }}
                          >
                            {transportModeIcon(opt.mode)}
                            {opt.title}
                          </span>
                          <Badge variant={kind.variant}>{kind.label}</Badge>
                        </div>

                        <div className="tm-item-card__badges">
                          <Badge variant="muted">{formatModeLabel(opt.mode)}</Badge>
                          {opt.service_number && <Badge variant="muted">#{opt.service_number}</Badge>}
                          {opt.travel_class && <Badge variant="violet">{opt.travel_class}</Badge>}
                          {stopsLabel && <Badge variant="muted">{stopsLabel}</Badge>}
                        </div>

                        <div className="tm-item-card__meta">
                          {opt.carrier_or_operator ? `${opt.carrier_or_operator}` : "Carrier N/A"}
                          {opt.route ? ` • ${opt.route}` : ""}
                        </div>

                        {(opt.departure_time || opt.arrival_time || durationLabel) && (
                          <div className="tm-item-card__meta tabular-nums">
                            {opt.departure_time
                              ? `Dep ${opt.departure_time}${
                                  opt.departure_timezone ? ` (${opt.departure_timezone})` : ""
                                }`
                              : ""}
                            {opt.departure_time && opt.arrival_time ? " → " : ""}
                            {opt.arrival_time
                              ? `Arr ${opt.arrival_time}${
                                  opt.arrival_timezone ? ` (${opt.arrival_timezone})` : ""
                                }`
                              : ""}
                            {durationLabel && (
                              <span style={{ display: "inline-flex", alignItems: "center", gap: 3, marginLeft: 8 }}>
                                <Clock size={12} /> {durationLabel}
                              </span>
                            )}
                          </div>
                        )}

                        <div className="tm-item-card__meta tabular-nums" style={{ fontWeight: 600, color: "#111827" }}>
                          {opt.price != null && opt.currency
                            ? formatMoney(opt.price, opt.currency)
                            : "Live pricing unavailable"}
                          {opt.availability_status ? ` • ${opt.availability_status}` : ""}
                        </div>

                        {opt.external_url && (
                          <a
                            className="tm-ext-link"
                            href={opt.external_url}
                            target="_blank"
                            rel="noopener noreferrer"
                          >
                            Verify availability &amp; book externally <ExternalLink size={12} />
                          </a>
                        )}
                      </div>
                    );
                  })}
                </div>
              ) : (
                <div className="tm-empty-visual">
                  {transportModeIcon(req.transport_preference || "flight")}
                  <strong>No Live Fares Retrieved Yet</strong>
                  <p className="tm-note-text">
                    Live carrier quotes were not returned for the selected transport mode. You can
                    check external provider links or adjust transport mode via Modify Trip.
                  </p>
                </div>
              )}

              {finalResp.transport.notes
                .map(sanitizeCustomerNote)
                .filter((n): n is string => Boolean(n))
                .map((note) => (
                  <p key={note} className="tm-note-text">
                    {note}
                  </p>
                ))}
            </div>
          )}

          {/* STAYS & PLACES TAB */}
          {activeTab === "stays" && (
            <div style={{ display: "flex", flexDirection: "column", gap: 20 }}>
              {(req.include_hotel_recommendations || finalResp.hotels.accommodations.length > 0) && (
                <div>
                  <div className="tm-section__header">
                    <h4 className="tm-section__title">
                      <BedDouble size={16} color="#5B46F6" />
                      Recommended Stays
                    </h4>
                    <Badge variant="muted">
                      {finalResp.hotels.supports_live_pricing
                        ? "Live Rates Available"
                        : "Geoapify Discovery Only • No Live Pricing/Booking"}
                    </Badge>
                  </div>
                  {finalResp.hotels.accommodations.length > 0 ? (
                    <div className="tm-item-grid">
                      {finalResp.hotels.accommodations.map((hotel, idx) => {
                        const kind = dataKindBadge(hotel.data_kind);
                        const distLabel = formatDistanceMeters(hotel.distance_meters);
                        return (
                          <div key={`${hotel.name}-${idx}`} className="tm-item-card">
                            <VerifiedPlaceMedia imageUrl={hotel.image_url} title={hotel.name} />
                            <div className="tm-item-card__top">
                              <span className="tm-item-card__title">{hotel.name}</span>
                              <Badge variant={kind.variant}>{kind.label}</Badge>
                            </div>

                            <div className="tm-item-card__badges">
                              {hotel.category && <Badge variant="muted">{hotel.category}</Badge>}
                              {typeof hotel.stars === "number" && (
                                <Badge variant="violet">
                                  <Star size={11} style={{ marginRight: 3 }} />
                                  {hotel.stars}-Star
                                </Badge>
                              )}
                              {hotel.amenities?.map((am) => (
                                <Badge key={am} variant="success">
                                  {am}
                                </Badge>
                              ))}
                              {distLabel && <Badge variant="muted">{distLabel}</Badge>}
                            </div>

                            {hotel.address && (
                              <div className="tm-item-card__meta">
                                <MapPin size={12} style={{ verticalAlign: "text-bottom", marginRight: 4 }} />
                                {hotel.address}
                              </div>
                            )}
                            {hotel.phone && (
                              <div className="tm-item-card__meta">
                                <Phone size={12} style={{ verticalAlign: "text-bottom", marginRight: 4 }} />
                                {hotel.phone}
                              </div>
                            )}
                            <div className="tm-item-card__meta">
                              {hotel.is_bookable
                                ? "External booking available"
                                : "Discovery listing only (room availability & rates not live)"}
                            </div>
                            {hotel.website && (
                              <a
                                className="tm-ext-link"
                                href={hotel.website}
                                target="_blank"
                                rel="noopener noreferrer"
                              >
                                Visit property website <ExternalLink size={12} />
                              </a>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  ) : (
                    <p className="tm-note-text">
                      Stay recommendations are currently unavailable for this search.
                    </p>
                  )}
                </div>
              )}

              <div>
                <div className="tm-section__header">
                  <h4 className="tm-section__title">
                    <Compass size={16} color="#5B46F6" />
                    Verified Attractions &amp; Local Places
                  </h4>
                  <Badge variant="muted">
                    {finalResp.destination_activities.activities.length} place(s)
                  </Badge>
                </div>
                {finalResp.destination_activities.activities.length > 0 ? (
                  <div className="tm-item-grid">
                    {finalResp.destination_activities.activities.map((act, idx) => {
                      const kind = dataKindBadge(act.data_kind);
                      const distLabel = formatDistanceMeters(act.distance_meters);
                      return (
                        <div key={`${act.name}-${idx}`} className="tm-item-card">
                          <VerifiedPlaceMedia imageUrl={act.image_url} title={act.name} />
                          <div className="tm-item-card__top">
                            <span className="tm-item-card__title">{act.name}</span>
                            <Badge variant={kind.variant}>{kind.label}</Badge>
                          </div>
                          <div className="tm-item-card__badges">
                            {act.category && <Badge variant="muted">{act.category}</Badge>}
                            {distLabel && <Badge variant="muted">{distLabel}</Badge>}
                          </div>
                          {act.address && <div className="tm-item-card__meta">{act.address}</div>}
                          {act.opening_hours && (
                            <div className="tm-item-card__meta">Hours: {act.opening_hours}</div>
                          )}
                          {act.website && (
                            <a
                              className="tm-ext-link"
                              href={act.website}
                              target="_blank"
                              rel="noopener noreferrer"
                            >
                              Attraction details <ExternalLink size={12} />
                            </a>
                          )}
                        </div>
                      );
                    })}
                  </div>
                ) : (
                  <p className="tm-note-text">
                    No verified destination attractions were returned; general AI suggestions are shown in
                    the Itinerary tab.
                  </p>
                )}
              </div>

              {finalResp.external_links.length > 0 && (
                <div>
                  <div className="tm-section__header">
                    <h4 className="tm-section__title">
                      <ExternalLink size={16} color="#5B46F6" />
                      Partner Booking &amp; Reference Links
                    </h4>
                  </div>
                  <div className="tm-item-grid">
                    {finalResp.external_links.map((lnk, idx) => (
                      <div key={`${lnk.url}-${idx}`} className="tm-item-card">
                        <div className="tm-item-card__top">
                          <span className="tm-item-card__title">{lnk.label}</span>
                          <Badge variant="muted">{lnk.category}</Badge>
                        </div>
                        <a
                          className="tm-ext-link"
                          href={lnk.url}
                          target="_blank"
                          rel="noopener noreferrer"
                        >
                          Open external link <ExternalLink size={12} />
                        </a>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}

          {/* BUDGET TAB */}
          {activeTab === "budget" && (
            <div>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 8, marginBottom: 14 }}>
                <Badge variant={fitBadge.variant}>{fitBadge.label}</Badge>
                <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                  {quotedTotal != null && quotedTotal > 0 && (
                    <Badge variant="success" >
                      Quoted: {formatMoney(quotedTotal, currency)}
                    </Badge>
                  )}
                  {estimatedGuidanceTotal != null && estimatedGuidanceTotal > 0 && (
                    <Badge variant="warning">
                      Estimated Guidance: {formatMoney(estimatedGuidanceTotal, currency)}
                    </Badge>
                  )}
                </div>
              </div>

              <div className="tm-summary-kpi-grid">
                <div className="tm-summary-kpi">
                  <span className="tm-summary-kpi__label">Target Budget</span>
                  <span className="tm-summary-kpi__value tabular-nums">
                    {totalBudget != null ? formatMoney(totalBudget, req.currency) : "Not Set"}
                  </span>
                </div>
                <div className="tm-summary-kpi">
                  <span className="tm-summary-kpi__label">Quoted / Supplied Total</span>
                  <span className="tm-summary-kpi__value tabular-nums">
                    {estimatedTotal != null
                      ? formatMoney(estimatedTotal, currency)
                      : "Unavailable (No Quotes)"}
                  </span>
                </div>
                <div className="tm-summary-kpi">
                  <span className="tm-summary-kpi__label">Per Traveler</span>
                  <span className="tm-summary-kpi__value tabular-nums">
                    {finalResp.budget.per_person_estimated != null
                      ? formatMoney(finalResp.budget.per_person_estimated, currency)
                      : "Unavailable"}
                  </span>
                </div>
                <div className="tm-summary-kpi">
                  <span className="tm-summary-kpi__label">Remaining Margin</span>
                  <span className="tm-summary-kpi__value tabular-nums">
                    {finalResp.budget.budget_delta != null
                      ? formatMoney(finalResp.budget.budget_delta, currency)
                      : "Unavailable"}
                  </span>
                </div>
              </div>

              {estimatedTotal != null && totalBudget != null && totalBudget > 0 && (
                <div className="tm-dashboard-subcard" style={{ marginBottom: 16 }}>
                  <div
                    style={{
                      display: "flex",
                      justifyContent: "space-between",
                      fontSize: "0.85rem",
                      fontWeight: 600,
                    }}
                  >
                    <span>Known Pricing vs Target Budget</span>
                    <span className="tabular-nums">{budgetPct}% utilized</span>
                  </div>
                  <div className="tm-budget-meter">
                    <div
                      className="tm-budget-meter__bar"
                      style={{
                        width: `${budgetPct}%`,
                        background:
                          estimatedTotal > totalBudget ? "#D97706" : "var(--color-brand-primary)",
                      }}
                    />
                  </div>
                </div>
              )}

              {finalResp.budget.llm_guidance && (
                <div className="tm-alert tm-alert--violet" style={{ marginBottom: 16 }}>
                  <Sparkles size={16} style={{ flexShrink: 0, marginTop: 2 }} />
                  <div>
                    <strong>AI Budget Planning Guidance:</strong> {finalResp.budget.llm_guidance}
                  </div>
                </div>
              )}

              {finalResp.budget.categories.length > 0 && (
                <div className="tm-item-grid">
                  {finalResp.budget.categories.map((cat) => {
                    const share =
                      estimatedTotal && estimatedTotal > 0
                        ? Math.min(100, Math.round((cat.estimated_amount / estimatedTotal) * 100))
                        : 0;
                    const isUnknown = cat.status === "unknown";
                    return (
                      <div key={cat.category} className="tm-item-card">
                        <div className="tm-item-card__top">
                          <span
                            className="tm-item-card__title"
                            style={{ textTransform: "capitalize" }}
                          >
                            {cat.category.replace(/_/g, " ")}
                          </span>
                          <Badge
                            variant={
                              cat.status === "quoted"
                                ? "success"
                                : cat.status === "estimated" || cat.status === "partially_quoted"
                                ? "warning"
                                : "muted"
                            }
                          >
                            {cat.status === "quoted"
                              ? "Verified Quote"
                              : cat.status === "estimated"
                              ? "Estimated Guide"
                              : cat.status === "partially_quoted"
                              ? "Foreign Quote"
                              : "Unpriced"}
                          </Badge>
                        </div>
                        <div className="tm-item-card__title tabular-nums">
                          {isUnknown
                            ? "Price Unavailable"
                            : formatMoney(cat.estimated_amount, cat.currency)}
                        </div>
                        {!isUnknown && share > 0 && (
                          <div className="tm-budget-meter">
                            <div className="tm-budget-meter__bar" style={{ width: `${share}%` }} />
                          </div>
                        )}
                        {cat.notes && <div className="tm-item-card__meta">{cat.notes}</div>}
                      </div>
                    );
                  })}
                </div>
              )}

              {finalResp.budget.missing_cost_categories.length > 0 && (
                <p className="tm-note-text">
                  Pending quotes for:{" "}
                  {finalResp.budget.missing_cost_categories.join(", ")} (not included in estimated
                  total).
                </p>
              )}

              {Object.keys(finalResp.budget.unconverted_totals).length > 0 && (
                <p className="tm-note-text tabular-nums">
                  Additional foreign-currency amounts:{" "}
                  {Object.entries(finalResp.budget.unconverted_totals)
                    .map(([curr, val]) => formatMoney(val, curr))
                    .join(", ")}
                  .
                </p>
              )}

              {finalResp.budget.recommendations.length > 0 && (
                <div className="tm-section">
                  <h4 className="tm-section__title" style={{ marginBottom: 8 }}>
                    Money-Saving &amp; Budget Tips
                  </h4>
                  {finalResp.budget.recommendations.map((rec, idx) => (
                    <p key={`${idx}-${rec.title}`} className="tm-note-text">
                      <strong>{rec.title}:</strong> {rec.description}
                    </p>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* MAP TAB */}
          {activeTab === "map" && (
            <CoordinateMap
              destination={req.destination}
              points={mapPoints}
              unmappedSuggestions={unmappedSuggestions}
            />
          )}
        </>
      )}
    </Card>
  );
};
