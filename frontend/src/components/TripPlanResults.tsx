import React, { useEffect, useMemo, useState } from "react";
import {
  AlertCircle,
  ArrowLeftRight,
  ArrowRight,
  BedDouble,
  Bus,
  CalendarDays,
  CheckCircle2,
  Clock,
  Compass,
  ExternalLink,
  Landmark,
  Map as MapIcon,
  MapPin,
  PencilLine,
  Phone,
  Plane,
  RefreshCw,
  Search,
  ShieldCheck,
  Sparkles,
  Star,
  Sun,
  TrainFront,
  Users,
  Utensils,
  Wallet,
} from "lucide-react";
import type {
  DataKind,
  TransportOptionSummary,
  TravelPlanResponse,
  TripModificationHistoryEntry,
  TripModificationResponse,
  WorkflowStatus,
} from "../types/trip";
import {
  buildItineraryStopImageQuery,
  fetchDynamicStopThumbnail,
  hasCachedImageError,
  isSafeMediaUrl,
  recordImageLoadStatus,
} from "../utils/destinationMedia";
import {
  availabilityTierForOption,
  classifyAvailabilityStatus,
  computeOptionFare,
  formatAvailabilityTimestamp,
  formatDateHeader,
  formatDurationCompact,
  formatPlaceWithCode,
  formatTimeDisplay,
  formatWindowShort,
  getAvailabilityBadgeMeta,
  parseRouteEndpoints,
  pickDefaultSelection,
  recalculateBudgetForSelection,
  splitTransportOptionsByDirection,
  type IndexedTransportOption,
} from "../utils/journeyOverview";
import { TripModificationPanel } from "./TripModificationPanel";
import { Badge, type BadgeVariant } from "./ui/Badge";
import { Button } from "./ui/Button";
import { Card } from "./ui/Card";
import {
  CoordinateMap,
  type MapStopPoint,
  type UnmappedSuggestionItem,
} from "./ui/CoordinateMap";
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

function dataKindBadge(kind: DataKind, hasPrice: boolean = true): { label: string; variant: BadgeVariant } {
  switch (kind) {
    case "live_provider":
      return hasPrice
        ? { label: "Live Fare", variant: "success" }
        : { label: "Schedule only", variant: "muted" };
    case "estimate":
      return { label: "Estimated", variant: "warning" };
    case "static_reference":
      return { label: "Schedule only", variant: "muted" };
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

function extractContextReductionNotice(planResult: TravelPlanResponse): string | null {
  const finalResp = planResult.final_response;
  const candidates: string[] = [
    ...(Array.isArray(planResult.warnings) ? planResult.warnings : []),
    ...(Array.isArray(finalResp?.warnings) ? finalResp.warnings : []),
  ];
  const hasReduction = candidates.some((w) =>
    /(?:trimmed to fit AI prompt limits|context.*reduced|context.*budget)/i.test(String(w ?? ""))
  );
  if (!hasReduction) return null;
  return "Optional background context was trimmed to fit AI processing limits. Your core route, dates, travelers, and verified quotes were preserved.";
}

function formatModeLabel(mode: string): string {
  if (mode === "public_transit") return "Local Transit";
  return mode.charAt(0).toUpperCase() + mode.slice(1);
}

function formatDayShortLabel(rawDate?: string | null, withWeekday = false): string | null {
  if (!rawDate) return null;
  const parsed = new Date(`${rawDate.slice(0, 10)}T00:00:00`);
  if (Number.isNaN(parsed.getTime())) return rawDate;
  return parsed.toLocaleDateString("en-US", {
    ...(withWeekday ? { weekday: "short" } : {}),
    month: "short",
    day: "numeric",
  });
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

  const { outboundOptions, returnOptions } = useMemo(
    () => splitTransportOptionsByDirection(visibleTransportOptions, req.source, req.destination),
    [visibleTransportOptions, req.source, req.destination]
  );

  const { defaultOutboundIdx, defaultReturnIdx } = useMemo(
    () => pickDefaultSelection(outboundOptions, returnOptions),
    [outboundOptions, returnOptions]
  );

  const [selectedOutboundIdx, setSelectedOutboundIdx] = useState<number | null>(defaultOutboundIdx);
  const [selectedReturnIdx, setSelectedReturnIdx] = useState<number | null>(defaultReturnIdx);
  const [switcherLeg, setSwitcherLeg] = useState<"outbound" | "return" | null>(null);
  const [activeItineraryDay, setActiveItineraryDay] = useState<number>(
    finalResp?.itinerary.days[0]?.day_number ?? 1
  );
  const [dynamicStopThumbs, setDynamicStopThumbs] = useState<Record<string, string>>({});
  const [failedStopUrls, setFailedStopUrls] = useState<Record<string, true>>({});
  const [staySearchQuery, setStaySearchQuery] = useState("");
  const [stayCategoryChip, setStayCategoryChip] = useState<
    "all" | "luxury" | "premium" | "budget" | "apartments" | "places"
  >("all");
  const [staySortBy, setStaySortBy] = useState<
    "price_asc" | "price_desc" | "rating_desc" | "distance_asc"
  >("price_asc");
  const [stayMinRating, setStayMinRating] = useState<number>(0);
  const [stayPriceBand, setStayPriceBand] = useState<
    "all" | "under_3000" | "3000_9000" | "over_9000"
  >("all");
  const [stayAmenityFilter, setStayAmenityFilter] = useState<string>("all");
  const [selectedStayKey, setSelectedStayKey] = useState<string | null>(null);

  useEffect(() => {
    setSelectedOutboundIdx(defaultOutboundIdx);
    setSelectedReturnIdx(defaultReturnIdx);
    setSwitcherLeg(null);
    setActiveItineraryDay(finalResp?.itinerary.days[0]?.day_number ?? 1);
  }, [planResult.request_id, defaultOutboundIdx, defaultReturnIdx, finalResp]);

  const stopPhotoLookup = useMemo(() => {
    const byTitle = new Map<string, string>();
    if (!finalResp) return { byTitle };
    for (const act of finalResp.destination_activities.activities) {
      if (act.image_url && isSafeMediaUrl(act.image_url) && !hasCachedImageError(act.image_url)) {
        const key = act.name.trim().toLowerCase();
        if (key && !byTitle.has(key)) byTitle.set(key, act.image_url);
      }
    }
    return { byTitle };
  }, [finalResp]);

  useEffect(() => {
    if (!finalResp || finalResp.itinerary.days.length === 0) return;
    let cancelled = false;
    const queries: Array<{ key: string; primary: string; fallback: string }> = [];

    for (const day of finalResp.itinerary.days) {
      for (let idx = 0; idx < day.items.length; idx += 1) {
        const item = day.items[idx];
        const titleKey = item.title.trim().toLowerCase();
        if (item.is_confirmed && stopPhotoLookup.byTitle.has(titleKey)) continue;
        const stopKey = `${day.day_number}-${idx}-${titleKey}`;
        const { primary, fallback } = buildItineraryStopImageQuery(
          item.title,
          item.category,
          item.description,
          req.destination
        );
        queries.push({ key: stopKey, primary, fallback });
      }
    }

    if (queries.length === 0) return;
    Promise.all(
      queries.map(async (q) => {
        const url = await fetchDynamicStopThumbnail(q.primary, q.fallback);
        return [q.key, url] as const;
      })
    ).then((results) => {
      if (cancelled) return;
      const nextMap: Record<string, string> = {};
      for (const [key, url] of results) {
        if (url) nextMap[key] = url;
      }
      if (Object.keys(nextMap).length > 0) {
        setDynamicStopThumbs((prev) => ({ ...prev, ...nextMap }));
      }
    });

    return () => {
      cancelled = true;
    };
  }, [finalResp, req.destination, stopPhotoLookup]);

  const defaultOutboundOption =
    defaultOutboundIdx !== null ? visibleTransportOptions[defaultOutboundIdx] ?? null : null;
  const defaultReturnOption =
    defaultReturnIdx !== null ? visibleTransportOptions[defaultReturnIdx] ?? null : null;
  const selectedOutboundOption =
    selectedOutboundIdx !== null
      ? visibleTransportOptions[selectedOutboundIdx] ?? defaultOutboundOption
      : defaultOutboundOption;
  const selectedReturnOption =
    selectedReturnIdx !== null
      ? visibleTransportOptions[selectedReturnIdx] ?? defaultReturnOption
      : defaultReturnOption;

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
        const isHexTitle = !item.title || /^[0-9a-f]{16,}$/i.test(item.title.trim());
        if (isHexTitle) return;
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
      if (!acc.name || /^[0-9a-f]{16,}$/i.test(acc.name.trim())) return;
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
            imageUrl: acc.image_url,
          });
        }
      }
    });

    finalResp.destination_activities.activities.forEach((act, idx) => {
      if (!act.name || /^[0-9a-f]{16,}$/i.test(act.name.trim())) return;
      if (
        act.coordinates &&
        Number.isFinite(act.coordinates.latitude) &&
        Number.isFinite(act.coordinates.longitude)
      ) {
        const key = `itin:${act.name.toLowerCase()}:${act.coordinates.latitude.toFixed(4)}`;
        if (!seenKeys.has(key)) {
          seenKeys.add(key);
          const cleanActCat =
            act.category && !/^(natural|building)$/i.test(act.category.trim()) ? act.category : null;
          pts.push({
            id: `poi-${idx}-${act.name}`,
            title: act.name,
            subtitle: act.address || cleanActCat || "Discovered Attraction",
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
  const budgetSnapshot = useMemo(() => {
    if (!finalResp) return null;
    return recalculateBudgetForSelection(
      finalResp.budget,
      selectedOutboundOption,
      selectedReturnOption,
      defaultOutboundOption,
      defaultReturnOption,
      req.travelers
    );
  }, [
    finalResp,
    selectedOutboundOption,
    selectedReturnOption,
    defaultOutboundOption,
    defaultReturnOption,
    req.travelers,
  ]);
  const effectiveBudget = budgetSnapshot?.budget ?? finalResp?.budget ?? null;
  const estimatedTotal = effectiveBudget?.total_estimated ?? null;
  const currency = effectiveBudget?.currency ?? req.currency;
  const quotedTotal = effectiveBudget?.quoted_total ?? null;
  const estimatedGuidanceTotal = effectiveBudget?.estimated_guidance_total ?? null;
  const budgetPct =
    estimatedTotal != null && totalBudget != null && totalBudget > 0
      ? Math.min(100, Math.round((estimatedTotal / totalBudget) * 100))
      : 0;
  const fitBadge = budgetFitBadgeMeta(
    effectiveBudget?.within_budget,
    effectiveBudget?.budget_fit_status
  );

  const renderJourneyLegCard = (
    leg: "outbound" | "return",
    selectedOpt: TransportOptionSummary | null,
    optionsList: IndexedTransportOption[],
    selectedGlobalIdx: number | null,
    onSelectGlobalIdx: (idx: number) => void
  ) => {
    const isOutbound = leg === "outbound";
    const fallbackOrig = isOutbound ? req.source : req.destination;
    const fallbackDest = isOutbound ? req.destination : req.source;
    const journeyDateRaw = selectedOpt?.journey_date || (isOutbound ? req.departure_date : req.return_date);
    const formattedDate = formatDateHeader(journeyDateRaw);
    const parsedEndpoints = parseRouteEndpoints(
      selectedOpt?.route,
      fallbackOrig,
      fallbackDest
    );
    const originLabel = formatPlaceWithCode(fallbackOrig, parsedEndpoints.originLabel);
    const destinationLabel = formatPlaceWithCode(fallbackDest, parsedEndpoints.destinationLabel);
    const fareInfo = computeOptionFare(selectedOpt, req.travelers);
    const optCurrency = selectedOpt?.currency || currency;
    const durText = formatDurationCompact(selectedOpt?.duration_minutes);
    const stopsText =
      typeof selectedOpt?.stops === "number"
        ? selectedOpt.stops === 0
          ? "Non-stop"
          : `${selectedOpt.stops} stop${selectedOpt.stops === 1 ? "" : "s"}`
        : null;
    const arcLabel = [durText, stopsText].filter(Boolean).join(" • ") || "Direct / Scheduled";
    const carrierTitle = selectedOpt
      ? [selectedOpt.carrier_or_operator, selectedOpt.service_number].filter(Boolean).join(" ") ||
        selectedOpt.title
      : null;
    const isPickerOpen = switcherLeg === leg;
    const modeName = formatModeLabel(selectedOpt?.mode || req.transport_preference || "flight");

    return (
      <div
        key={leg}
        className={`tm-journey-card ${
          isOutbound ? "tm-journey-card--outbound" : "tm-journey-card--return"
        }`}
        data-testid={`journey-card-${leg}`}
      >
        <div className="tm-journey-card__top">
          <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
            {isOutbound ? transportModeIcon(selectedOpt?.mode || req.transport_preference) : <ArrowLeftRight size={14} />}
            {isOutbound ? "Outbound Journey" : "Return Journey"} • {originLabel} to {destinationLabel}
          </span>
          <div className="tm-journey-card__top-right">
            {formattedDate && <span>{formattedDate}</span>}
            {optionsList.length > 0 && (
              <Button
                type="button"
                variant={isPickerOpen ? "primary" : "outline"}
                size="sm"
                onClick={() => setSwitcherLeg(isPickerOpen ? null : leg)}
              >
                <ArrowLeftRight size={13} />
                {isPickerOpen
                  ? "Close"
                  : optionsList.length > 1
                  ? `Switch ${isOutbound ? "Outbound" : "Return"} (${optionsList.length})`
                  : `View Option`}
              </Button>
            )}
          </div>
        </div>

        {selectedOpt ? (
          <>
            <div className="tm-journey-card__body">
              <div className="tm-journey-endpoint">
                <span className="tm-journey-endpoint__place">{originLabel}</span>
                <span className="tm-journey-endpoint__time tabular-nums">
                  {formatTimeDisplay(selectedOpt.departure_time)}
                </span>
                <span className="tm-journey-endpoint__sub">
                  {selectedOpt.origin_name ||
                    (selectedOpt.departure_timezone ? `TZ: ${selectedOpt.departure_timezone}` : "Scheduled Departure")}
                </span>
              </div>

              <div className="tm-journey-arc">
                <span className="tm-journey-arc__meta">{arcLabel}</span>
                <div className="tm-journey-arc__line" aria-hidden="true">
                  <span className="tm-journey-arc__dot" />
                  <span className="tm-journey-arc__icon">
                    {transportModeIcon(selectedOpt.mode)}
                  </span>
                  <span className="tm-journey-arc__dot" />
                </div>
                <span className="tm-journey-carrier-pill">{carrierTitle}</span>
              </div>

              <div className="tm-journey-endpoint tm-journey-endpoint--right">
                <span className="tm-journey-endpoint__place">{destinationLabel}</span>
                <span className="tm-journey-endpoint__time tabular-nums">
                  {formatTimeDisplay(selectedOpt.arrival_time)}
                </span>
                <span className="tm-journey-endpoint__sub">
                  {selectedOpt.destination_name ||
                    (selectedOpt.arrival_timezone ? `TZ: ${selectedOpt.arrival_timezone}` : "Scheduled Arrival")}
                </span>
              </div>

              <div className="tm-journey-fare-box">
                <div className="tm-journey-fare-row">
                  <span>Per Person Fare</span>
                  <strong className="tabular-nums">
                    {fareInfo.perPerson != null ? formatMoney(fareInfo.perPerson, optCurrency) : "Unavailable"}
                  </strong>
                </div>
                <div className="tm-journey-fare-row tm-journey-fare-row--total">
                  <span>
                    Total Fare ({req.travelers} {req.travelers === 1 ? "Traveler" : "Travelers"})
                  </span>
                  <strong className="tabular-nums">
                    {fareInfo.total != null ? formatMoney(fareInfo.total, optCurrency) : "Unavailable"}
                  </strong>
                </div>
                <div
                  className={`tm-journey-fare-status ${
                    isOutbound ? "tm-journey-fare-status--outbound" : "tm-journey-fare-status--return"
                  }`}
                >
                  <CheckCircle2 size={13} />
                  {isOutbound ? `Selected ${modeName}` : `Selected Return ${modeName}`}
                </div>
                {selectedOpt.external_url && (
                  <a
                    className="tm-ext-link"
                    href={selectedOpt.external_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    style={{ justifyContent: "center", fontSize: "0.75rem" }}
                  >
                    Book externally <ExternalLink size={11} />
                  </a>
                )}
              </div>
            </div>

            <div className="tm-journey-card__footer">
              <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                {(() => {
                  const selTier = availabilityTierForOption(selectedOpt);
                  const selAvailClass = classifyAvailabilityStatus(selectedOpt.availability_status);
                  if (selTier >= 4 || selAvailClass === "unavailable") {
                    return <Badge variant="warning">Fallback Option</Badge>;
                  }
                  return (
                    <Badge variant={isOutbound ? "warning" : "success"}>
                      {selectedGlobalIdx === (isOutbound ? defaultOutboundIdx : defaultReturnIdx)
                        ? isOutbound
                          ? "Best Available Match"
                          : "Best Return Value"
                        : "Custom Selected"}
                    </Badge>
                  );
                })()}
                {selectedOpt.travel_class && <Badge variant="muted">{selectedOpt.travel_class}</Badge>}
                {(selectedOpt.mode.toLowerCase() === "train" || selectedOpt.mode.toLowerCase() === "bus") && (() => {
                  const availMeta = getAvailabilityBadgeMeta(selectedOpt);
                  return <Badge variant={availMeta.variant}>{availMeta.label}</Badge>;
                })()}
              </div>
              <span className="tabular-nums">
                {durText ? `Duration: ${durText}` : "Schedule times from provider"}
                {(selectedOpt.mode.toLowerCase() === "train" || selectedOpt.mode.toLowerCase() === "bus") &&
                selectedOpt.availability_provider
                  ? ` • via ${selectedOpt.availability_provider}`
                  : selectedOpt.mode.toLowerCase() === "flight"
                  ? ` • via ${selectedOpt.provider_id}`
                  : ""}
                {(selectedOpt.mode.toLowerCase() === "train" || selectedOpt.mode.toLowerCase() === "bus") &&
                formatAvailabilityTimestamp(selectedOpt.availability_checked_at)
                  ? ` • Checked ${formatAvailabilityTimestamp(selectedOpt.availability_checked_at)}`
                  : ""}
              </span>
            </div>
          </>
        ) : (
          <div style={{ padding: "18px 20px", fontSize: "0.88rem", color: "#475569" }}>
            {isOutbound
              ? "No priced outbound schedules were returned for this route yet. Open the Transport tab for details."
              : "No separate return leg quotes were returned by providers for this trip yet. Check the Transport tab or update transport via Modify Trip."}
          </div>
        )}

        {isPickerOpen && optionsList.length > 0 && (
          <div className="tm-journey-switcher" data-testid={`switcher-${leg}`}>
            <div style={{ fontSize: "0.8rem", fontWeight: 700, color: "#1e293b" }}>
              Choose {isOutbound ? "Outbound" : "Return"} Option (updates budget automatically)
            </div>
            {optionsList.map(({ option: cand, globalIndex }) => {
              const candFare = computeOptionFare(cand, req.travelers);
              const candCurr = cand.currency || currency;
              const isSelected = globalIndex === selectedGlobalIdx;
              const candDur = formatDurationCompact(cand.duration_minutes);
              const candStops =
                typeof cand.stops === "number"
                  ? cand.stops === 0
                    ? "Non-stop"
                    : `${cand.stops} stop(s)`
                  : null;
              return (
                <div
                  key={`${leg}-${globalIndex}-${cand.title}`}
                  className={`tm-journey-switcher__option ${isSelected ? "is-active" : ""}`}
                >
                  <div>
                    <div style={{ fontWeight: 700, fontSize: "0.88rem", color: "#0f172a" }}>
                      {cand.carrier_or_operator ? `${cand.carrier_or_operator} • ` : ""}
                      {cand.title}
                    </div>
                    <div style={{ fontSize: "0.78rem", color: "#64748b", display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                      <span>
                        {formatModeLabel(cand.mode)}
                        {cand.route ? ` • ${cand.route}` : ""}
                        {cand.travel_class ? ` • ${cand.travel_class}` : ""}
                      </span>
                      {(cand.mode.toLowerCase() === "train" || cand.mode.toLowerCase() === "bus") && (() => {
                        const candAvail = getAvailabilityBadgeMeta(cand);
                        return <Badge variant={candAvail.variant}>{candAvail.label}</Badge>;
                      })()}
                    </div>
                  </div>
                  <div className="tabular-nums" style={{ fontSize: "0.82rem", color: "#334155" }}>
                    <strong>
                      {formatTimeDisplay(cand.departure_time)} → {formatTimeDisplay(cand.arrival_time)}
                    </strong>
                    <div style={{ fontSize: "0.75rem", color: "#64748b" }}>
                      {[candDur, candStops].filter(Boolean).join(" • ") || "Provider schedule"}
                    </div>
                  </div>
                  <div className="tabular-nums" style={{ textAlign: "right" }}>
                    <div style={{ fontWeight: 800, fontSize: "0.92rem", color: "#0f172a" }}>
                      {candFare.total != null ? formatMoney(candFare.total, candCurr) : "Unpriced"}
                    </div>
                    {candFare.perPerson != null && (
                      <div style={{ fontSize: "0.73rem", color: "#64748b" }}>
                        {formatMoney(candFare.perPerson, candCurr)} / person
                      </div>
                    )}
                  </div>
                  <Button
                    type="button"
                    size="sm"
                    variant={isSelected ? "secondary" : "primary"}
                    disabled={isSelected}
                    onClick={() => {
                      onSelectGlobalIdx(globalIndex);
                      setSwitcherLeg(null);
                    }}
                  >
                    {isSelected ? "Selected" : "Switch"}
                  </Button>
                </div>
              );
            })}
          </div>
        )}
      </div>
    );
  };

  return (
    <Card className="tm-result-card tm-result-card--wide">
      {/* Customer Title & Primary Action Bar */}
      <div className="tm-result-header">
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
          <h3 className="tm-route-headline">
            {(() => {
              const outEndpoints = parseRouteEndpoints(
                (selectedOutboundOption ?? outboundOptions[0]?.option)?.route,
                "",
                ""
              );
              return (
                <>
                  <span className="tm-route-headline__origin">
                    {formatPlaceWithCode(req.source, outEndpoints.originLabel)}
                  </span>
                  <span className="tm-route-headline__arrow" aria-hidden="true">
                    <ArrowRight size={15} />
                  </span>
                  <span className="tm-route-headline__dest">
                    {formatPlaceWithCode(req.destination, outEndpoints.destinationLabel)}
                  </span>
                </>
              );
            })()}
          </h3>
          <div className="tm-route-meta-row">
            <span className="tm-route-meta-item tabular-nums">
              <CalendarDays size={14} color="#5B46F6" />
              {req.departure_date}
              {req.return_date ? ` – ${req.return_date}` : ""}
            </span>
            <span>•</span>
            <span className="tm-route-meta-item">
              {planResult.trip_duration_days} day{planResult.trip_duration_days === 1 ? "" : "s"}
            </span>
            <span>•</span>
            <span className="tm-route-meta-item">
              <Users size={14} color="#5B46F6" />
              {req.travelers} traveler{req.travelers === 1 ? "" : "s"}
            </span>
            <span>•</span>
            <span className="tm-route-meta-item">
              <Wallet size={14} color="#5B46F6" />
              {totalBudget != null ? (
                <>
                  Target budget{" "}
                  <strong className="tabular-nums" style={{ color: "#0f172a" }}>
                    {formatMoney(totalBudget, req.currency)}
                  </strong>
                </>
              ) : (
                <strong style={{ color: "#0f172a" }}>No Budget Cap Set</strong>
              )}
            </span>
          </div>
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

      {/* Clean Status Banner (errors only) */}
      {planResult.status === "failed" && (
        <div className="tm-alert tm-alert--error" role="alert">
          <AlertCircle size={18} style={{ flexShrink: 0, marginTop: 2 }} />
          <div>
            <strong>We couldn’t finish building your plan.</strong>{" "}
            {sanitizeCustomerNote(planResult.message) ||
              "Please adjust your travel dates or preferences and try again."}
          </div>
        </div>
      )}

      {/* Non-misleading context-reduction notice (only when backend trimmed optional AI context) */}
      {planResult.status !== "failed" &&
        (() => {
          const contextNotice = extractContextReductionNotice(planResult);
          if (!contextNotice) return null;
          return (
            <div
              className="tm-alert tm-alert--violet"
              role="status"
              data-testid="context-reduction-notice"
              style={{ marginBottom: 14 }}
            >
              <Sparkles size={16} style={{ flexShrink: 0, marginTop: 2 }} />
              <div>
                <strong>AI Context Adjusted:</strong> {contextNotice}
              </div>
            </div>
          );
        })()}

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
              <div className="tm-journey-section-title">Journey &amp; Ticket Overview</div>

              <div className="tm-journey-stack">
                {renderJourneyLegCard(
                  "outbound",
                  selectedOutboundOption,
                  outboundOptions,
                  selectedOutboundIdx,
                  setSelectedOutboundIdx
                )}

                {req.return_date &&
                  renderJourneyLegCard(
                    "return",
                    selectedReturnOption,
                    returnOptions,
                    selectedReturnIdx,
                    setSelectedReturnIdx
                  )}
              </div>

              {/* Overall Journey Summary Bar */}
              {(() => {
                const durs = [
                  selectedOutboundOption?.duration_minutes,
                  selectedReturnOption?.duration_minutes,
                ].filter((d): d is number => typeof d === "number" && Number.isFinite(d) && d > 0);
                const avgDurText =
                  durs.length > 0
                    ? formatDurationCompact(durs.reduce((a, b) => a + b, 0) / durs.length)
                    : null;
                const roundTripFare = budgetSnapshot?.roundTripTotal ?? null;
                const modeLabel = formatModeLabel(
                  selectedOutboundOption?.mode || req.transport_preference || "flight"
                );
                return (
                  <div className="tm-journey-summary-bar" data-testid="overall-journey-summary">
                    <div>
                      <strong style={{ fontSize: "0.98rem", color: "#0f172a" }}>
                        Overall Journey Summary • {formatWindowShort(req.departure_date, req.return_date)} (
                        {planResult.trip_duration_days} Day{planResult.trip_duration_days === 1 ? "" : "s"})
                      </strong>
                      <div style={{ fontSize: "0.82rem", color: "#475569", marginTop: 3 }}>
                        {req.travelers} {req.travelers === 1 ? "Traveler" : "Travelers"} •{" "}
                        {selectedReturnOption ? `Round-trip ${modeLabel}` : `${modeLabel}`} Transport
                        {roundTripFare != null
                          ? ` • Both-side Transport Total: ${formatMoney(roundTripFare, currency)}`
                          : " • Live quotes pending"}
                      </div>
                    </div>

                    <div className="tm-journey-summary-bar__metrics">
                      <div className="tm-journey-mini-kpi">
                        <span className="tm-journey-mini-kpi__label">
                          <CalendarDays size={11} color="#5B46F6" /> Travel Window
                        </span>
                        <span className="tm-journey-mini-kpi__val tabular-nums">
                          {formatWindowShort(req.departure_date, req.return_date)}
                        </span>
                      </div>
                      <div className="tm-journey-mini-kpi">
                        <span className="tm-journey-mini-kpi__label">
                          <Users size={11} color="#5B46F6" /> Party
                        </span>
                        <span className="tm-journey-mini-kpi__val">
                          {req.travelers} Traveler{req.travelers === 1 ? "" : "s"}
                        </span>
                      </div>
                      <div className="tm-journey-mini-kpi">
                        <span className="tm-journey-mini-kpi__label">
                          <Clock size={11} color="#5B46F6" /> Avg. Duration
                        </span>
                        <span className="tm-journey-mini-kpi__val tabular-nums">
                          {avgDurText || `${planResult.trip_duration_days} Days`}
                        </span>
                      </div>
                      <div className="tm-journey-mini-kpi">
                        <span className="tm-journey-mini-kpi__label">
                          <Wallet size={11} color="#5B46F6" /> Total Fare
                        </span>
                        <span className="tm-journey-mini-kpi__val tabular-nums">
                          {roundTripFare != null
                            ? formatMoney(roundTripFare, currency)
                            : estimatedTotal != null
                            ? formatMoney(estimatedTotal, currency)
                            : "Pending"}
                        </span>
                      </div>
                    </div>
                  </div>
                );
              })()}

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
                    {Array.from(new Set(finalResp.trip_summary.highlights)).map((item) => (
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

                <div className="tm-item-card">
                  <div className="tm-item-card__top">
                    <span
                      className="tm-item-card__title"
                      style={{ display: "inline-flex", alignItems: "center", gap: 6 }}
                    >
                      <Wallet size={15} color="#5B46F6" />
                      Budget &amp; Map Quick Check
                    </span>
                    <Badge variant={fitBadge.variant}>{fitBadge.label}</Badge>
                  </div>
                  <div className="tm-item-card__meta tabular-nums">
                    {estimatedTotal != null
                      ? `Estimated Total: ${formatMoney(estimatedTotal, currency)}`
                      : "Pending live price quotes"}
                    {` • ${verifiedStopCount} Verified Pin(s) • ${aiSuggestionCount} AI Pick(s)`}
                  </div>
                  <button
                    type="button"
                    className="tm-ext-link"
                    style={{ background: "none", border: "none", padding: 0, cursor: "pointer" }}
                    onClick={() => setActiveTab("budget")}
                  >
                    Inspect full budget <ArrowRight size={13} />
                  </button>
                </div>
              </div>
            </div>
          )}

          {/* ITINERARY TAB */}
          {activeTab === "itinerary" && (
            <div>
              {finalResp.itinerary.days.length > 0 ? (
                (() => {
                  const days = finalResp.itinerary.days;
                  const activeDayObj =
                    days.find((d) => d.day_number === activeItineraryDay) ?? days[0];

                  const getStopImage = (
                    item: (typeof activeDayObj.items)[number],
                    dayNumber: number,
                    idx: number
                  ): string | null => {
                    const isUsable = (u?: string | null): u is string =>
                      Boolean(u && !hasCachedImageError(u) && !failedStopUrls[u]);
                    const titleKey = item.title.trim().toLowerCase();
                    if (item.is_confirmed) {
                      const existing = stopPhotoLookup.byTitle.get(titleKey);
                      if (isUsable(existing)) return existing;
                      const locKey = item.location_name?.trim().toLowerCase();
                      const locImg = locKey ? stopPhotoLookup.byTitle.get(locKey) : undefined;
                      if (isUsable(locImg)) return locImg;
                    }
                    const dyn = dynamicStopThumbs[`${dayNumber}-${idx}-${titleKey}`];
                    return isUsable(dyn) ? dyn : null;
                  };

                  return (
                    <div className="tm-itin-workspace" data-testid="itinerary-workspace">
                      {/* Left Sticky Sidebar: Day Navigator */}
                      <aside className="tm-itin-sidebar">
                        <div className="tm-itin-nav-panel">
                          <div className="tm-itin-nav-title">Day Navigator</div>
                          <div className="tm-itin-nav-list">
                            {days.map((day) => {
                              const isActiveDay = day.day_number === activeDayObj.day_number;
                              const shortDate = formatDayShortLabel(day.date, false);
                              const dayThumbUrl =
                                day.items
                                  .map((it, idx) => getStopImage(it, day.day_number, idx))
                                  .find((u) => Boolean(u)) ?? null;
                              return (
                                <button
                                  key={day.day_number}
                                  type="button"
                                  className={`tm-itin-nav-item ${isActiveDay ? "is-active" : ""}`}
                                  onClick={() => {
                                    setActiveItineraryDay(day.day_number);
                                    if (typeof document !== "undefined") {
                                      document
                                        .getElementById(`itinerary-day-${day.day_number}`)
                                        ?.scrollIntoView({ behavior: "smooth", block: "nearest" });
                                    }
                                  }}
                                >
                                  <div className="tm-itin-nav-thumb">
                                    {dayThumbUrl ? (
                                      <img
                                        src={dayThumbUrl}
                                        alt={`Day ${day.day_number}`}
                                        loading="lazy"
                                        onError={() => recordImageLoadStatus(dayThumbUrl, false)}
                                      />
                                    ) : (
                                      <span>D{day.day_number}</span>
                                    )}
                                  </div>
                                  <div className="tm-itin-nav-meta">
                                    <div className="tm-itin-nav-day">
                                      Day {day.day_number}
                                      {shortDate ? ` • ${shortDate}` : ""}
                                    </div>
                                    <div className="tm-itin-nav-sub">{day.title}</div>
                                    <div className="tm-itin-nav-count">
                                      {day.items.length} stop{day.items.length === 1 ? "" : "s"}
                                    </div>
                                  </div>
                                </button>
                              );
                            })}
                          </div>
                        </div>
                      </aside>

                      {/* Right Column: Editorial Day Timeline Cards */}
                      <div className="tm-itin-days-col">
                        {days.map((day) => {
                          const dayDateText = formatDayShortLabel(day.date, true) || day.date;
                          const dayTotalKm = day.items.reduce(
                            (acc, it) =>
                              acc +
                              (typeof it.travel_distance_meters === "number" &&
                              Number.isFinite(it.travel_distance_meters)
                                ? it.travel_distance_meters / 1000
                                : 0),
                            0
                          );
                          return (
                            <section
                              key={day.day_number}
                              id={`itinerary-day-${day.day_number}`}
                              className="tm-itin-day-card"
                            >
                              <div className="tm-itin-day-card__head">
                                <div>
                                  <span className="tm-itin-day-card__title">
                                    Day {day.day_number}: {day.title}
                                  </span>
                                  {dayDateText && (
                                    <span className="tm-itin-day-card__date">• {dayDateText}</span>
                                  )}
                                </div>
                                <div className="tm-itin-day-card__badges">
                                  {day.weather_summary && (
                                    <Badge variant="muted">
                                      <Sun size={12} style={{ marginRight: 4 }} />
                                      {day.weather_summary}
                                    </Badge>
                                  )}
                                  {day.accommodation_base && (
                                    <Badge variant="violet">Base: {day.accommodation_base}</Badge>
                                  )}
                                  <span className="tabular-nums">
                                    {day.items.length} Stop{day.items.length === 1 ? "" : "s"}
                                    {dayTotalKm > 0 ? ` • ${dayTotalKm.toFixed(1)} km total` : ""}
                                  </span>
                                </div>
                              </div>

                              <div className="tm-itin-timeline">
                                {day.items.map((item, idx) => {
                                  const isVerified = Boolean(item.is_confirmed && item.source_place_id);
                                  const stopImg = getStopImage(item, day.day_number, idx);
                                  const thumbKind =
                                    item.category === "meal"
                                      ? "tm-itin-thumb--meal"
                                      : item.category === "free_time"
                                      ? "tm-itin-thumb--free"
                                      : "tm-itin-thumb--attraction";
                                  return (
                                    <div
                                      key={`${day.day_number}-${idx}-${item.title}`}
                                      className="tm-itin-row"
                                    >
                                      <span className="tm-itin-node" aria-hidden="true" />
                                      <div className="tm-itin-stop">
                                        <div className={`tm-itin-thumb ${stopImg ? "" : thumbKind}`}>
                                          {stopImg ? (
                                            <img
                                              src={stopImg}
                                              alt={item.title}
                                              loading="lazy"
                                              onError={() => {
                                                recordImageLoadStatus(stopImg, false);
                                                setFailedStopUrls((prev) => ({ ...prev, [stopImg]: true }));
                                              }}
                                            />
                                          ) : item.category === "meal" ? (
                                            <Utensils size={24} />
                                          ) : item.category === "free_time" ? (
                                            <Sparkles size={24} />
                                          ) : (
                                            <Landmark size={24} />
                                          )}
                                        </div>

                                        <div>
                                          <div className="tm-itin-stop__time tabular-nums">
                                            {item.start_time} – {item.end_time}
                                            {item.location_name ? ` • ${item.location_name}` : ""}
                                          </div>
                                          <div className="tm-itin-stop__title">{item.title}</div>
                                          <div className="tm-itin-stop__desc">{item.description}</div>
                                          {(item.location_name ||
                                            item.travel_distance_meters != null ||
                                            item.data_source_note) && (
                                            <div className="tm-itin-stop__meta">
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
                                              {item.data_source_note && <span>• {item.data_source_note}</span>}
                                            </div>
                                          )}
                                        </div>

                                        <div className="tm-itin-stop__badge">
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
                                      </div>
                                    </div>
                                  );
                                })}
                              </div>

                              {day.notes && <div className="tm-itin-day-card__foot">{day.notes}</div>}
                            </section>
                          );
                        })}
                      </div>
                    </div>
                  );
                })()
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
                <div
                  className={`tm-transport-split ${
                    outboundOptions.length > 0 && returnOptions.length > 0
                      ? "is-two-col"
                      : "is-single-col"
                  }`}
                >
                  {(
                    [
                      {
                        leg: "outbound" as const,
                        heading: `Outbound Options (${formatPlaceWithCode(req.source, parseRouteEndpoints((selectedOutboundOption ?? outboundOptions[0]?.option)?.route, "", "").originLabel)} → ${formatPlaceWithCode(req.destination, parseRouteEndpoints((selectedOutboundOption ?? outboundOptions[0]?.option)?.route, "", "").destinationLabel)})`,
                        items: outboundOptions,
                        selectedIdx: selectedOutboundIdx,
                        onPick: setSelectedOutboundIdx,
                      },
                      {
                        leg: "return" as const,
                        heading: `Return Options (${formatPlaceWithCode(req.destination, parseRouteEndpoints((selectedOutboundOption ?? outboundOptions[0]?.option)?.route, "", "").destinationLabel)} → ${formatPlaceWithCode(req.source, parseRouteEndpoints((selectedOutboundOption ?? outboundOptions[0]?.option)?.route, "", "").originLabel)})`,
                        items: returnOptions,
                        selectedIdx: selectedReturnIdx,
                        onPick: setSelectedReturnIdx,
                      },
                    ] as const
                  )
                    .filter((group) => group.items.length > 0)
                    .map((group) => (
                      <div key={group.leg} className="tm-transport-leg-col">
                        <div className="tm-section__header">
                          <h4 className="tm-section__title">
                            {group.leg === "outbound" ? (
                              transportModeIcon(req.transport_preference || "flight")
                            ) : (
                              <ArrowLeftRight size={15} color="#0284c7" />
                            )}
                            {group.heading}
                          </h4>
                          <Badge variant="muted">{group.items.length} option(s)</Badge>
                        </div>
                        <div className="tm-transport-leg-list">
                          {group.items.map(({ option: opt, globalIndex }) => {
                            const fareInfo = computeOptionFare(opt, req.travelers);
                            const kind = dataKindBadge(opt.data_kind, fareInfo.total != null);
                            const durationLabel = formatDurationMinutes(opt.duration_minutes);
                            const optCurrency = opt.currency || currency;
                            const isSelected = globalIndex === group.selectedIdx;
                            const stopsLabel =
                              typeof opt.stops === "number"
                                ? opt.stops === 0
                                  ? "Nonstop"
                                  : `${opt.stops} stop${opt.stops === 1 ? "" : "s"}`
                                : null;
                            return (
                              <div
                                key={`${group.leg}-${opt.mode}-${opt.title}-${globalIndex}`}
                                className="tm-item-card"
                                style={
                                  isSelected
                                    ? {
                                        borderColor: "#5B46F6",
                                        boxShadow: "0 0 0 2px rgba(91, 70, 246, 0.14)",
                                      }
                                    : undefined
                                }
                              >
                                <div className="tm-item-card__top">
                                  <span
                                    className="tm-item-card__title"
                                    style={{ display: "inline-flex", alignItems: "center", gap: 6 }}
                                  >
                                    {transportModeIcon(opt.mode)}
                                    {opt.title}
                                  </span>
                                  <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                                    {isSelected && (
                                      <Badge variant="success">
                                        {group.leg === "outbound" ? "Selected Outbound" : "Selected Return"}
                                      </Badge>
                                    )}
                                    <Badge variant={kind.variant}>{kind.label}</Badge>
                                  </div>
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
                                      <span
                                        style={{
                                          display: "inline-flex",
                                          alignItems: "center",
                                          gap: 3,
                                          marginLeft: 8,
                                        }}
                                      >
                                        <Clock size={12} /> {durationLabel}
                                      </span>
                                    )}
                                  </div>
                                )}

                                <div
                                  className="tm-item-card__meta tabular-nums"
                                  style={{ fontWeight: 700, color: "#111827" }}
                                >
                                  {fareInfo.total != null
                                    ? `${formatMoney(fareInfo.total, optCurrency)} total`
                                    : opt.mode === "flight"
                                    ? "Schedule only - price not available"
                                    : "Live pricing unavailable"}
                                  {fareInfo.perPerson != null
                                    ? ` (${formatMoney(fareInfo.perPerson, optCurrency)} / person)`
                                    : ""}
                                </div>

                                {(opt.mode.toLowerCase() === "train" || opt.mode.toLowerCase() === "bus") && (() => {
                                  const availMeta = getAvailabilityBadgeMeta(opt);
                                  const checkedTime = formatAvailabilityTimestamp(opt.availability_checked_at);
                                  return (
                                    <div
                                      className="tm-transport-avail-strip"
                                      data-testid={`transport-availability-${opt.mode.toLowerCase()}`}
                                    >
                                      <div className="tm-transport-avail-strip__left">
                                        <Badge variant={availMeta.variant}>{availMeta.label}</Badge>
                                        {typeof opt.available_seats === "number" &&
                                          typeof opt.total_seats === "number" &&
                                          opt.total_seats >= opt.available_seats && (
                                            <span className="tm-transport-avail-strip__meta">
                                              {opt.total_seats - opt.available_seats} booked/reserved
                                            </span>
                                          )}
                                        {opt.mode.toLowerCase() === "train" && opt.travel_class && (
                                          <span className="tm-transport-avail-strip__meta">
                                            Class {opt.travel_class}
                                          </span>
                                        )}
                                      </div>
                                      <div className="tm-transport-avail-strip__meta">
                                        {opt.availability_provider && (
                                          <span>via {opt.availability_provider}</span>
                                        )}
                                        {checkedTime && <span>• Checked {checkedTime}</span>}
                                      </div>
                                    </div>
                                  );
                                })()}

                                <div
                                  style={{
                                    display: "flex",
                                    alignItems: "center",
                                    justifyContent: "space-between",
                                    gap: 8,
                                    flexWrap: "wrap",
                                    marginTop: 4,
                                  }}
                                >
                                  <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                                    <Button
                                      type="button"
                                      size="sm"
                                      variant={isSelected ? "secondary" : "primary"}
                                      disabled={isSelected}
                                      onClick={() => group.onPick(globalIndex)}
                                    >
                                      {isSelected
                                        ? `Active ${group.leg === "outbound" ? "Outbound" : "Return"}`
                                        : `Select as ${group.leg === "outbound" ? "Outbound" : "Return"}`}
                                    </Button>
                                  </div>

                                  {opt.external_url && (
                                    <a
                                      className="tm-ext-link"
                                      href={opt.external_url}
                                      target="_blank"
                                      rel="noopener noreferrer"
                                    >
                                      Verify availability &amp; book <ExternalLink size={12} />
                                    </a>
                                  )}
                                </div>
                              </div>
                            );
                          })}
                        </div>
                      </div>
                    ))}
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
          {activeTab === "stays" && (() => {
            const validHotels = finalResp.hotels.accommodations.filter(
              (h) => h.name && !/^[0-9a-f]{20,}$/i.test(h.name.trim())
            );
            const validAttractions = finalResp.destination_activities.activities.filter(
              (act) => act.name && !/^[0-9a-f]{20,}$/i.test(act.name.trim())
            );
            const q = staySearchQuery.trim().toLowerCase();
            const isApartmentStay = (h: typeof validHotels[number]) =>
              /apartment|suite|home|villa|hostel|guest/i.test(`${h.category || ""} ${h.name}`);
            const countLuxury = validHotels.filter((h) => (h.stars ?? 0) >= 5).length;
            const countPremium = validHotels.filter((h) => h.stars === 4).length;
            const countApartments = validHotels.filter((h) => isApartmentStay(h)).length;
            const countBudget = validHotels.filter(
              (h) => !isApartmentStay(h) && (h.stars ?? 0) < 4
            ).length;
            const availableAmenities = Array.from(
              new Set(
                validHotels
                  .flatMap((h) => h.amenities || [])
                  .map((a) => a.trim())
                  .filter(Boolean)
              )
            ).slice(0, 12);
            const dateDiffNights = req.return_date && req.departure_date
              ? Math.round(
                  (new Date(req.return_date).getTime() - new Date(req.departure_date).getTime()) /
                    86_400_000
                )
              : 0;
            const stayNights = Math.max(
              1,
              Number.isFinite(dateDiffNights) && dateDiffNights > 0
                ? dateDiffNights
                : Math.max(1, (finalResp.itinerary.days.length || 2) - 1)
            );

            const filteredHotels = validHotels
              .filter((h) => {
                if (stayCategoryChip === "places") return false;
                if (stayCategoryChip === "luxury" && (h.stars ?? 0) < 5) return false;
                if (stayCategoryChip === "premium" && h.stars !== 4) return false;
                if (stayCategoryChip === "apartments" && !isApartmentStay(h)) return false;
                if (stayCategoryChip === "budget" && (isApartmentStay(h) || (h.stars ?? 0) >= 4)) return false;
                if (stayMinRating > 0 && (h.rating ?? 0) < stayMinRating) return false;
                if (stayPriceBand !== "all") {
                  const p = h.price_per_night;
                  if (p == null) return false;
                  if (stayPriceBand === "under_3000" && p >= 3000) return false;
                  if (stayPriceBand === "3000_9000" && (p < 3000 || p > 9000)) return false;
                  if (stayPriceBand === "over_9000" && p <= 9000) return false;
                }
                if (stayAmenityFilter !== "all") {
                  const amList = (h.amenities || []).map((a) => a.toLowerCase());
                  if (!amList.some((a) => a.includes(stayAmenityFilter.toLowerCase()))) return false;
                }
                if (q) {
                  const hay = `${h.name} ${h.address || ""} ${h.category || ""} ${(h.amenities || []).join(" ")}`.toLowerCase();
                  if (!hay.includes(q)) return false;
                }
                return true;
              })
              .sort((a, b) => {
                if (staySortBy === "price_asc") {
                  const pa = a.price_per_night ?? a.total_price ?? Number.POSITIVE_INFINITY;
                  const pb = b.price_per_night ?? b.total_price ?? Number.POSITIVE_INFINITY;
                  return pa - pb;
                }
                if (staySortBy === "price_desc") {
                  const pa = a.price_per_night ?? a.total_price ?? -1;
                  const pb = b.price_per_night ?? b.total_price ?? -1;
                  return pb - pa;
                }
                if (staySortBy === "rating_desc") {
                  return (b.rating ?? -1) - (a.rating ?? -1);
                }
                const da = a.distance_meters ?? Number.POSITIVE_INFINITY;
                const db = b.distance_meters ?? Number.POSITIVE_INFINITY;
                return da - db;
              });

            const filteredAttractions = validAttractions.filter((act) => {
              if (!q) return true;
              const hay = `${act.name} ${act.address || ""} ${act.category || ""}`.toLowerCase();
              return hay.includes(q);
            });

            const pillStyle = (active: boolean): React.CSSProperties => ({
              display: "inline-flex",
              alignItems: "center",
              gap: 6,
              padding: "8px 15px",
              borderRadius: 999,
              border: `1px solid ${active ? "#5B46F6" : "#CBD5E1"}`,
              background: active ? "#5B46F6" : "#FFFFFF",
              color: active ? "#FFFFFF" : "#334155",
              fontSize: 13,
              fontWeight: 600,
              lineHeight: 1.25,
              cursor: "pointer",
              whiteSpace: "nowrap",
              boxShadow: active ? "0 2px 8px rgba(91, 70, 246, 0.25)" : "none",
            });

            return (
            <div style={{ display: "flex", flexDirection: "column", gap: 20 }}>
              {/* Search & Filter Toolbar */}
              <div className="tm-stays-toolbar">
                <div className="tm-stays-search-row">
                  <div className="tm-stays-search-box">
                    <Search size={16} color="#64748b" />
                    <input
                      type="text"
                      value={staySearchQuery}
                      onChange={(e) => setStaySearchQuery(e.target.value)}
                      placeholder={`Search hotels, resorts, guesthouses or sights near ${req.destination}...`}
                      aria-label="Search stays and places"
                    />
                  </div>
                  <div className="tm-map-filter-pills" style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <button
                      type="button"
                      className={`tm-pill-btn ${stayCategoryChip === "all" ? "is-active" : ""}`}
                      style={pillStyle(stayCategoryChip === "all")}
                      onClick={() => setStayCategoryChip("all")}
                    >
                      All Stays ({validHotels.length})
                    </button>
                    <button
                      type="button"
                      className={`tm-pill-btn ${stayCategoryChip === "luxury" ? "is-active" : ""}`}
                      style={pillStyle(stayCategoryChip === "luxury")}
                      onClick={() => setStayCategoryChip("luxury")}
                    >
                      5-Star &amp; Luxury ({countLuxury})
                    </button>
                    <button
                      type="button"
                      className={`tm-pill-btn ${stayCategoryChip === "premium" ? "is-active" : ""}`}
                      style={pillStyle(stayCategoryChip === "premium")}
                      onClick={() => setStayCategoryChip("premium")}
                    >
                      Premium 4-Star ({countPremium})
                    </button>
                    <button
                      type="button"
                      className={`tm-pill-btn ${stayCategoryChip === "budget" ? "is-active" : ""}`}
                      style={pillStyle(stayCategoryChip === "budget")}
                      onClick={() => setStayCategoryChip("budget")}
                    >
                      Budget Friendly ({countBudget})
                    </button>
                    <button
                      type="button"
                      className={`tm-pill-btn ${stayCategoryChip === "apartments" ? "is-active" : ""}`}
                      style={pillStyle(stayCategoryChip === "apartments")}
                      onClick={() => setStayCategoryChip("apartments")}
                    >
                      Serviced Apartments ({countApartments})
                    </button>
                    <button
                      type="button"
                      className={`tm-pill-btn ${stayCategoryChip === "places" ? "is-active" : ""}`}
                      style={pillStyle(stayCategoryChip === "places")}
                      onClick={() => setStayCategoryChip("places")}
                    >
                      Places &amp; Sights ({validAttractions.length})
                    </button>
                  </div>
                </div>

                <div className="tm-stays-filter-row">
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <label className="tm-stays-select">
                      Price:
                      <select
                        value={stayPriceBand}
                        onChange={(e) => setStayPriceBand(e.target.value as typeof stayPriceBand)}
                        aria-label="Filter by price range"
                      >
                        <option value="all">Any</option>
                        <option value="under_3000">Under ₹3,000</option>
                        <option value="3000_9000">₹3,000 – ₹9,000</option>
                        <option value="over_9000">₹9,000+</option>
                      </select>
                    </label>
                    <label className="tm-stays-select">
                      Rating:
                      <select
                        value={stayMinRating}
                        onChange={(e) => setStayMinRating(Number(e.target.value))}
                        aria-label="Filter by minimum rating"
                      >
                        <option value={0}>Any</option>
                        <option value={4}>4.0+ ★</option>
                        <option value={4.5}>4.5+ ★</option>
                      </select>
                    </label>
                    <label className="tm-stays-select">
                      Amenities:
                      <select
                        value={stayAmenityFilter}
                        onChange={(e) => setStayAmenityFilter(e.target.value)}
                        aria-label="Filter by amenity"
                      >
                        <option value="all">All</option>
                        {availableAmenities.map((am) => (
                          <option key={am} value={am}>
                            {am}
                          </option>
                        ))}
                      </select>
                    </label>
                  </div>

                  <label className="tm-stays-select">
                    Sort by:
                    <select
                      value={staySortBy}
                      onChange={(e) => setStaySortBy(e.target.value as typeof staySortBy)}
                      aria-label="Sort stays"
                    >
                      <option value="price_asc">Price: Low to High</option>
                      <option value="price_desc">Price: High to Low</option>
                      <option value="rating_desc">Rating: High to Low</option>
                      <option value="distance_asc">Distance: Nearest</option>
                    </select>
                  </label>
                </div>
              </div>

              {stayCategoryChip !== "places" && (req.include_hotel_recommendations || validHotels.length > 0) && (
                <div>
                  <div className="tm-section__header">
                    <h4 className="tm-section__title">
                      <BedDouble size={16} color="#5B46F6" />
                      Recommended Stays ({filteredHotels.length})
                    </h4>
                    <Badge variant="muted">
                      {finalResp.hotels.supports_live_pricing
                        ? "Live Rates Available"
                        : "Geoapify Discovery Only • Price Unavailable"}
                    </Badge>
                  </div>
                  {filteredHotels.length > 0 ? (
                    <div className="tm-stay-list">
                      {filteredHotels.map((hotel, idx) => {
                        const distLabel = formatDistanceMeters(hotel.distance_meters);
                        const cleanCat =
                          hotel.category && !/^(natural|building)$/i.test(hotel.category.trim())
                            ? hotel.category
                            : null;
                        const hotelCurr = hotel.currency || currency;
                        const mapsHref =
                          hotel.coordinates &&
                          Number.isFinite(hotel.coordinates.latitude) &&
                          Number.isFinite(hotel.coordinates.longitude)
                            ? `https://www.google.com/maps?q=${hotel.coordinates.latitude},${hotel.coordinates.longitude}`
                            : null;
                        const stayKey = `${hotel.name}-${hotel.provider_id}-${idx}`;
                        const isSelected = selectedStayKey === stayKey;
                        const imgFailed = hotel.image_url ? Boolean(failedStopUrls[hotel.image_url]) : true;
                        const showPhoto = Boolean(hotel.image_url) && !imgFailed;

                        const highlightLabel =
                          hotel.stars === 5
                            ? idx === 0
                              ? "Top Match • 5-Star Luxury"
                              : "5-Star Luxury"
                            : hotel.stars === 4
                            ? "Best Value • 4-Star Premium"
                            : hotel.stars === 3
                            ? "Budget Favorite • 3-Star Smart"
                            : (hotel.rating ?? 0) >= 4.5
                            ? "Highly Rated Stay"
                            : hotel.price_per_night != null
                            ? "Verified Rate"
                            : "Discovery Listing";

                        return (
                          <div
                            key={stayKey}
                            className={`tm-stay-row-card ${isSelected ? "is-selected" : ""}`}
                          >
                            <div className="tm-stay-row-card__photo">
                              {showPhoto ? (
                                <img
                                  src={hotel.image_url as string}
                                  alt={hotel.name}
                                  loading="lazy"
                                  onError={() =>
                                    setFailedStopUrls((prev) => ({
                                      ...prev,
                                      [hotel.image_url as string]: true,
                                    }))
                                  }
                                />
                              ) : (
                                <div className="tm-stay-row-card__photo-fallback">
                                  <BedDouble size={28} />
                                </div>
                              )}
                            </div>

                            <div className="tm-stay-row-card__body">
                              <div className="tm-item-card__badges">
                                <span className="tm-stay-highlight-pill">
                                  <Sparkles size={11} />
                                  {highlightLabel}
                                </span>
                              </div>

                              <h5 className="tm-stay-row-card__title">{hotel.name}</h5>

                              <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", fontSize: 13 }}>
                                {typeof hotel.rating === "number" && (
                                  <span style={{ display: "inline-flex", alignItems: "center", gap: 4, fontWeight: 700, color: "#0f172a" }}>
                                    <Star size={13} fill="#f59e0b" color="#f59e0b" />
                                    {hotel.rating.toFixed(1)}
                                    {typeof hotel.reviews === "number" && (
                                      <span style={{ fontWeight: 500, color: "#64748b" }}>
                                        ({hotel.reviews.toLocaleString("en-IN")} reviews)
                                      </span>
                                    )}
                                  </span>
                                )}
                                {(typeof hotel.stars === "number" || cleanCat) && (
                                  <span style={{ color: "#475569" }}>
                                    {typeof hotel.rating === "number" ? "• " : ""}
                                    {typeof hotel.stars === "number" ? `${hotel.stars}-Star ` : ""}
                                    {cleanCat || "Hotel"}
                                  </span>
                                )}
                              </div>

                              <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", fontSize: 12.5, color: "#475569" }}>
                                {distLabel && (
                                  <span style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                                    <MapPin size={13} color="#5B46F6" />
                                    {distLabel}
                                  </span>
                                )}
                                {hotel.address && (
                                  <span>{distLabel ? "• " : ""}{hotel.address}</span>
                                )}
                                {hotel.phone && (
                                  <span style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                                    • <Phone size={12} /> {hotel.phone}
                                  </span>
                                )}
                                {mapsHref && (
                                  <a
                                    className="tm-ext-link"
                                    style={{ fontSize: 12 }}
                                    href={mapsHref}
                                    target="_blank"
                                    rel="noopener noreferrer"
                                  >
                                    Open in Maps <ExternalLink size={11} />
                                  </a>
                                )}
                              </div>

                              {hotel.amenities && hotel.amenities.length > 0 && (
                                <div className="tm-item-card__badges" style={{ marginTop: 2 }}>
                                  {hotel.amenities.slice(0, 6).map((am) => (
                                    <span key={am} className="tm-amenity-chip">
                                      {am}
                                    </span>
                                  ))}
                                </div>
                              )}
                            </div>

                            <div className="tm-stay-row-card__aside">
                              <div className="tm-stay-price-stack">
                                <div className="tm-stay-price-main tabular-nums">
                                  {hotel.price_per_night != null ? (
                                    <span style={{ fontSize: 18, fontWeight: 800, color: "#0f172a" }}>
                                      {formatMoney(hotel.price_per_night, hotelCurr)} / night
                                    </span>
                                  ) : hotel.total_price != null ? (
                                    <span style={{ fontSize: 18, fontWeight: 800, color: "#0f172a" }}>
                                      {formatMoney(hotel.total_price, hotelCurr)} total
                                    </span>
                                  ) : (
                                    <span style={{ fontSize: 14, fontWeight: 700, color: "#64748b" }}>
                                      Price unavailable
                                    </span>
                                  )}
                                </div>

                                {hotel.price_per_night != null && hotel.total_price != null && (
                                  <div style={{ fontSize: 12, color: "#64748b" }} className="tabular-nums">
                                    {formatMoney(hotel.total_price, hotelCurr)} total ({stayNights} nights)
                                  </div>
                                )}

                                <div style={{ fontSize: 11, color: "#64748b" }}>
                                  {hotel.is_bookable
                                    ? `Live rate via ${hotel.provider_id}`
                                    : `Discovery via ${hotel.provider_id}`}
                                </div>
                              </div>

                              <div className="tm-stay-actions-stack">
                                {(hotel.website || mapsHref) && (
                                  <a
                                    className="tm-btn tm-btn--outline"
                                    style={{ justifyContent: "center", textDecoration: "none", fontSize: 13, padding: "8px 12px" }}
                                    href={(hotel.website || mapsHref) as string}
                                    target="_blank"
                                    rel="noopener noreferrer"
                                  >
                                    View Details
                                  </a>
                                )}
                                <button
                                  type="button"
                                  className={isSelected ? "tm-btn tm-btn--outline" : "tm-btn tm-btn--primary"}
                                  style={{ justifyContent: "center", fontSize: 13, padding: "8px 12px" }}
                                  onClick={() => setSelectedStayKey(isSelected ? null : stayKey)}
                                >
                                  {isSelected ? "Selected ✓" : "Add to Trip"}
                                </button>
                              </div>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  ) : (
                    <p className="tm-note-text">
                      {validHotels.length > 0
                        ? "No stays match your active search or rating filter."
                        : finalResp.hotels.notes[0] ||
                          "No stay properties matched this search across configured hotel providers."}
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
                    {filteredAttractions.length} place(s)
                  </Badge>
                </div>
                {filteredAttractions.length > 0 ? (
                  <div className="tm-item-grid">
                    {filteredAttractions.map((act, idx) => {
                      const kind = dataKindBadge(act.data_kind);
                      const distLabel = formatDistanceMeters(act.distance_meters);
                      const cleanActCat =
                        act.category && !/^(natural|building)$/i.test(act.category.trim())
                          ? act.category
                          : null;
                      const actMapsHref =
                        act.coordinates &&
                        Number.isFinite(act.coordinates.latitude) &&
                        Number.isFinite(act.coordinates.longitude)
                          ? `https://www.google.com/maps?q=${act.coordinates.latitude},${act.coordinates.longitude}`
                          : null;
                      return (
                        <div key={`${act.name}-${idx}`} className="tm-item-card">
                          <VerifiedPlaceMedia imageUrl={act.image_url} title={act.name} />
                          <div className="tm-item-card__top">
                            <span className="tm-item-card__title">{act.name}</span>
                            <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                              <Badge variant="muted">{act.provider_id}</Badge>
                              <Badge variant={kind.variant}>{kind.label}</Badge>
                            </div>
                          </div>
                          <div className="tm-item-card__badges">
                            {cleanActCat && <Badge variant="muted">{cleanActCat}</Badge>}
                            {distLabel && <Badge variant="muted">{distLabel}</Badge>}
                          </div>
                          {act.address && <div className="tm-item-card__meta">{act.address}</div>}
                          {act.opening_hours && (
                            <div className="tm-item-card__meta">Hours: {act.opening_hours}</div>
                          )}
                          <div style={{ display: "flex", gap: 12, flexWrap: "wrap", alignItems: "center" }}>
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
                            {actMapsHref && (
                              <a
                                className="tm-ext-link"
                                href={actMapsHref}
                                target="_blank"
                                rel="noopener noreferrer"
                              >
                                Open in Maps <ExternalLink size={12} />
                              </a>
                            )}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                ) : (
                  <p className="tm-note-text">
                    {validAttractions.length > 0
                      ? "No attractions match your search query."
                      : "No verified destination attractions were returned; general AI suggestions are shown in the Itinerary tab."}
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
            );
          })()}

          {/* BUDGET TAB */}
          {activeTab === "budget" && effectiveBudget && (
            <div>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 8, marginBottom: 14 }}>
                <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                  <Badge variant={fitBadge.variant}>{fitBadge.label}</Badge>
                  {budgetSnapshot?.transportChanged && (
                    <Badge variant="violet">Recalculated for Selected Transport</Badge>
                  )}
                </div>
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
                    {effectiveBudget.per_person_estimated != null
                      ? formatMoney(effectiveBudget.per_person_estimated, currency)
                      : "Unavailable"}
                  </span>
                </div>
                <div className="tm-summary-kpi">
                  <span className="tm-summary-kpi__label">Remaining Margin</span>
                  <span className="tm-summary-kpi__value tabular-nums">
                    {effectiveBudget.budget_delta != null
                      ? formatMoney(effectiveBudget.budget_delta, currency)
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

              {effectiveBudget.llm_guidance && (
                <div className="tm-alert tm-alert--violet" style={{ marginBottom: 16 }}>
                  <Sparkles size={16} style={{ flexShrink: 0, marginTop: 2 }} />
                  <div>
                    <strong>AI Budget Planning Guidance:</strong> {effectiveBudget.llm_guidance}
                  </div>
                </div>
              )}

              {effectiveBudget.categories.length > 0 && (
                <div className="tm-item-grid">
                  {effectiveBudget.categories.map((cat) => {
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
