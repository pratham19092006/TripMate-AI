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
