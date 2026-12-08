import type {
  CurrencyCode,
  TransportPreference,
  UserTravelProfile,
} from "../types/trip";

export interface PlannerFormDraft {
  destination: string;
  currency: CurrencyCode;
  selectedPreferences: string[];
  transportPreference: TransportPreference;
  includeHotels: boolean;
}

export type PlannerDraftDirtyMap = Partial<Record<keyof PlannerFormDraft, boolean>>;

export interface ProfilePrefillResult {
  nextDraft: PlannerFormDraft;
  appliedFields: Array<keyof PlannerFormDraft>;
}

/**
 * Apply saved Travel Profile defaults strictly to empty / unedited form fields.
 * Explicit user edits always take priority and are never silently overwritten.
 */
export function mergeProfileIntoFormDraft(
  draft: PlannerFormDraft,
  profile: UserTravelProfile | null | undefined,
  dirtyFields: PlannerDraftDirtyMap = {}
): ProfilePrefillResult {
  if (!profile) {
    return { nextDraft: draft, appliedFields: [] };
  }

  const nextDraft: PlannerFormDraft = {
    ...draft,
    selectedPreferences: [...draft.selectedPreferences],
  };
  const appliedFields: Array<keyof PlannerFormDraft> = [];

  if (!dirtyFields.currency && profile.preferred_currency) {
    if (nextDraft.currency !== profile.preferred_currency) {
      nextDraft.currency = profile.preferred_currency;
      appliedFields.push("currency");
    }
  }

  if (
    !dirtyFields.transportPreference &&
    profile.preferred_transport_modes.length === 1
  ) {
    const mode = profile.preferred_transport_modes[0];
    if (nextDraft.transportPreference !== mode) {
      nextDraft.transportPreference = mode;
      appliedFields.push("transportPreference");
    }
  }

  if (
    !dirtyFields.selectedPreferences &&
    nextDraft.selectedPreferences.length === 0 &&
    profile.preferred_travel_types.length > 0
  ) {
    nextDraft.selectedPreferences = [...profile.preferred_travel_types];
    appliedFields.push("selectedPreferences");
  }

  if (
    !dirtyFields.includeHotels &&
    profile.accommodation_preferences?.include_hotel_recommendations !== null &&
    profile.accommodation_preferences?.include_hotel_recommendations !== undefined
  ) {
    const prefHotel = profile.accommodation_preferences.include_hotel_recommendations;
    if (nextDraft.includeHotels !== prefHotel) {
      nextDraft.includeHotels = prefHotel;
      appliedFields.push("includeHotels");
    }
  }

  return { nextDraft, appliedFields };
}

export function profileHasAnySavedPreferences(
  profile: UserTravelProfile | null | undefined
): boolean {
  if (!profile) return false;
  const acc = profile.accommodation_preferences;
  const hasAcc = Boolean(
    acc &&
      (acc.preferred_types.length > 0 ||
        acc.preferred_amenities.length > 0 ||
        acc.include_hotel_recommendations !== null ||
        Boolean(acc.notes))
  );
  const hasBudget = Boolean(
    profile.budget_range &&
      (profile.budget_range.min_amount !== null || profile.budget_range.max_amount !== null)
  );
  return Boolean(
    profile.display_name ||
      profile.preferred_travel_types.length > 0 ||
      profile.preferred_destinations.length > 0 ||
      hasBudget ||
      profile.preferred_currency ||
      profile.preferred_transport_modes.length > 0 ||
      hasAcc ||
      profile.interests_and_activities.length > 0 ||
      profile.dietary_preferences.length > 0 ||
      profile.accessibility_preferences.length > 0 ||
      profile.preferred_trip_pace ||
      profile.travel_style
  );
}

