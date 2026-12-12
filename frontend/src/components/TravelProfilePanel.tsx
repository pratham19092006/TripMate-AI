import React, { useEffect, useMemo, useState } from "react";
import {
  AlertCircle,
  ArrowRight,
  CheckCircle2,
  Compass,
  FolderOpen,
  Heart,
  Hotel,
  Loader2,
  Pencil,
  Plus,
  Save,
  ShieldCheck,
  Sparkles,
  TrainFront,
  Trash2,
  User,
  Wallet,
  X,
} from "lucide-react";
import {
  createTravelProfile,
  deleteTravelProfile,
  fetchTravelProfile,
  fetchTravelProfileOptions,
  TripApiError,
  updateTravelProfile,
} from "../services/api";
import type {
  CurrencyCode,
  TransportPreference,
  TravelProfileOptionsResponse,
  TravelProfileUpdatePayload,
  TravelStyle,
  TripPace,
  UserTravelProfile,
} from "../types/trip";
import { Badge } from "./ui/Badge";
import { Button } from "./ui/Button";
import { Card } from "./ui/Card";

const DEFAULT_OPTIONS: TravelProfileOptionsResponse = {
  currencies: ["INR", "USD", "EUR", "GBP", "AED"],
  travel_preferences: [
    "Adventure",
    "Relaxation",
    "Sightseeing",
    "Beaches",
    "Heritage & Culture",
    "Local Food",
    "Nature & Wildlife",
    "Nightlife",
    "Shopping",
    "Family Friendly",
  ],
  transport_preferences: [
    { value: "any", label: "Any (Flight / Train / Bus)" },
    { value: "flight", label: "Flight" },
    { value: "train", label: "Train" },
    { value: "bus", label: "Bus" },
  ],
  trip_paces: [
    { value: "relaxed", label: "Relaxed (fewer stops, slower mornings)" },
    { value: "balanced", label: "Balanced (mix of sightseeing and downtime)" },
    { value: "packed", label: "Packed (maximize sights and activities)" },
  ],
  travel_styles: [
    { value: "budget", label: "Budget-conscious" },
    { value: "mid_range", label: "Mid-range comfort" },
    { value: "luxury", label: "Luxury" },
    { value: "backpacking", label: "Backpacking" },
    { value: "family", label: "Family" },
    { value: "solo", label: "Solo" },
  ],
};

const SUGGESTED_ACCOMMODATION_TYPES = [
  "Boutique Hotel",
  "Resort",
  "Homestay",
  "Hostel",
  "Apartment",
];

function listsEqual(a: string[], b: string[]): boolean {
  if (a.length !== b.length) return false;
  return a.every((val, idx) => val === b[idx]);
}

function addTagCleanly(existing: string[], rawInput: string): string[] {
  const parts = rawInput
    .split(",")
    .map((p) => p.trim().replace(/\s+/g, " "))
    .filter((p) => p.length >= 2);
  if (parts.length === 0) return existing;
  const next = [...existing];
  const seen = new Set(next.map((item) => item.toLowerCase()));
  for (const part of parts) {
    const key = part.toLowerCase();
    if (!seen.has(key)) {
      seen.add(key);
      next.push(part);
    }
  }
  return next;
}

interface TagListEditorProps {
  id: string;
  label: string;
  placeholder: string;
  items: string[];
  onChange: (next: string[]) => void;
  helperText?: string;
  error?: string;
  disabled?: boolean;
}

const TagListEditor: React.FC<TagListEditorProps> = ({
  id,
  label,
  placeholder,
  items,
  onChange,
  helperText,
  error,
  disabled = false,
}) => {
  const [draft, setDraft] = useState("");

  const handleAdd = () => {
    const next = addTagCleanly(items, draft);
    if (next.length !== items.length) {
      onChange(next);
    }
    setDraft("");
  };

  return (
    <div className="tm-field">
      <label className="tm-label" htmlFor={id}>
        <span>{label}</span>
        <span style={{ color: "var(--color-text-secondary)", fontWeight: 500 }}>
          {items.length} saved
        </span>
      </label>
      <div className="tm-tag-input-row">
        <input
          id={id}
          type="text"
          className={`tm-input ${error ? "is-error" : ""}`}
          placeholder={placeholder}
          value={draft}
          disabled={disabled}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              handleAdd();
            }
          }}
        />
        <Button
          type="button"
          variant="secondary"
          size="sm"
          onClick={handleAdd}
          disabled={disabled || draft.trim().length < 2}
        >
          <Plus size={14} />
          Add
        </Button>
      </div>
      {items.length > 0 && (
        <div className="tm-tag-list" role="list" aria-label={`${label} items`}>
          {items.map((item) => (
            <span key={item} className="tm-tag-pill" role="listitem">
              <span>{item}</span>
              <button
                type="button"
                className="tm-tag-pill__remove"
                aria-label={`Remove ${item}`}
                disabled={disabled}
                onClick={() => onChange(items.filter((x) => x !== item))}
              >
                <X size={12} />
              </button>
            </span>
          ))}
        </div>
      )}
      {helperText && <span className="tm-note-text" style={{ marginTop: 2 }}>{helperText}</span>}
      {error && <span className="tm-field-error">{error}</span>}
    </div>
  );
};

interface TravelProfilePanelProps {
  profile: UserTravelProfile | null;
  isLoading?: boolean;
  defaultEditing?: boolean;
  initialError?: string | null;
  initialSuccess?: string | null;
  onProfileChange: (profile: UserTravelProfile) => void;
  onProfileCleared: () => void;
  onNavigateToPlanner?: () => void;
}

export const TravelProfilePanel: React.FC<TravelProfilePanelProps> = ({
  profile,
  isLoading = false,
  defaultEditing = false,
  initialError = null,
  initialSuccess = null,
  onProfileChange,
  onProfileCleared,
  onNavigateToPlanner,
}) => {
  const [options, setOptions] = useState<TravelProfileOptionsResponse>(DEFAULT_OPTIONS);
  const [isEditing, setIsEditing] = useState<boolean>(defaultEditing);

  // Empty-state inputs
  const [newDisplayName, setNewDisplayName] = useState("");
  const [customProfileId, setCustomProfileId] = useState("");
  const [loadProfileId, setLoadProfileId] = useState("");

  // Editable profile draft state
  const [displayName, setDisplayName] = useState(profile?.display_name ?? "");
  const [preferredTravelTypes, setPreferredTravelTypes] = useState<string[]>(
    profile?.preferred_travel_types ?? []
  );
  const [preferredDestinations, setPreferredDestinations] = useState<string[]>(
    profile?.preferred_destinations ?? []
  );
  const [preferredCurrency, setPreferredCurrency] = useState<CurrencyCode | "">(
    profile?.preferred_currency ?? ""
  );
  const [budgetMin, setBudgetMin] = useState<string>(
    profile?.budget_range?.min_amount !== null && profile?.budget_range?.min_amount !== undefined
      ? String(profile.budget_range.min_amount)
      : ""
  );
  const [budgetMax, setBudgetMax] = useState<string>(
    profile?.budget_range?.max_amount !== null && profile?.budget_range?.max_amount !== undefined
      ? String(profile.budget_range.max_amount)
      : ""
  );
  const [preferredTransportModes, setPreferredTransportModes] = useState<TransportPreference[]>(
    profile?.preferred_transport_modes ?? []
  );
  const [accTypes, setAccTypes] = useState<string[]>(
    profile?.accommodation_preferences?.preferred_types ?? []
  );
  const [accAmenities, setAccAmenities] = useState<string[]>(
    profile?.accommodation_preferences?.preferred_amenities ?? []
  );
  const [includeHotelsDefault, setIncludeHotelsDefault] = useState<"unset" | "yes" | "no">(
    profile?.accommodation_preferences?.include_hotel_recommendations === true
      ? "yes"
      : profile?.accommodation_preferences?.include_hotel_recommendations === false
      ? "no"
      : "unset"
  );
  const [accNotes, setAccNotes] = useState(profile?.accommodation_preferences?.notes ?? "");
  const [interests, setInterests] = useState<string[]>(profile?.interests_and_activities ?? []);
  const [dietaryPrefs, setDietaryPrefs] = useState<string[]>(profile?.dietary_preferences ?? []);
  const [accessibilityPrefs, setAccessibilityPrefs] = useState<string[]>(
    profile?.accessibility_preferences ?? []
  );
  const [tripPace, setTripPace] = useState<TripPace | "">(profile?.preferred_trip_pace ?? "");
  const [travelStyle, setTravelStyle] = useState<TravelStyle | "">(profile?.travel_style ?? "");

  const [isBusy, setIsBusy] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(initialError);
  const [successMessage, setSuccessMessage] = useState<string | null>(initialSuccess);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});

  const syncDraftFromProfile = (source: UserTravelProfile) => {
    setDisplayName(source.display_name ?? "");
    setPreferredTravelTypes([...source.preferred_travel_types]);
    setPreferredDestinations([...source.preferred_destinations]);
    setPreferredCurrency(source.preferred_currency ?? "");
    setBudgetMin(
      source.budget_range?.min_amount !== null && source.budget_range?.min_amount !== undefined
        ? String(source.budget_range.min_amount)
        : ""
    );
    setBudgetMax(
      source.budget_range?.max_amount !== null && source.budget_range?.max_amount !== undefined
        ? String(source.budget_range.max_amount)
        : ""
    );
    setPreferredTransportModes([...source.preferred_transport_modes]);
    setAccTypes([...(source.accommodation_preferences?.preferred_types ?? [])]);
    setAccAmenities([...(source.accommodation_preferences?.preferred_amenities ?? [])]);
    setIncludeHotelsDefault(
      source.accommodation_preferences?.include_hotel_recommendations === true
        ? "yes"
        : source.accommodation_preferences?.include_hotel_recommendations === false
        ? "no"
        : "unset"
    );
    setAccNotes(source.accommodation_preferences?.notes ?? "");
    setInterests([...source.interests_and_activities]);
    setDietaryPrefs([...source.dietary_preferences]);
    setAccessibilityPrefs([...source.accessibility_preferences]);
    setTripPace(source.preferred_trip_pace ?? "");
    setTravelStyle(source.travel_style ?? "");
  };

  useEffect(() => {
    if (profile) {
      syncDraftFromProfile(profile);
    }
  }, [profile]);

  useEffect(() => {
    let active = true;
    fetchTravelProfileOptions()
      .then((opts) => {
        if (active) setOptions(opts);
      })
      .catch(() => {
        // Fallback options stay active if backend is temporarily unreachable
      });
    return () => {
      active = false;
    };
  }, []);

  const hasUnsavedChanges = useMemo(() => {
    if (!profile) return false;
    const origMin =
      profile.budget_range?.min_amount !== null && profile.budget_range?.min_amount !== undefined
        ? String(profile.budget_range.min_amount)
        : "";
    const origMax =
      profile.budget_range?.max_amount !== null && profile.budget_range?.max_amount !== undefined
        ? String(profile.budget_range.max_amount)
        : "";
    const origHotels =
      profile.accommodation_preferences?.include_hotel_recommendations === true
        ? "yes"
        : profile.accommodation_preferences?.include_hotel_recommendations === false
        ? "no"
        : "unset";

    return (
      (displayName.trim() || "") !== (profile.display_name ?? "") ||
      !listsEqual(preferredTravelTypes, profile.preferred_travel_types) ||
      !listsEqual(preferredDestinations, profile.preferred_destinations) ||
      preferredCurrency !== (profile.preferred_currency ?? "") ||
      budgetMin.trim() !== origMin ||
      budgetMax.trim() !== origMax ||
      !listsEqual(preferredTransportModes, profile.preferred_transport_modes) ||
      !listsEqual(accTypes, profile.accommodation_preferences?.preferred_types ?? []) ||
      !listsEqual(accAmenities, profile.accommodation_preferences?.preferred_amenities ?? []) ||
      includeHotelsDefault !== origHotels ||
      (accNotes.trim() || "") !== (profile.accommodation_preferences?.notes ?? "") ||
      !listsEqual(interests, profile.interests_and_activities) ||
      !listsEqual(dietaryPrefs, profile.dietary_preferences) ||
      !listsEqual(accessibilityPrefs, profile.accessibility_preferences) ||
      tripPace !== (profile.preferred_trip_pace ?? "") ||
      travelStyle !== (profile.travel_style ?? "")
    );
  }, [
    profile,
    displayName,
    preferredTravelTypes,
    preferredDestinations,
    preferredCurrency,
    budgetMin,
    budgetMax,
    preferredTransportModes,
    accTypes,
    accAmenities,
    includeHotelsDefault,
    accNotes,
    interests,
    dietaryPrefs,
    accessibilityPrefs,
    tripPace,
    travelStyle,
  ]);

  const toggleTravelType = (pref: string) => {
    setSuccessMessage(null);
    setPreferredTravelTypes((prev) =>
      prev.includes(pref) ? prev.filter((item) => item !== pref) : [...prev, pref]
    );
  };

  const toggleTransportMode = (mode: TransportPreference) => {
    setSuccessMessage(null);
    setPreferredTransportModes((prev) =>
      prev.includes(mode) ? prev.filter((item) => item !== mode) : [...prev, mode]
    );
  };

  const toggleAccommodationType = (accType: string) => {
    setSuccessMessage(null);
    setAccTypes((prev) =>
      prev.includes(accType) ? prev.filter((item) => item !== accType) : [...prev, accType]
    );
  };

  const handleInitializeProfile = async (event: React.FormEvent) => {
    event.preventDefault();
    setErrorMessage(null);
    setSuccessMessage(null);
    setFieldErrors({});
    setIsBusy(true);
    try {
      const created = await createTravelProfile({
        profile_id: customProfileId.trim() || null,
        display_name: newDisplayName.trim() || null,
      });
      onProfileChange(created.profile);
      setSuccessMessage(`Travel profile '${created.profile.profile_id}' initialized.`);
    } catch (err) {
      if (err instanceof TripApiError) {
        setErrorMessage(err.message);
        setFieldErrors(err.fieldErrors);
      } else {
        setErrorMessage("Unable to initialize travel profile.");
      }
    } finally {
      setIsBusy(false);
    }
  };

  const handleLoadExistingProfile = async (event: React.FormEvent) => {
    event.preventDefault();
    const targetId = loadProfileId.trim();
    if (!targetId) {
      setErrorMessage("Enter a profile ID to load an existing profile.");
      return;
    }
    setErrorMessage(null);
    setSuccessMessage(null);
    setFieldErrors({});
    setIsBusy(true);
    try {
      const loaded = await fetchTravelProfile(targetId);
      onProfileChange(loaded.profile);
      setSuccessMessage(`Loaded travel profile '${loaded.profile.profile_id}'.`);
    } catch (err) {
      if (err instanceof TripApiError) {
        setErrorMessage(err.message);
      } else {
        setErrorMessage("Unable to retrieve the requested travel profile.");
      }
    } finally {
      setIsBusy(false);
    }
  };

  const handleSaveUpdates = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!profile) return;

    setErrorMessage(null);
    setSuccessMessage(null);
    const localErrors: Record<string, string> = {};

    const cleanDisplayName = displayName.trim();
    if (cleanDisplayName && cleanDisplayName.length < 2) {
      localErrors.display_name = "Display name must contain at least 2 characters.";
    }

    const parsedMin = budgetMin.trim() === "" ? null : Number(budgetMin);
    const parsedMax = budgetMax.trim() === "" ? null : Number(budgetMax);

    if (parsedMin !== null && (!Number.isFinite(parsedMin) || parsedMin < 0 || parsedMin > 100_000_000)) {
      localErrors["budget_range.min_amount"] = "Minimum budget must be between 0 and 100,000,000.";
    }
    if (parsedMax !== null && (!Number.isFinite(parsedMax) || parsedMax < 0 || parsedMax > 100_000_000)) {
      localErrors["budget_range.max_amount"] = "Maximum budget must be between 0 and 100,000,000.";
    }
    if (
      parsedMin !== null &&
      parsedMax !== null &&
      Number.isFinite(parsedMin) &&
      Number.isFinite(parsedMax) &&
      parsedMax < parsedMin
    ) {
      localErrors["budget_range.max_amount"] =
        "Maximum budget must be greater than or equal to minimum budget.";
    }

    if (Object.keys(localErrors).length > 0) {
      setFieldErrors(localErrors);
      setErrorMessage("Please resolve the highlighted profile validation errors.");
      return;
    }

    const patch: TravelProfileUpdatePayload = {};

    if ((cleanDisplayName || null) !== (profile.display_name ?? null)) {
      patch.display_name = cleanDisplayName || null;
    }
    if (!listsEqual(preferredTravelTypes, profile.preferred_travel_types)) {
      patch.preferred_travel_types = preferredTravelTypes;
    }
    if (!listsEqual(preferredDestinations, profile.preferred_destinations)) {
      patch.preferred_destinations = preferredDestinations;
    }
    const nextCurrency = preferredCurrency === "" ? null : preferredCurrency;
    if (nextCurrency !== (profile.preferred_currency ?? null)) {
      patch.preferred_currency = nextCurrency;
    }

    const origMin = profile.budget_range?.min_amount ?? null;
    const origMax = profile.budget_range?.max_amount ?? null;
    if (parsedMin !== origMin || parsedMax !== origMax) {
      if (parsedMin === null && parsedMax === null) {
        patch.budget_range = null;
      } else {
        patch.budget_range = { min_amount: parsedMin, max_amount: parsedMax };
      }
    }

    if (!listsEqual(preferredTransportModes, profile.preferred_transport_modes)) {
      patch.preferred_transport_modes = preferredTransportModes;
    }

    const nextHotelsBool =
      includeHotelsDefault === "yes" ? true : includeHotelsDefault === "no" ? false : null;
    const nextNotes = accNotes.trim() || null;
    const accPatch: NonNullable<TravelProfileUpdatePayload["accommodation_preferences"]> = {};
    if (!listsEqual(accTypes, profile.accommodation_preferences?.preferred_types ?? [])) {
      accPatch.preferred_types = accTypes;
    }
    if (!listsEqual(accAmenities, profile.accommodation_preferences?.preferred_amenities ?? [])) {
      accPatch.preferred_amenities = accAmenities;
    }
    if (nextHotelsBool !== (profile.accommodation_preferences?.include_hotel_recommendations ?? null)) {
      accPatch.include_hotel_recommendations = nextHotelsBool;
    }
    if (nextNotes !== (profile.accommodation_preferences?.notes ?? null)) {
      accPatch.notes = nextNotes;
    }
    if (Object.keys(accPatch).length > 0) {
      patch.accommodation_preferences = accPatch;
    }

    if (!listsEqual(interests, profile.interests_and_activities)) {
      patch.interests_and_activities = interests;
    }
    if (!listsEqual(dietaryPrefs, profile.dietary_preferences)) {
      patch.dietary_preferences = dietaryPrefs;
    }
    if (!listsEqual(accessibilityPrefs, profile.accessibility_preferences)) {
      patch.accessibility_preferences = accessibilityPrefs;
    }

    const nextPace = tripPace === "" ? null : tripPace;
    if (nextPace !== (profile.preferred_trip_pace ?? null)) {
      patch.preferred_trip_pace = nextPace;
    }
    const nextStyle = travelStyle === "" ? null : travelStyle;
    if (nextStyle !== (profile.travel_style ?? null)) {
      patch.travel_style = nextStyle;
    }

    if (Object.keys(patch).length === 0) {
      setSuccessMessage("Your travel profile is already up to date.");
      setIsEditing(false);
      return;
    }

    setFieldErrors({});
    setIsBusy(true);
    try {
      const updated = await updateTravelProfile(profile.profile_id, patch);
      onProfileChange(updated.profile);
      setSuccessMessage(`Travel profile saved (v${updated.profile.version}).`);
      setIsEditing(false);
    } catch (err) {
      if (err instanceof TripApiError) {
        setErrorMessage(err.message);
        setFieldErrors(err.fieldErrors);
      } else {
        setErrorMessage("Unable to save travel profile updates.");
      }
    } finally {
      setIsBusy(false);
    }
  };

  const handleDeleteProfile = async () => {
    if (!profile) return;
    setErrorMessage(null);
    setSuccessMessage(null);
    setIsBusy(true);
    try {
      await deleteTravelProfile(profile.profile_id);
      onProfileCleared();
      setSuccessMessage("Travel profile deleted.");
    } catch (err) {
      if (err instanceof TripApiError) {
        setErrorMessage(err.message);
      } else {
        setErrorMessage("Unable to delete travel profile.");
      }
    } finally {
      setIsBusy(false);
    }
  };

  if (isLoading) {
    return (
      <main className="tm-planner-stage" data-testid="travel-profile-loading">
        <div className="tm-planner-heading">
          <h2>Your Travel Profile</h2>
          <p>Loading your saved travel preferences...</p>
        </div>
        <Card className="tm-form-card tm-result-card--wide">
          <div className="tm-alert tm-alert--violet" role="status" style={{ marginBottom: 0 }}>
            <Loader2 size={18} className="tm-spin" />
            <span>Retrieving travel profile...</span>
          </div>
        </Card>
      </main>
    );
  }

  const paceLabel =
    options.trip_paces.find((p) => p.value === profile?.preferred_trip_pace)?.label ||
    profile?.preferred_trip_pace ||
    "Not specified";
  const styleLabel =
    options.travel_styles.find((s) => s.value === profile?.travel_style)?.label ||
    profile?.travel_style ||
    "Not specified";
  const profileInitials = (profile?.display_name || "TP")
    .trim()
    .split(/\s+/)
    .slice(0, 2)
    .map((w) => w[0]?.toUpperCase() || "")
    .join("") || "TP";

  return (
    <main className="tm-planner-stage" data-testid="travel-profile-panel">
      <div className="tm-profile-layout">
        {/* Hero Header */}
        <div className="tm-profile-hero">
          <div className="tm-profile-hero__identity">
            <div className="tm-profile-avatar" aria-hidden="true">
              {profileInitials}
            </div>
            <div>
              <div className="tm-planner-hero__eyebrow">
                <User size={14} />
                <span>Personal Travel Identity</span>
              </div>
              <h2>
                {profile ? profile.display_name || "Your Travel Profile" : "Your Travel Profile"}
              </h2>
              <p>
                {profile
                  ? "Your saved preferences automatically personalize recommendations and serve as optional defaults when planning trips."
                  : "Save your persistent travel style, preferred currency, transport, and optional notes."}
              </p>
              {profile && (
                <div className="tm-profile-hero__badges">
                  <span className="tm-hero-pill">ID: {profile.profile_id}</span>
                </div>
              )}
            </div>
          </div>

          {profile && (
            <div className="tm-saved-hero__actions">
              {!isEditing ? (
                <Button
                  type="button"
                  variant="primary"
                  size="sm"
                  onClick={() => {
                    syncDraftFromProfile(profile);
                    setFieldErrors({});
                    setErrorMessage(null);
                    setSuccessMessage(null);
                    setIsEditing(true);
                  }}
                >
                  <Pencil size={14} />
                  Edit Profile
                </Button>
              ) : (
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  onClick={() => {
                    syncDraftFromProfile(profile);
                    setFieldErrors({});
                    setErrorMessage(null);
                    setIsEditing(false);
                  }}
                  disabled={isBusy}
                >
                  <X size={14} />
                  Cancel Editing
                </Button>
              )}
              {onNavigateToPlanner && (
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  onClick={onNavigateToPlanner}
                >
                  Plan a Trip
                  <ArrowRight size={14} />
                </Button>
              )}
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={handleDeleteProfile}
                disabled={isBusy}
              >
                <Trash2 size={14} />
                Delete Profile
              </Button>
            </div>
          )}
        </div>

        <Card className="tm-profile-shell-card">
          {errorMessage && (
            <div className="tm-alert tm-alert--error" role="alert">
              <AlertCircle size={18} style={{ flexShrink: 0, marginTop: 1 }} />
              <span>{errorMessage}</span>
            </div>
          )}

          {successMessage && (
            <div className="tm-alert tm-alert--success" role="status">
              <CheckCircle2 size={18} style={{ flexShrink: 0, marginTop: 1 }} />
              <span>{successMessage}</span>
            </div>
          )}

          {!profile ? (
          <div className="tm-profile-empty" data-testid="travel-profile-empty">
            <div className="tm-profile-empty__header">
              <div className="tm-profile-empty__icon">
                <User size={24} color="#5B46F6" />
              </div>
              <div>
                <h3 className="tm-results-header__title" style={{ fontSize: "1.2rem" }}>
                  No Travel Profile Saved Yet
                </h3>
                <p className="tm-results-header__sub">
                  Initialize a structured travel profile to store your preferred travel types,
                  destinations, budget range, currency, transport modes, accommodation preferences,
                  and optional dietary or accessibility notes. Nothing is invented or filled without
                  your consent.
                </p>
              </div>
            </div>

            <form onSubmit={handleInitializeProfile} className="tm-profile-init-form" noValidate>
              <div className="tm-form-grid">
                <div className="tm-field">
                  <label className="tm-label" htmlFor="tm-profile-init-name">
                    Display Name (optional)
                  </label>
                  <input
                    id="tm-profile-init-name"
                    type="text"
                    className={`tm-input ${fieldErrors.display_name ? "is-error" : ""}`}
                    placeholder="e.g., Aarav Sharma"
                    value={newDisplayName}
                    onChange={(e) => setNewDisplayName(e.target.value)}
                    disabled={isBusy}
                  />
                  {fieldErrors.display_name && (
                    <span className="tm-field-error">{fieldErrors.display_name}</span>
                  )}
                </div>

                <div className="tm-field">
                  <label className="tm-label" htmlFor="tm-profile-init-id">
                    Custom Profile ID (optional)
                  </label>
                  <input
                    id="tm-profile-init-id"
                    type="text"
                    className={`tm-input ${fieldErrors.profile_id ? "is-error" : ""}`}
                    placeholder="Auto-generated if left blank"
                    value={customProfileId}
                    onChange={(e) => setCustomProfileId(e.target.value)}
                    disabled={isBusy}
                  />
                  {fieldErrors.profile_id && (
                    <span className="tm-field-error">{fieldErrors.profile_id}</span>
                  )}
                </div>
              </div>

              <div className="tm-confirm-actions" style={{ marginTop: 16 }}>
                <Button type="submit" variant="primary" disabled={isBusy}>
                  {isBusy ? (
                    <>
                      <Loader2 size={16} className="tm-spin" />
                      Creating Profile...
                    </>
                  ) : (
                    <>
                      <Sparkles size={16} />
                      Create Travel Profile
                    </>
                  )}
                </Button>
              </div>
            </form>

            <form onSubmit={handleLoadExistingProfile} className="tm-nl-resume-bar" noValidate>
              <div className="tm-field" style={{ flex: 1, minWidth: 220 }}>
                <label className="tm-label" htmlFor="tm-profile-load-id">
                  Already have a Profile ID?
                </label>
                <input
                  id="tm-profile-load-id"
                  type="text"
                  className="tm-input"
                  placeholder="Enter saved profile ID (e.g., prof_abc123...)"
                  value={loadProfileId}
                  onChange={(e) => setLoadProfileId(e.target.value)}
                  disabled={isBusy}
                />
              </div>
              <Button type="submit" variant="secondary" disabled={isBusy}>
                <FolderOpen size={15} />
                Load Profile
              </Button>
            </form>
          </div>
        ) : !isEditing ? (
          <div className="tm-profile-view" data-testid="travel-profile-summary">
            <div className="tm-profile-bento">
              {/* Card 1: Identity, Pace & Budget */}
              <div className="tm-profile-view-card">
                <div className="tm-section__header" style={{ marginBottom: 12 }}>
                  <h4 className="tm-section__title">
                    <User size={16} color="#5B46F6" />
                    Identity, Pace &amp; Budget
                  </h4>
                </div>
                <div className="tm-profile-stat-grid">
                  <div className="tm-profile-stat-box">
                    <small>Display Name</small>
                    <strong>{profile.display_name || "Traveler"}</strong>
                  </div>
                  <div className="tm-profile-stat-box">
                    <small>Travel Style</small>
                    <strong>{styleLabel}</strong>
                  </div>
                  <div className="tm-profile-stat-box">
                    <small>Preferred Trip Pace</small>
                    <strong>{paceLabel}</strong>
                  </div>
                  <div className="tm-profile-stat-box">
                    <small>Currency &amp; Budget</small>
                    <strong className="tabular-nums">
                      {profile.preferred_currency || "INR"}
                      {profile.budget_range &&
                      (profile.budget_range.min_amount != null ||
                        profile.budget_range.max_amount != null)
                        ? ` · ${profile.budget_range.min_amount?.toLocaleString() ?? "0"} – ${profile.budget_range.max_amount?.toLocaleString() ?? "∞"}`
                        : " · Flexible"}
                    </strong>
                  </div>
                </div>
              </div>

              {/* Card 2: Travel Types & Destinations */}
              <div className="tm-profile-view-card">
                <div className="tm-section__header" style={{ marginBottom: 12 }}>
                  <h4 className="tm-section__title">
                    <Compass size={16} color="#5B46F6" />
                    Travel Types &amp; Destinations
                  </h4>
                </div>
                <div className="tm-profile-tag-block">
                  <small>Preferred Travel Types</small>
                  {profile.preferred_travel_types.length > 0 ? (
                    <div className="tm-chip-group">
                      {profile.preferred_travel_types.map((t) => (
                        <Badge key={t} variant="violet">
                          {t}
                        </Badge>
                      ))}
                    </div>
                  ) : (
                    <span className="tm-note-text">No travel types selected yet.</span>
                  )}
                </div>
                <div className="tm-profile-tag-block" style={{ marginTop: 12 }}>
                  <small>Saved Destinations</small>
                  {profile.preferred_destinations.length > 0 ? (
                    <div className="tm-chip-group">
                      {profile.preferred_destinations.map((d) => (
                        <Badge key={d} variant="muted">
                          {d}
                        </Badge>
                      ))}
                    </div>
                  ) : (
                    <span className="tm-note-text">No saved destinations yet.</span>
                  )}
                </div>
              </div>

              {/* Card 3: Transport & Accommodation */}
              <div className="tm-profile-view-card">
                <div className="tm-section__header" style={{ marginBottom: 12 }}>
                  <h4 className="tm-section__title">
                    <Hotel size={16} color="#5B46F6" />
                    Transport &amp; Stays
                  </h4>
                </div>
                <div className="tm-profile-stat-grid">
                  <div className="tm-profile-stat-box">
                    <small>Preferred Transport</small>
                    <strong style={{ textTransform: "capitalize" }}>
                      {profile.preferred_transport_modes.length > 0
                        ? profile.preferred_transport_modes.join(", ")
                        : "Flexible"}
                    </strong>
                  </div>
                  <div className="tm-profile-stat-box">
                    <small>Hotel Recommendations</small>
                    <strong>
                      {profile.accommodation_preferences?.include_hotel_recommendations === true
                        ? "Included by default"
                        : profile.accommodation_preferences?.include_hotel_recommendations === false
                        ? "Skipped by default"
                        : "Ask per trip"}
                    </strong>
                  </div>
                </div>
                <div className="tm-profile-tag-block" style={{ marginTop: 12 }}>
                  <small>Accommodation Types &amp; Amenities</small>
                  <div className="tm-chip-group">
                    {(profile.accommodation_preferences?.preferred_types ?? []).map((t) => (
                      <Badge key={t} variant="violet">
                        {t}
                      </Badge>
                    ))}
                    {(profile.accommodation_preferences?.preferred_amenities ?? []).map((a) => (
                      <Badge key={a} variant="muted">
                        {a}
                      </Badge>
                    ))}
                    {(profile.accommodation_preferences?.preferred_types?.length ?? 0) === 0 &&
                      (profile.accommodation_preferences?.preferred_amenities?.length ?? 0) === 0 && (
                        <span className="tm-note-text">No stay preferences saved.</span>
                      )}
                  </div>
                </div>
                {profile.accommodation_preferences?.notes && (
                  <p className="tm-note-text" style={{ marginTop: 8 }}>
                    Notes: {profile.accommodation_preferences.notes}
                  </p>
                )}
              </div>

              {/* Card 4: Interests, Dietary & Accessibility */}
              <div className="tm-profile-view-card">
                <div className="tm-section__header" style={{ marginBottom: 12 }}>
                  <h4 className="tm-section__title">
                    <Heart size={16} color="#5B46F6" />
                    Interests, Dietary &amp; Accessibility
                  </h4>
                </div>
                <div className="tm-profile-tag-block">
                  <small>Interests &amp; Activities</small>
                  {profile.interests_and_activities.length > 0 ? (
                    <div className="tm-chip-group">
                      {profile.interests_and_activities.map((i) => (
                        <Badge key={i} variant="violet">
                          {i}
                        </Badge>
                      ))}
                    </div>
                  ) : (
                    <span className="tm-note-text">No specific activities listed.</span>
                  )}
                </div>
                <div className="tm-profile-tag-block" style={{ marginTop: 12 }}>
                  <small>Dietary &amp; Accessibility</small>
                  <div className="tm-chip-group">
                    {profile.dietary_preferences.map((d) => (
                      <Badge key={d} variant="muted">
                        {d}
                      </Badge>
                    ))}
                    {profile.accessibility_preferences.map((a) => (
                      <Badge key={a} variant="muted">
                        {a}
                      </Badge>
                    ))}
                    {profile.dietary_preferences.length === 0 &&
                      profile.accessibility_preferences.length === 0 && (
                        <span className="tm-note-text">None specified.</span>
                      )}
                  </div>
                </div>
              </div>
            </div>
          </div>
        ) : (
          <form onSubmit={handleSaveUpdates} noValidate data-testid="travel-profile-editor">
            {/* Editor Header */}
            <div className="tm-profile-header">
              <div>
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <h3 className="tm-results-header__title" style={{ fontSize: "1.2rem" }}>
                    Editing: {profile.display_name || "Traveler Preferences"}
                  </h3>
                  <Badge variant="violet">ID: {profile.profile_id}</Badge>
                  {hasUnsavedChanges && <Badge variant="warning">Unsaved changes</Badge>}
                </div>
                <p className="tm-note-text" style={{ marginTop: 4 }}>
                  Update your preferences below and click Save Profile Preferences when ready.
                </p>
              </div>
              <div className="tm-nl-actions">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    syncDraftFromProfile(profile);
                    setFieldErrors({});
                    setErrorMessage(null);
                    setIsEditing(false);
                  }}
                  disabled={isBusy}
                >
                  <X size={14} />
                  Cancel
                </Button>
              </div>
            </div>

            {/* Section 1: Identity, Pace & Travel Style */}
            <div className="tm-section" style={{ marginTop: 18, paddingTop: 18 }}>
              <div className="tm-section__header">
                <h4 className="tm-section__title">
                  <User size={16} color="#5B46F6" />
                  Travel Identity, Pace &amp; Style
                </h4>
              </div>

              <div className="tm-form-grid">
                <div className="tm-field tm-field--full">
                  <label className="tm-label" htmlFor="tm-profile-name">
                    Display Name (optional)
                  </label>
                  <input
                    id="tm-profile-name"
                    type="text"
                    className={`tm-input ${fieldErrors.display_name ? "is-error" : ""}`}
                    placeholder="Optional profile label"
                    value={displayName}
                    onChange={(e) => {
                      setDisplayName(e.target.value);
                      setSuccessMessage(null);
                    }}
                    disabled={isBusy}
                  />
                  {fieldErrors.display_name && (
                    <span className="tm-field-error">{fieldErrors.display_name}</span>
                  )}
                </div>

                <div className="tm-field">
                  <label className="tm-label" htmlFor="tm-profile-pace">
                    Preferred Trip Pace
                  </label>
                  <select
                    id="tm-profile-pace"
                    className="tm-select"
                    value={tripPace}
                    onChange={(e) => {
                      setTripPace(e.target.value as TripPace | "");
                      setSuccessMessage(null);
                    }}
                    disabled={isBusy}
                  >
                    <option value="">Unspecified (choose per trip)</option>
                    {options.trip_paces.map((item) => (
                      <option key={item.value} value={item.value}>
                        {item.label}
                      </option>
                    ))}
                  </select>
                </div>

                <div className="tm-field">
                  <label className="tm-label" htmlFor="tm-profile-style">
                    Travel Style
                  </label>
                  <select
                    id="tm-profile-style"
                    className="tm-select"
                    value={travelStyle}
                    onChange={(e) => {
                      setTravelStyle(e.target.value as TravelStyle | "");
                      setSuccessMessage(null);
                    }}
                    disabled={isBusy}
                  >
                    <option value="">Unspecified (choose per trip)</option>
                    {options.travel_styles.map((item) => (
                      <option key={item.value} value={item.value}>
                        {item.label}
                      </option>
                    ))}
                  </select>
                </div>
              </div>
            </div>

            {/* Section 2: Travel Types & Preferred Destinations */}
            <div className="tm-section">
              <div className="tm-section__header">
                <h4 className="tm-section__title">
                  <Compass size={16} color="#5B46F6" />
                  Preferred Travel Types &amp; Destinations
                </h4>
              </div>

              <div className="tm-form-grid">
                <div className="tm-field tm-field--full">
                  <div className="tm-label">
                    <span>Preferred Travel Types</span>
                    <span style={{ color: "var(--color-text-secondary)", fontWeight: 500 }}>
                      {preferredTravelTypes.length} selected
                    </span>
                  </div>
                  <div className="tm-chip-group" role="group" aria-label="Preferred Travel Types">
                    {options.travel_preferences.map((pref) => {
                      const selected = preferredTravelTypes.includes(pref);
                      return (
                        <button
                          key={pref}
                          type="button"
                          className={`tm-chip ${selected ? "is-selected" : ""}`}
                          aria-pressed={selected}
                          onClick={() => toggleTravelType(pref)}
                          disabled={isBusy}
                        >
                          {pref}
                        </button>
                      );
                    })}
                  </div>
                </div>

                <div className="tm-field tm-field--full">
                  <TagListEditor
                    id="tm-profile-destinations"
                    label="Preferred Destinations"
                    placeholder="Add a destination (e.g., Goa, Kyoto, Lisbon)"
                    items={preferredDestinations}
                    onChange={(next) => {
                      setPreferredDestinations(next);
                      setSuccessMessage(null);
                    }}
                    error={fieldErrors.preferred_destinations}
                    disabled={isBusy}
                  />
                </div>
              </div>
            </div>

            {/* Section 3: Budget Range & Currency */}
            <div className="tm-section">
              <div className="tm-section__header">
                <h4 className="tm-section__title">
                  <Wallet size={16} color="#5B46F6" />
                  Budget Range &amp; Currency
                </h4>
              </div>

              <div className="tm-form-grid">
                <div className="tm-field">
                  <label className="tm-label" htmlFor="tm-profile-currency">
                    Preferred Currency
                  </label>
                  <select
                    id="tm-profile-currency"
                    className="tm-select"
                    value={preferredCurrency}
                    onChange={(e) => {
                      setPreferredCurrency(e.target.value as CurrencyCode | "");
                      setSuccessMessage(null);
                    }}
                    disabled={isBusy}
                  >
                    <option value="">No saved currency default</option>
                    {options.currencies.map((code) => (
                      <option key={code} value={code}>
                        {code}
                      </option>
                    ))}
                  </select>
                </div>

                <div className="tm-field">
                  <label className="tm-label" htmlFor="tm-profile-budget-min">
                    Typical Budget Range (optional)
                  </label>
                  <div className="tm-profile-budget-pair">
                    <input
                      id="tm-profile-budget-min"
                      type="number"
                      min={0}
                      step="any"
                      className={`tm-input tabular-nums ${
                        fieldErrors["budget_range.min_amount"] ? "is-error" : ""
                      }`}
                      placeholder="Min budget"
                      value={budgetMin}
                      onChange={(e) => {
                        setBudgetMin(e.target.value);
                        setSuccessMessage(null);
                      }}
                      disabled={isBusy}
                    />
                    <span className="tm-note-text" style={{ margin: 0 }}>
                      to
                    </span>
                    <input
                      id="tm-profile-budget-max"
                      type="number"
                      min={0}
                      step="any"
                      aria-label="Maximum Budget"
                      className={`tm-input tabular-nums ${
                        fieldErrors["budget_range.max_amount"] ? "is-error" : ""
                      }`}
                      placeholder="Max budget"
                      value={budgetMax}
                      onChange={(e) => {
                        setBudgetMax(e.target.value);
                        setSuccessMessage(null);
                      }}
                      disabled={isBusy}
                    />
                  </div>
                  {(fieldErrors["budget_range.min_amount"] ||
                    fieldErrors["budget_range.max_amount"]) && (
                    <span className="tm-field-error">
                      {fieldErrors["budget_range.max_amount"] ??
                        fieldErrors["budget_range.min_amount"]}
                    </span>
                  )}
                </div>
              </div>
            </div>

            {/* Section 4: Transport & Accommodation */}
            <div className="tm-section">
              <div className="tm-section__header">
                <h4 className="tm-section__title">
                  <TrainFront size={16} color="#5B46F6" />
                  Transport &amp; Accommodation Preferences
                </h4>
              </div>

              <div className="tm-form-grid">
                <div className="tm-field tm-field--full">
                  <div className="tm-label">
                    <span>Preferred Transport Modes</span>
                    <span style={{ color: "var(--color-text-secondary)", fontWeight: 500 }}>
                      {preferredTransportModes.length} selected
                    </span>
                  </div>
                  <div className="tm-chip-group" role="group" aria-label="Preferred Transport Modes">
                    {options.transport_preferences.map((opt) => {
                      const selected = preferredTransportModes.includes(opt.value);
                      return (
                        <button
                          key={opt.value}
                          type="button"
                          className={`tm-chip ${selected ? "is-selected" : ""}`}
                          aria-pressed={selected}
                          onClick={() => toggleTransportMode(opt.value)}
                          disabled={isBusy}
                        >
                          {opt.label}
                        </button>
                      );
                    })}
                  </div>
                </div>

                <div className="tm-field">
                  <label className="tm-label" htmlFor="tm-profile-hotels-default">
                    <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                      <Hotel size={14} color="#5B46F6" /> Hotel Recommendations Default
                    </span>
                  </label>
                  <select
                    id="tm-profile-hotels-default"
                    className="tm-select"
                    value={includeHotelsDefault}
                    onChange={(e) => {
                      setIncludeHotelsDefault(e.target.value as "unset" | "yes" | "no");
                      setSuccessMessage(null);
                    }}
                    disabled={isBusy}
                  >
                    <option value="unset">Unspecified (decide per trip)</option>
                    <option value="yes">Include hotel recommendations by default</option>
                    <option value="no">Skip hotel recommendations by default</option>
                  </select>
                </div>

                <div className="tm-field">
                  <div className="tm-label">
                    <span>Accommodation Types</span>
                    <span style={{ color: "var(--color-text-secondary)", fontWeight: 500 }}>
                      {accTypes.length} selected
                    </span>
                  </div>
                  <div className="tm-chip-group" role="group" aria-label="Accommodation Types">
                    {SUGGESTED_ACCOMMODATION_TYPES.map((typeLabel) => {
                      const selected = accTypes.includes(typeLabel);
                      return (
                        <button
                          key={typeLabel}
                          type="button"
                          className={`tm-chip ${selected ? "is-selected" : ""}`}
                          aria-pressed={selected}
                          onClick={() => toggleAccommodationType(typeLabel)}
                          disabled={isBusy}
                        >
                          {typeLabel}
                        </button>
                      );
                    })}
                  </div>
                </div>

                <div className="tm-field">
                  <TagListEditor
                    id="tm-profile-amenities"
                    label="Preferred Amenities"
                    placeholder="e.g., Breakfast included, Free Wi-Fi"
                    items={accAmenities}
                    onChange={(next) => {
                      setAccAmenities(next);
                      setSuccessMessage(null);
                    }}
                    disabled={isBusy}
                  />
                </div>

                <div className="tm-field">
                  <label className="tm-label" htmlFor="tm-profile-acc-notes">
                    Accommodation Notes (optional)
                  </label>
                  <textarea
                    id="tm-profile-acc-notes"
                    className="tm-textarea"
                    rows={2}
                    placeholder="e.g., Quiet neighborhood near transit"
                    value={accNotes}
                    onChange={(e) => {
                      setAccNotes(e.target.value);
                      setSuccessMessage(null);
                    }}
                    disabled={isBusy}
                  />
                </div>
              </div>
            </div>

            {/* Section 5: Interests, Dietary & Accessibility */}
            <div className="tm-section">
              <div className="tm-section__header">
                <h4 className="tm-section__title">
                  <Heart size={16} color="#5B46F6" />
                  Interests, Dietary &amp; Accessibility (Optional)
                </h4>
              </div>

              <div className="tm-form-grid">
                <div className="tm-field tm-field--full">
                  <TagListEditor
                    id="tm-profile-interests"
                    label="Interests & Activity Categories"
                    placeholder="e.g., Museums, Street food, Hiking"
                    items={interests}
                    onChange={(next) => {
                      setInterests(next);
                      setSuccessMessage(null);
                    }}
                    disabled={isBusy}
                  />
                </div>

                <div className="tm-field">
                  <TagListEditor
                    id="tm-profile-dietary"
                    label="Dietary Preferences (voluntary)"
                    placeholder="e.g., Vegetarian, Vegan, Halal"
                    items={dietaryPrefs}
                    helperText="Saved only when voluntarily added by you."
                    onChange={(next) => {
                      setDietaryPrefs(next);
                      setSuccessMessage(null);
                    }}
                    disabled={isBusy}
                  />
                </div>

                <div className="tm-field">
                  <TagListEditor
                    id="tm-profile-accessibility"
                    label="Accessibility Preferences (voluntary)"
                    placeholder="e.g., Step-free access, Minimal walking"
                    items={accessibilityPrefs}
                    helperText="Saved only when voluntarily added by you."
                    onChange={(next) => {
                      setAccessibilityPrefs(next);
                      setSuccessMessage(null);
                    }}
                    disabled={isBusy}
                  />
                </div>
              </div>
            </div>

            {/* Footer Save Actions */}
            <div className="tm-profile-footer">
              <div className="tm-note-text" style={{ display: "inline-flex", alignItems: "center", gap: 6, margin: 0 }}>
                <ShieldCheck size={15} color="#5B46F6" />
                <span>Preferences personalize recommendations and default trip inputs.</span>
              </div>
              <div className="tm-nl-actions">
                {hasUnsavedChanges && (
                  <Button
                    type="button"
                    variant="outline"
                    onClick={() => {
                      syncDraftFromProfile(profile);
                      setFieldErrors({});
                      setErrorMessage(null);
                    }}
                    disabled={isBusy}
                  >
                    Discard Changes
                  </Button>
                )}
                <Button type="submit" variant="primary" disabled={isBusy}>
                  {isBusy ? (
                    <>
                      <Loader2 size={16} className="tm-spin" />
                      Saving...
                    </>
                  ) : (
                    <>
                      <Save size={16} />
                      Save Profile Preferences
                    </>
                  )}
                </Button>
              </div>
            </div>
          </form>
        )}
        </Card>
      </div>
    </main>
  );
};

