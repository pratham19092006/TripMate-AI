export interface DestinationVisualMeta {
  imageUrl: string | null;
  alt: string;
  gradient: string;
  accentColor: string;
  themeLabel: string;
  isVerifiedPhoto: boolean;
}

const IMAGE_STATUS_CACHE = new Map<string, "loaded" | "error">();

export function isSafeMediaUrl(raw?: string | null): boolean {
  if (!raw || typeof raw !== "string") return false;
  const trimmed = raw.trim();
  if (!trimmed) return false;
  if (trimmed.startsWith("/images/")) return true;
  try {
    const parsed = new URL(trimmed);
    return parsed.protocol === "https:" || parsed.protocol === "http:";
  } catch {
    return false;
  }
}

export function recordImageLoadStatus(url: string, loaded: boolean): void {
  if (!url) return;
  IMAGE_STATUS_CACHE.set(url, loaded ? "loaded" : "error");
}

export function hasCachedImageError(url?: string | null): boolean {
  if (!url) return false;
  return IMAGE_STATUS_CACHE.get(url) === "error";
}

const VERIFIED_DESTINATION_MEDIA: Record<string, Omit<DestinationVisualMeta, "alt" | "isVerifiedPhoto">> = {
  goa: {
    imageUrl: null,
    gradient: "linear-gradient(135deg, #0EA5E9 0%, #2563EB 55%, #1E293B 100%)",
    accentColor: "#0284C7",
    themeLabel: "Coastal Retreat",
  },
  jaipur: {
    imageUrl: "/images/destinations/jaipur.jpg",
    gradient: "linear-gradient(135deg, #D97706 0%, #EA580C 55%, #7C2D12 100%)",
    accentColor: "#D97706",
    themeLabel: "Royal Heritage",
  },
  manali: {
    imageUrl: null,
    gradient: "linear-gradient(135deg, #0F766E 0%, #1E3A8A 60%, #0F172A 100%)",
    accentColor: "#0F766E",
    themeLabel: "Alpine Valley",
  },
  bali: {
    imageUrl: null,
    gradient: "linear-gradient(135deg, #059669 0%, #0D9488 58%, #064E3B 100%)",
    accentColor: "#059669",
    themeLabel: "Tropical Escape",
  },
};

const FALLBACK_GRADIENTS: Array<{ gradient: string; accentColor: string; themeLabel: string }> = [
  {
    gradient: "linear-gradient(135deg, #4F46E5 0%, #5B46F6 50%, #1E1B4B 100%)",
    accentColor: "#5B46F6",
    themeLabel: "Curated Route",
  },
  {
    gradient: "linear-gradient(135deg, #0284C7 0%, #4338CA 60%, #1E293B 100%)",
    accentColor: "#0284C7",
    themeLabel: "City & Culture",
  },
  {
    gradient: "linear-gradient(135deg, #0D9488 0%, #2563EB 60%, #0F172A 100%)",
    accentColor: "#0D9488",
    themeLabel: "Scenic Escape",
  },
  {
    gradient: "linear-gradient(135deg, #D97706 0%, #B45309 55%, #451A03 100%)",
    accentColor: "#B45309",
    themeLabel: "Regional Discovery",
  },
];

export function normalizeDestinationKey(raw: string): string {
  return raw
    .replace(/\([^)]*\)/g, "")
    .split(",")[0]
    .trim()
    .toLowerCase();
}

export function resolveDestinationVisual(
  destination: string,
  verifiedPhotoUrl?: string | null
): DestinationVisualMeta {
  const cleanName = destination.trim() || "Destination";
  const key = normalizeDestinationKey(cleanName);

  const safeCustom =
    verifiedPhotoUrl && isSafeMediaUrl(verifiedPhotoUrl) && !hasCachedImageError(verifiedPhotoUrl)
      ? verifiedPhotoUrl.trim()
      : null;

  for (const [knownKey, entry] of Object.entries(VERIFIED_DESTINATION_MEDIA)) {
    if (key === knownKey || key.includes(knownKey)) {
      const chosenImg = safeCustom || (hasCachedImageError(entry.imageUrl) ? null : entry.imageUrl);
      return {
        ...entry,
        imageUrl: chosenImg,
        alt: `${cleanName} scenic destination view`,
        isVerifiedPhoto: Boolean(chosenImg),
      };
    }
  }

  let hash = 0;
  for (let i = 0; i < key.length; i += 1) {
    hash = (hash * 31 + key.charCodeAt(i)) >>> 0;
  }
  const palette = FALLBACK_GRADIENTS[hash % FALLBACK_GRADIENTS.length];
  return {
    imageUrl: safeCustom,
    alt: `${cleanName} destination card`,
    gradient: palette.gradient,
    accentColor: palette.accentColor,
    themeLabel: palette.themeLabel,
    isVerifiedPhoto: Boolean(safeCustom),
  };
}

const STOP_THUMB_CACHE = new Map<string, string | null>();
const STOP_THUMB_INFLIGHT = new Map<string, Promise<string | null>>();

function extractCityToken(destination: string): string {
  return destination.replace(/\([^)]*\)/g, "").trim() || destination.trim();
}

export function buildItineraryStopImageQuery(
  title: string,
  category: string,
  description: string | null | undefined,
  destination: string
): { primary: string; fallback: string } {
  const city = extractCityToken(destination);
  const cleanTitle = title.trim();
  const combined = `${cleanTitle} ${description ?? ""}`.toLowerCase();
  const isGenericTitle = /^(explore|visit|arrival|departure|transfer|check[- ]?in)/i.test(cleanTitle);

  if (/pizza|pizzeria/i.test(combined)) {
    return { primary: `${cleanTitle} ${city}`, fallback: "wood fired pizza restaurant dish" };
  }
  if (/cafe|coffee|bakery/i.test(combined)) {
    return { primary: `${cleanTitle} ${city}`, fallback: "artisan cafe coffee pastry" };
  }
  if (/lunch\s*break|midday\s*meal|thali/i.test(combined)) {
    return { primary: "Indian thali meal", fallback: "Indian traditional lunch food" };
  }
  if (/evening\s*leisure|night\s*market|dinner/i.test(combined)) {
    return { primary: "night market evening dining", fallback: "outdoor restaurant evening lights" };
  }
  if (/\blake\b|natural\.water|\bwater\s*body\b|\bwaterfall\b/i.test(combined)) {
    return {
      primary: isGenericTitle ? "scenic lake nature landscape" : `${cleanTitle} ${city}`,
      fallback: "scenic lake nature landscape",
    };
  }
  if (/forest|\bpark\b|\bgarden\b|\bwildlife\b|natural\.forest/i.test(combined)) {
    return {
      primary: isGenericTitle ? "green forest nature park" : `${cleanTitle} ${city}`,
      fallback: "green forest nature park",
    };
  }
  if (category === "meal") {
    return { primary: `${cleanTitle} ${city}`, fallback: "Indian restaurant local food" };
  }
  return {
    primary: isGenericTitle ? `${city} landmark architecture` : `${cleanTitle} ${city}`,
    fallback: `${city} travel landmark`,
  };
}

function isUsablePhotoUrl(url?: string | null): boolean {
  if (!isSafeMediaUrl(url) || hasCachedImageError(url)) return false;
  return !/\.svg(\?|$)/i.test(url!.trim());
}

async function queryWikipediaThumbnail(searchTerm: string): Promise<string | null> {
  if (typeof fetch !== "function") return null;
  try {
    const wikiUrl =
      `https://en.wikipedia.org/w/api.php?action=query&generator=search` +
      `&gsrsearch=${encodeURIComponent(searchTerm)}&gsrlimit=4` +
      `&prop=pageimages&piprop=thumbnail&pithumbsize=240&format=json&origin=*`;
    const res = await fetch(wikiUrl);
    if (res.ok) {
      const data = (await res.json()) as {
        query?: { pages?: Record<string, { index?: number; thumbnail?: { source?: string } }> };
      };
      const pages = Object.values(data.query?.pages ?? {}).sort(
        (a, b) => (a.index ?? 99) - (b.index ?? 99)
      );
      for (const page of pages) {
        const src = page.thumbnail?.source;
        if (isUsablePhotoUrl(src)) return src!;
      }
    }

    const commonsUrl =
      `https://commons.wikimedia.org/w/api.php?action=query&generator=search&gsrnamespace=6` +
      `&gsrsearch=${encodeURIComponent(searchTerm)}&gsrlimit=4` +
      `&prop=imageinfo&iiprop=url|mime&iiurlwidth=240&format=json&origin=*`;
    const commonsRes = await fetch(commonsUrl);
    if (commonsRes.ok) {
      const cData = (await commonsRes.json()) as {
        query?: {
          pages?: Record<
            string,
            {
              index?: number;
              imageinfo?: Array<{ thumburl?: string; url?: string; mime?: string }>;
            }
          >;
        };
      };
      const pages = Object.values(cData.query?.pages ?? {}).sort(
        (a, b) => (a.index ?? 99) - (b.index ?? 99)
      );
      for (const page of pages) {
        const info = page.imageinfo?.[0];
        if (info?.mime && !/^image\/(jpeg|jpg|png|webp)$/i.test(info.mime)) continue;
        const candidate = info?.thumburl || info?.url;
        if (isUsablePhotoUrl(candidate)) return candidate!;
      }
    }
  } catch {
    return null;
  }
  return null;
}

export async function fetchDynamicStopThumbnail(
  primaryQuery: string,
  fallbackQuery?: string
): Promise<string | null> {
  const cacheKey = `${primaryQuery}||${fallbackQuery ?? ""}`.toLowerCase();
  if (STOP_THUMB_CACHE.has(cacheKey)) {
    return STOP_THUMB_CACHE.get(cacheKey) ?? null;
  }
  const existing = STOP_THUMB_INFLIGHT.get(cacheKey);
  if (existing) return existing;

  const task = (async () => {
    let url = await queryWikipediaThumbnail(primaryQuery);
    if (!url && fallbackQuery && fallbackQuery.toLowerCase() !== primaryQuery.toLowerCase()) {
      url = await queryWikipediaThumbnail(fallbackQuery);
    }
    STOP_THUMB_CACHE.set(cacheKey, url);
    STOP_THUMB_INFLIGHT.delete(cacheKey);
    return url;
  })();

  STOP_THUMB_INFLIGHT.set(cacheKey, task);
  return task;
}

const FAMOUS_LANDMARK_QUERIES: Record<string, string> = {
  mumbai: "Gateway of India Mumbai",
  goa: "Basilica of Bom Jesus Goa",
  bali: "Tanah Lot Bali",
  kochi: "Chinese fishing nets Kochi",
  lisbon: "Belém Tower Lisbon",
  london: "Tower Bridge London",
  delhi: "India Gate New Delhi",
  "new delhi": "India Gate New Delhi",
  jaipur: "Hawa Mahal Jaipur",
  manali: "Hadimba Devi Temple Manali",
  udaipur: "City Palace Udaipur",
  bengaluru: "Vidhana Soudha Bengaluru",
  bangalore: "Vidhana Soudha Bengaluru",
  kyoto: "Fushimi Inari-taisha Kyoto",
  dubai: "Burj Khalifa Dubai",
  rishikesh: "Lakshman Jhula Rishikesh",
  paris: "Eiffel Tower Paris",
  tokyo: "Senso-ji Tokyo",
  singapore: "Marina Bay Sands Singapore",
  bangkok: "Wat Arun Bangkok",
  shimla: "Christ Church Shimla",
  varanasi: "Dashashwamedh Ghat Varanasi",
  agra: "Taj Mahal Agra",
  alleppey: "Alappuzha backwaters",
  darjeeling: "Darjeeling Himalayan Railway",
  leh: "Pangong Tso Ladakh",
  ladakh: "Pangong Tso Ladakh",
};

export function buildDestinationLandmarkQuery(
  destination: string,
  countryOrRegion?: string | null
): string {
  const key = normalizeDestinationKey(destination);
  if (FAMOUS_LANDMARK_QUERIES[key]) {
    return FAMOUS_LANDMARK_QUERIES[key];
  }
  const regionPart =
    countryOrRegion && !/saved|requested/i.test(countryOrRegion)
      ? ` ${countryOrRegion.split("·")[0].trim()}`
      : "";
  return `${destination.trim()}${regionPart} landmark`.trim();
}
