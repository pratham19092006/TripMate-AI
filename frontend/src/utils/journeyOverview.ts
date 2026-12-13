import type {
  BudgetCategoryItem,
  BudgetSectionSummary,
  TransportOptionSummary,
} from "../types/trip";

export interface IndexedTransportOption {
  option: TransportOptionSummary;
  globalIndex: number;
}

export interface OptionFareBreakdown {
  perPerson: number | null;
  total: number | null;
}

export interface RecalculatedBudgetResult {
  budget: BudgetSectionSummary;
  outboundTotal: number | null;
  returnTotal: number | null;
  roundTripTotal: number | null;
  transportChanged: boolean;
}

export type AvailabilityClass = "available" | "rac" | "unknown" | "waitlist" | "unavailable";

const UNAVAILABLE_AVAIL_RE =
  /(?:\bnot[\s_-]*available\b|\bunavailable\b|\bno[\s_-]*seats?\b|\bno[\s_-]*room\b|\bsold[\s_-]*out\b|\bregret\b|\bcancelled\b|\bcanceled\b|\bdeparted\b|\bnot[\s_-]*running\b|\bclosed\b|\bfull\b|\bn\/?a\b|\b0\s*seats?\b)/i;
const WAITLIST_AVAIL_RE = /\b(?:gnwl|rlwl|pqwl|tqwl|ckwl|wl|waitlist(?:ed)?)(?:[\s/_-]*\d+)?\b/i;
const RAC_AVAIL_RE = /\brac(?:[\s/_-]*\d+)?\b/i;
const AVAILABLE_WORD_RE = /\b(?:available|avl|curr(?:ent)?[\s_-]*avbl|cnf|confirmed|confirm|open|in[\s_-]*stock)\b/i;
const POSITIVE_SEATS_RE = /\b([1-9]\d*)\s*seat(?:s|\(s\))?\b/i;

export function normalizePositivePrice(rawPrice: unknown): number | null {
  if (rawPrice === null || rawPrice === undefined || typeof rawPrice === "boolean") return null;
  const parsed = typeof rawPrice === "number" ? rawPrice : typeof rawPrice === "string" ? Number(rawPrice.trim()) : NaN;
  if (!Number.isFinite(parsed) || parsed <= 0) return null;
  return parsed;
}

export function classifyAvailabilityStatus(status?: string | null): AvailabilityClass {
  const text = (status ?? "").trim();
  if (!text) return "unknown";
  if (UNAVAILABLE_AVAIL_RE.test(text)) return "unavailable";
  if (RAC_AVAIL_RE.test(text)) return "rac";
  if (WAITLIST_AVAIL_RE.test(text)) return "waitlist";
  if (AVAILABLE_WORD_RE.test(text) || POSITIVE_SEATS_RE.test(text)) return "available";
  return "unknown";
}

export interface AvailabilityBadgeMeta {
  statusClass: AvailabilityClass;
  variant: "success" | "error" | "warning" | "muted";
  label: string;
}

export function getAvailabilityBadgeMeta(
  option: Pick<
    TransportOptionSummary,
    "availability_status" | "available_seats" | "total_seats" | "availability_detail"
  >
): AvailabilityBadgeMeta {
  const statusClass = classifyAvailabilityStatus(option.availability_status);
  const seats =
    typeof option.available_seats === "number" && Number.isFinite(option.available_seats)
      ? option.available_seats
      : null;
  const totalSeats =
    typeof option.total_seats === "number" &&
    Number.isFinite(option.total_seats) &&
    option.total_seats > 0
      ? option.total_seats
      : null;

  if (statusClass === "available") {
    const rawText = (option.availability_status ?? "").trim();
    const fallbackLabel =
      seats !== null && totalSeats !== null
        ? `Available (${seats} / ${totalSeats} seats)`
        : seats !== null
        ? `Available (${seats} seat${seats === 1 ? "" : "s"})`
        : POSITIVE_SEATS_RE.test(rawText)
        ? rawText
        : "Available";
    return {
      statusClass,
      variant: "success",
      label: fallbackLabel,
    };
  }
  if (statusClass === "unavailable") {
    return {
      statusClass,
      variant: "error",
      label: option.availability_detail?.trim() || "Unavailable / Sold Out",
    };
  }
  if (statusClass === "rac") {
    return {
      statusClass,
      variant: "warning",
      label: option.availability_detail?.trim() || "RAC",
    };
  }
  if (statusClass === "waitlist") {
    return {
      statusClass,
      variant: "warning",
      label: option.availability_detail?.trim() || "Waitlist",
    };
  }
  return {
    statusClass: "unknown",
    variant: "muted",
    label: "Unknown",
  };
}

export function formatAvailabilityTimestamp(iso?: string | null): string | null {
  if (!iso) return null;
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return null;
  return parsed.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

export function availabilityTierForOption(option: TransportOptionSummary | null | undefined): number {
  if (!option) return 6;
  const validPrice = normalizePositivePrice(option.price);
  const avail = classifyAvailabilityStatus(option.availability_status);
  const modeNorm = (option.mode ?? "").trim().toLowerCase();

  if (validPrice !== null) {
    if (avail === "available") return 0;
    if (avail === "unknown") return modeNorm === "train" ? 2 : 0;
    if (avail === "rac") return 1;
    if (avail === "waitlist") return 3;
    return 4;
  }
  return avail === "unavailable" ? 6 : 5;
}

export function compareIndexedTransportOptions(
  a: IndexedTransportOption,
  b: IndexedTransportOption
): number {
  const tierDiff = availabilityTierForOption(a.option) - availabilityTierForOption(b.option);
  if (tierDiff !== 0) return tierDiff;
  const priceA = normalizePositivePrice(a.option.price) ?? Number.POSITIVE_INFINITY;
  const priceB = normalizePositivePrice(b.option.price) ?? Number.POSITIVE_INFINITY;
  if (priceA !== priceB) return priceA - priceB;
  return a.globalIndex - b.globalIndex;
}

export function sortTransportOptionsByAvailability(
  pool: IndexedTransportOption[]
): IndexedTransportOption[] {
  return [...pool].sort(compareIndexedTransportOptions);
}

function round2(val: number): number {
  return Math.round(val * 100) / 100;
}

function normalizePlaceToken(value?: string | null): string {
  return (value ?? "").trim().toLowerCase().replace(/\s+/g, " ");
}

function extractCityAndCode(raw?: string | null): { label: string; code: string | null } {
  const cleaned = (raw ?? "").trim();
  const match = /\(([A-Za-z]{3})\)/.exec(cleaned);
  return {
    label: cleaned,
    code: match ? match[1].toUpperCase() : null,
  };
}

export function parseRouteEndpoints(
  route?: string | null,
  fallbackOrigin?: string | null,
  fallbackDestination?: string | null
): { originLabel: string; destinationLabel: string } {
  if (route && route.includes("->")) {
    const parts = route.split("->").map((p) => p.trim());
    if (parts.length >= 2 && parts[0] && parts[1]) {
      return { originLabel: parts[0], destinationLabel: parts[1] };
    }
  }
  return {
    originLabel: fallbackOrigin?.trim() || "Origin",
    destinationLabel: fallbackDestination?.trim() || "Destination",
  };
}

export function splitTransportOptionsByDirection(
  options: TransportOptionSummary[],
  source?: string | null,
  destination?: string | null
): {
  outboundOptions: IndexedTransportOption[];
  returnOptions: IndexedTransportOption[];
} {
  const srcInfo = extractCityAndCode(source);
  const dstInfo = extractCityAndCode(destination);
  const outboundOptions: IndexedTransportOption[] = [];
  const returnOptions: IndexedTransportOption[] = [];

  options.forEach((opt, globalIndex) => {
    if (opt.direction === "return") {
      returnOptions.push({ option: opt, globalIndex });
      return;
    }
    if (opt.direction === "outbound") {
      outboundOptions.push({ option: opt, globalIndex });
      return;
    }

    const { originLabel, destinationLabel } = parseRouteEndpoints(opt.route, source, destination);
    const origNorm = normalizePlaceToken(originLabel);
    const destNorm = normalizePlaceToken(destinationLabel);
    const matchesReverseByCode =
      srcInfo.code &&
      dstInfo.code &&
      origNorm.includes(dstInfo.code.toLowerCase()) &&
      destNorm.includes(srcInfo.code.toLowerCase());
    const matchesReverseByName =
      destination &&
      source &&
      origNorm.includes(normalizePlaceToken(destination).split(" (")[0]) &&
      destNorm.includes(normalizePlaceToken(source).split(" (")[0]);

    if (matchesReverseByCode || matchesReverseByName) {
      returnOptions.push({ option: opt, globalIndex });
    } else {
      outboundOptions.push({ option: opt, globalIndex });
    }
  });

  return {
    outboundOptions: sortTransportOptionsByAvailability(outboundOptions),
    returnOptions: sortTransportOptionsByAvailability(returnOptions),
  };
}

export function computeOptionFare(
  option: TransportOptionSummary | null | undefined,
  travelers: number
): OptionFareBreakdown {
  const numericPrice = normalizePositivePrice(option?.price);
  if (!option || numericPrice === null) {
    return { perPerson: null, total: null };
  }
  const pax = Math.max(1, Math.round(travelers || 1));
  if (option.fare_basis === "per_person") {
    return {
      perPerson: round2(numericPrice),
      total: round2(numericPrice * pax),
    };
  }
  return {
    perPerson: round2(numericPrice / pax),
    total: round2(numericPrice),
  };
}

export function pickDefaultSelection(
  outboundOptions: IndexedTransportOption[],
  returnOptions: IndexedTransportOption[]
): {
  defaultOutboundIdx: number | null;
  defaultReturnIdx: number | null;
} {
  if (outboundOptions.length === 0 && returnOptions.length === 0) {
    return { defaultOutboundIdx: null, defaultReturnIdx: null };
  }

  const sortedOut = sortTransportOptionsByAvailability(outboundOptions);
  const sortedRet = sortTransportOptionsByAvailability(returnOptions);

  const bestOut = sortedOut[0] ?? null;
  let bestRet = sortedRet[0] ?? null;

  if (bestOut && sortedRet.length > 0) {
    const matchingReturns = sortedRet.filter((r) => r.option.mode === bestOut.option.mode);
    const bestSameMode = matchingReturns[0] ?? null;
    // Prefer matching return mode unless every same-mode return is unavailable/unpriced while another mode is bookable
    if (
      bestSameMode &&
      (!bestRet || availabilityTierForOption(bestSameMode.option) <= Math.max(3, availabilityTierForOption(bestRet.option)))
    ) {
      bestRet = bestSameMode;
    }
  }

  return {
    defaultOutboundIdx: bestOut ? bestOut.globalIndex : null,
    defaultReturnIdx: bestRet ? bestRet.globalIndex : null,
  };
}

export function recalculateBudgetForSelection(
  baseBudget: BudgetSectionSummary,
  selectedOutbound: TransportOptionSummary | null,
  selectedReturn: TransportOptionSummary | null,
  defaultOutbound: TransportOptionSummary | null,
  defaultReturn: TransportOptionSummary | null,
  travelers: number
): RecalculatedBudgetResult {
  const budgetCurrency = (baseBudget.currency || "INR").toUpperCase();
  const pax = Math.max(1, Math.round(travelers || 1));

  const fareInBudgetCurrency = (opt: TransportOptionSummary | null): number | null => {
    if (!opt) return null;
    const fare = computeOptionFare(opt, pax).total;
    if (fare === null) return null;
    const optCurr = (opt.currency || budgetCurrency).toUpperCase();
    return optCurr === budgetCurrency ? fare : null;
  };

  const selOutTotal = fareInBudgetCurrency(selectedOutbound);
  const selRetTotal = fareInBudgetCurrency(selectedReturn);
  const defOutTotal = fareInBudgetCurrency(defaultOutbound);
  const defRetTotal = fareInBudgetCurrency(defaultReturn);

  const selectedBothTotal =
    selOutTotal !== null || selRetTotal !== null
      ? round2((selOutTotal ?? 0) + (selRetTotal ?? 0))
      : null;

  const existingTransportCat = baseBudget.categories.find((c) =>
    ["transport", "flights", "trains", "buses"].includes(c.category.toLowerCase())
  );
  const baseTransportAmount =
    existingTransportCat && existingTransportCat.status === "quoted"
      ? existingTransportCat.estimated_amount
      : defOutTotal !== null || defRetTotal !== null
      ? round2((defOutTotal ?? 0) + (defRetTotal ?? 0))
      : null;

  const transportChanged =
    selectedBothTotal !== null &&
    baseTransportAmount !== null &&
    Math.abs(selectedBothTotal - baseTransportAmount) > 0.01 &&
    (selectedOutbound !== defaultOutbound || selectedReturn !== defaultReturn);

  if (selectedBothTotal === null || baseTransportAmount === null || !transportChanged) {
    return {
      budget: baseBudget,
      outboundTotal: selOutTotal,
      returnTotal: selRetTotal,
      roundTripTotal: selectedBothTotal,
      transportChanged: false,
    };
  }

  const delta = round2(selectedBothTotal - baseTransportAmount);
  const newQuotedTotal = round2(Math.max(0, (baseBudget.quoted_total ?? baseTransportAmount) + delta));
  const newTotalEstimated =
    baseBudget.total_estimated != null
      ? round2(Math.max(0, baseBudget.total_estimated + delta))
      : newQuotedTotal;
  const newPerPerson = newTotalEstimated != null ? round2(newTotalEstimated / pax) : null;
  const userBudget = baseBudget.user_budget ?? null;
  const newBudgetDelta =
    userBudget !== null && newTotalEstimated !== null ? round2(userBudget - newTotalEstimated) : null;
  const newWithinBudget =
    userBudget !== null && newTotalEstimated !== null ? newTotalEstimated <= userBudget : null;

  let nextFitStatus = baseBudget.budget_fit_status ?? null;
  if (userBudget !== null && newWithinBudget !== null) {
    if (!newWithinBudget) {
      nextFitStatus = "over_budget";
    } else if (baseBudget.missing_cost_categories.length > 0) {
      nextFitStatus = "incomplete_pricing";
    } else {
      nextFitStatus = "within_budget";
    }
  }

  const updatedCategories: BudgetCategoryItem[] = baseBudget.categories.map((cat) => {
    if (cat.category.toLowerCase() !== "transport") {
      return {
        ...cat,
        percentage:
          newTotalEstimated > 0
            ? round2((cat.estimated_amount / newTotalEstimated) * 100)
            : cat.percentage,
      };
    }

    const parts: string[] = [];
    if (selectedOutbound && selOutTotal !== null) {
      parts.push(`Outbound ${selectedOutbound.title} (${formatCompactAmount(selOutTotal, budgetCurrency)})`);
    }
    if (selectedReturn && selRetTotal !== null) {
      parts.push(`Return ${selectedReturn.title} (${formatCompactAmount(selRetTotal, budgetCurrency)})`);
    }
    return {
      ...cat,
      estimated_amount: selectedBothTotal,
      status: "quoted",
      source_provider: selectedOutbound?.provider_id || selectedReturn?.provider_id || cat.source_provider,
      percentage:
        newTotalEstimated > 0 ? round2((selectedBothTotal / newTotalEstimated) * 100) : cat.percentage,
      notes: parts.length > 0 ? parts.join(" + ") : cat.notes,
    };
  });

  return {
    budget: {
      ...baseBudget,
      total_estimated: newTotalEstimated,
      quoted_total: newQuotedTotal,
      per_person_estimated: newPerPerson,
      budget_delta: newBudgetDelta,
      within_budget: newWithinBudget,
      budget_fit_status: nextFitStatus,
      categories: updatedCategories,
    },
    outboundTotal: selOutTotal,
    returnTotal: selRetTotal,
    roundTripTotal: selectedBothTotal,
    transportChanged,
  };
}

function formatCompactAmount(amount: number, currency: string): string {
  try {
    return new Intl.NumberFormat(currency === "INR" ? "en-IN" : "en-US", {
      style: "currency",
      currency,
      minimumFractionDigits: 0,
      maximumFractionDigits: 0,
    }).format(amount);
  } catch {
    return `${currency} ${Math.round(amount)}`;
  }
}

export function formatTimeDisplay(rawTime?: string | null): string {
  if (!rawTime) return "--:--";
  const match = /(\d{2}:\d{2})/.exec(rawTime);
  return match ? match[1] : rawTime;
}

export function formatDateHeader(rawDate?: string | null): string {
  if (!rawDate) return "";
  const parsed = new Date(`${rawDate.slice(0, 10)}T00:00:00`);
  if (Number.isNaN(parsed.getTime())) return rawDate;
  return parsed.toLocaleDateString("en-GB", {
    weekday: "short",
    day: "2-digit",
    month: "short",
    year: "numeric",
  });
}

export function formatWindowShort(depDate?: string | null, retDate?: string | null): string {
  if (!depDate || !retDate) return `${depDate ?? ""} – ${retDate ?? ""}`.trim();
  const d1 = new Date(`${depDate.slice(0, 10)}T00:00:00`);
  const d2 = new Date(`${retDate.slice(0, 10)}T00:00:00`);
  if (Number.isNaN(d1.getTime()) || Number.isNaN(d2.getTime())) return `${depDate} – ${retDate}`;
  const m1 = d1.toLocaleDateString("en-GB", { month: "short" });
  const m2 = d2.toLocaleDateString("en-GB", { month: "short" });
  if (m1 === m2 && d1.getFullYear() === d2.getFullYear()) {
    return `${d1.getDate()}–${d2.getDate()} ${m1}`;
  }
  return `${d1.getDate()} ${m1} – ${d2.getDate()} ${m2}`;
}

export function formatDurationCompact(minutes?: number | null): string | null {
  if (typeof minutes !== "number" || !Number.isFinite(minutes) || minutes <= 0) return null;
  const hrs = Math.floor(minutes / 60);
  const mins = Math.round(minutes % 60);
  if (hrs > 0 && mins > 0) return `${hrs}h ${mins}m`;
  if (hrs > 0) return `${hrs}h`;
  return `${mins}m`;
}

const PLACE_TO_DEFAULT_CODE: Record<string, string> = {
  delhi: "DEL",
  "new delhi": "DEL",
  mumbai: "BOM",
  bombay: "BOM",
  goa: "GOI",
  bengaluru: "BLR",
  bangalore: "BLR",
  chennai: "MAA",
  kolkata: "CCU",
  hyderabad: "HYD",
  jaipur: "JAI",
  kochi: "COK",
  pune: "PNQ",
  ahmedabad: "AMD",
  varanasi: "VNS",
  udaipur: "UDR",
  amritsar: "ATQ",
  lucknow: "LKO",
  srinagar: "SXR",
  leh: "IXL",
  ladakh: "IXL",
  manali: "KUU",
  shimla: "SLV",
  rishikesh: "DED",
  dehradun: "DED",
  darjeeling: "IXB",
  gangtok: "IXB",
  canada: "YYZ",
  toronto: "YYZ",
  vancouver: "YVR",
  montreal: "YUL",
  nepal: "KTM",
  kathmandu: "KTM",
  uk: "LHR",
  london: "LHR",
  usa: "JFK",
  "new york": "JFK",
  dubai: "DXB",
  uae: "DXB",
  singapore: "SIN",
  paris: "CDG",
  france: "CDG",
  bangkok: "BKK",
  thailand: "BKK",
  bali: "DPS",
  indonesia: "DPS",
  tokyo: "HND",
  japan: "HND",
  kyoto: "KIX",
  lisbon: "LIS",
  portugal: "LIS",
  zurich: "ZRH",
  switzerland: "ZRH",
  maldives: "MLE",
  "sri lanka": "CMB",
  colombo: "CMB",
  australia: "SYD",
  sydney: "SYD",
};

/** Format a raw place string in Title Case and append a resolved airport/station code if available. */
export function formatPlaceWithCode(raw: string, code?: string | null): string {
  const clean = raw.trim();
  if (!clean) return "";
  const toTitle = (s: string) => s.replace(/\b([a-z])/g, (_, c: string) => c.toUpperCase());
  const parenMatch = clean.match(/^(.+?)\s*\(([A-Za-z0-9]{2,5})\)$/);
  if (parenMatch) {
    return `${toTitle(parenMatch[1].trim())} (${parenMatch[2].toUpperCase()})`;
  }
  const titled = toTitle(clean);
  const explicitCode = (code ?? "").trim().toUpperCase();
  const mappedCode =
    PLACE_TO_DEFAULT_CODE[clean.toLowerCase()] ??
    PLACE_TO_DEFAULT_CODE[clean.split(",")[0].trim().toLowerCase()] ??
    "";
  const resolvedCode = /^[A-Z0-9]{2,5}$/.test(explicitCode) ? explicitCode : mappedCode;
  if (resolvedCode && clean.toUpperCase() !== resolvedCode) {
    return `${titled} (${resolvedCode})`;
  }
  return titled;
}
