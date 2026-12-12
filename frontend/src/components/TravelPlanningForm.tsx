import React, { useEffect, useMemo, useState } from "react";
import {
  AlertCircle,
  ArrowLeftRight,
  ArrowRight,
  Building2,
  Bus,
  Calendar,
  Compass,
  Loader2,
  MapPin,
  Plane,
  Plus,
  Route,
  Sparkles,
  TrainFront,
  User,
  Users,
  Wallet,
  X,
} from "lucide-react";
import {
  executeTripModification,
  fetchTravelFormOptions,
  fetchTravelPlanById,
  submitTravelPlanRequest,
  TripApiError,
} from "../services/api";
import type {
  ClarificationSessionResponse,
  CurrencyCode,
  TransportPreference,
  TravelPlanRequestPayload,
  TravelPlanResponse,
  TripLineageResponse,
  TripModificationHistoryEntry,
  TripModificationResponse,
  UserTravelProfile,
} from "../types/trip";
import {
  mergeProfileIntoFormDraft,
  profileHasAnySavedPreferences,
  type PlannerDraftDirtyMap,
} from "../utils/profileContext";
import { TripPlanResults } from "./TripPlanResults";
import { Badge } from "./ui/Badge";
import { Button } from "./ui/Button";
import { Card } from "./ui/Card";
import { formatPlaceWithCode } from "../utils/journeyOverview";

const DEFAULT_CURRENCIES: CurrencyCode[] = ["INR", "USD", "EUR", "GBP", "AED"];

const DEFAULT_PREFERENCES: string[] = [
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
];

const DEFAULT_TRANSPORTS: Array<{ value: TransportPreference; label: string }> = [
  { value: "any", label: "Any (Flight / Train / Bus)" },
  { value: "flight", label: "Flight" },
  { value: "train", label: "Train" },
  { value: "bus", label: "Bus" },
];

const CURRENCY_SYMBOLS: Record<CurrencyCode, string> = {
  INR: "₹",
  USD: "$",
  EUR: "€",
  GBP: "£",
  AED: "AED",
};

function getTodayIso(): string {
  const now = new Date();
  const offset = now.getTimezoneOffset();
  const local = new Date(now.getTime() - offset * 60_000);
  return local.toISOString().slice(0, 10);
}

interface TravelPlanningFormProps {
  defaultInputMode?: "form" | "chat";
  activeProfile?: UserTravelProfile | null;
  useProfileContext?: boolean;
  onToggleProfileContext?: (enabled: boolean) => void;
  onOpenProfile?: () => void;
  externalTripLineage?: TripLineageResponse | null;
  externalClarificationSession?: ClarificationSessionResponse | null;
  externalDestinationSuggestion?: { destination: string; nonce: number } | null;
  onTripCreated?: (plan: TravelPlanResponse) => void;
  onTripModified?: (result: TripModificationResponse) => void;
}

const CITY_SUGGESTIONS = [
  "Delhi (DEL)",
  "Mumbai (BOM)",
  "Bengaluru (BLR)",
  "Goa (GOI)",
  "Jaipur (JAI)",
  "Manali",
  "Udaipur",
  "Kochi",
  "Bali",
  "Kyoto",
  "Dubai",
  "London",
];

const QUICK_DESTINATIONS = ["Goa", "Jaipur", "Manali", "Bali"];

export const TravelPlanningForm: React.FC<TravelPlanningFormProps> = ({
  activeProfile = null,
  useProfileContext = true,
  onToggleProfileContext,
  onOpenProfile,
  externalTripLineage = null,
  externalClarificationSession = null,
  externalDestinationSuggestion = null,
  onTripCreated,
  onTripModified,
}) => {
  const todayIso = useMemo(() => getTodayIso(), []);

  const [currencies, setCurrencies] = useState<CurrencyCode[]>(DEFAULT_CURRENCIES);
  const [preferenceOptions, setPreferenceOptions] = useState<string[]>(DEFAULT_PREFERENCES);
  const [transportOptions, setTransportOptions] = useState(DEFAULT_TRANSPORTS);

  const [source, setSource] = useState("");
  const [destination, setDestination] = useState("");
  const [departureDate, setDepartureDate] = useState("");
  const [returnDate, setReturnDate] = useState("");
  const [travelers, setTravelers] = useState("2");
  const [totalBudget, setTotalBudget] = useState("");
  const [currency, setCurrency] = useState<CurrencyCode>("INR");
  const [selectedPreferences, setSelectedPreferences] = useState<string[]>([]);
  const [transportPreference, setTransportPreference] = useState<TransportPreference>("any");
  const [includeHotels, setIncludeHotels] = useState(true);
  const [mustVisitPlaces, setMustVisitPlaces] = useState<string[]>([]);
  const [mustVisitInput, setMustVisitInput] = useState("");
  const [dirtyFields, setDirtyFields] = useState<PlannerDraftDirtyMap>({});
  const [profileNotice, setProfileNotice] = useState<string | null>(null);

  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [formBannerError, setFormBannerError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [isModifyingForm, setIsModifyingForm] = useState(false);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [tripVersions, setTripVersions] = useState<TravelPlanResponse[]>(
    () => externalTripLineage?.versions ?? []
  );
  const [activeRequestId, setActiveRequestId] = useState<string | null>(
    () => externalTripLineage?.active_request_id ?? null
  );
  const [modificationHistory, setModificationHistory] = useState<TripModificationHistoryEntry[]>(
    () => externalTripLineage?.modification_history ?? []
  );

  useEffect(() => {
    if (!externalTripLineage) return;
    setTripVersions(externalTripLineage.versions);
    setActiveRequestId(externalTripLineage.active_request_id);
    setModificationHistory(externalTripLineage.modification_history);
    setFormBannerError(null);
    setIsModifyingForm(false);
  }, [externalTripLineage]);

  useEffect(() => {
    if (!externalClarificationSession) return;
    setTripVersions([]);
    setActiveRequestId(null);
    setIsModifyingForm(false);
  }, [externalClarificationSession]);

  useEffect(() => {
    if (!externalDestinationSuggestion) return;
    setTripVersions([]);
    setActiveRequestId(null);
    setIsModifyingForm(false);
    setDestination(externalDestinationSuggestion.destination);
    setDirtyFields((prev) => ({ ...prev, destination: true }));
    clearFieldError("destination");
    setProfileNotice(
      `Selected '${externalDestinationSuggestion.destination}' from Personalized Recommendations.`
    );
  }, [externalDestinationSuggestion]);

  const planResult = useMemo(() => {
    if (tripVersions.length === 0) return null;
    return (
      tripVersions.find((v) => v.request_id === activeRequestId) ??
      tripVersions[tripVersions.length - 1]
    );
  }, [tripVersions, activeRequestId]);

  const activeVersionNumber = useMemo(() => {
    if (!planResult) return 1;
    const idx = tripVersions.findIndex((v) => v.request_id === planResult.request_id);
    return idx >= 0 ? idx + 1 : 1;
  }, [tripVersions, planResult]);

  useEffect(() => {
    let active = true;
    fetchTravelFormOptions()
      .then((opts) => {
        if (!active) return;
        if (opts.currencies?.length) setCurrencies(opts.currencies);
        if (opts.travel_preferences?.length) setPreferenceOptions(opts.travel_preferences);
        if (opts.transport_preferences?.length) setTransportOptions(opts.transport_preferences);
      })
      .catch(() => {
        // Fallback defaults remain active if metadata endpoint is unreachable on initial mount
      });
    return () => {
      active = false;
    };
  }, []);

  const clearFieldError = (field: string) => {
    setFieldErrors((prev) => {
      if (!prev[field]) return prev;
      const next = { ...prev };
      delete next[field];
      return next;
    });
  };

  const markFieldDirty = (field: keyof PlannerDraftDirtyMap) => {
    setDirtyFields((prev) => (prev[field] ? prev : { ...prev, [field]: true }));
  };

  const togglePreference = (pref: string) => {
    clearFieldError("travel_preferences");
    markFieldDirty("selectedPreferences");
    setSelectedPreferences((prev) =>
      prev.includes(pref) ? prev.filter((item) => item !== pref) : [...prev, pref]
    );
  };

  const hasSavedProfile = useMemo(
    () => profileHasAnySavedPreferences(activeProfile),
    [activeProfile]
  );

  const handleApplyProfileDefaults = () => {
    if (!activeProfile) return;
    const { nextDraft, appliedFields } = mergeProfileIntoFormDraft(
      {
        destination,
        currency,
        selectedPreferences,
        transportPreference,
        includeHotels,
      },
      activeProfile,
      dirtyFields
    );
    setCurrency(nextDraft.currency);
    setSelectedPreferences(nextDraft.selectedPreferences);
    setTransportPreference(nextDraft.transportPreference);
    setIncludeHotels(nextDraft.includeHotels);

    if (appliedFields.length > 0) {
      setProfileNotice(
        `Applied saved profile defaults to empty/unedited fields (${appliedFields.join(", ")}). Your manual entries remain unchanged.`
      );
    } else {
      setProfileNotice(
        "No empty preference fields needed updating — your current entries take priority."
      );
    }
  };

  const validateClientSide = (): Record<string, string> => {
    const errors: Record<string, string> = {};
    const trimmedSource = source.trim();
    const trimmedDestination = destination.trim();

    if (trimmedSource.length < 2) {
      errors.source = "Enter a valid origin city or airport (at least 2 characters).";
    }
    if (trimmedDestination.length < 2) {
      errors.destination = "Enter a valid destination city or airport (at least 2 characters).";
    } else if (
      trimmedSource.length >= 2 &&
      trimmedSource.toLowerCase() === trimmedDestination.toLowerCase()
    ) {
      errors.destination = "Destination must be different from the source city or airport.";
    }

    if (!departureDate) {
      errors.departure_date = "Select a departure date.";
    } else if (departureDate < todayIso) {
      errors.departure_date = "Departure date cannot be in the past.";
    }

    if (!returnDate) {
      errors.return_date = "Select a return date.";
    } else if (departureDate && returnDate < departureDate) {
      errors.return_date = "Return date must not precede departure date.";
    }

    const parsedTravelers = Number(travelers);
    if (!Number.isInteger(parsedTravelers) || parsedTravelers < 1 || parsedTravelers > 20) {
      errors.travelers = "Enter a whole number of travelers between 1 and 20.";
    }

    if (totalBudget.trim() !== "") {
      const parsedBudget = Number(totalBudget);
      if (!Number.isFinite(parsedBudget) || parsedBudget < 0 || parsedBudget > 100_000_000) {
        errors.total_budget = "Budget must be between 0 and 100,000,000.";
      }
    }

    return errors;
  };

  const handleSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setFormBannerError(null);

    const clientErrors = validateClientSide();
    if (Object.keys(clientErrors).length > 0) {
      setFieldErrors(clientErrors);
      setFormBannerError("Please review the highlighted fields before submitting.");
      return;
    }

    setFieldErrors({});
    setIsSubmitting(true);

    const pendingPlaces = mustVisitInput
      .split(",")
      .map((item) => item.trim())
      .filter(Boolean);
    const finalMustVisitPlaces = [...mustVisitPlaces];
    for (const candidate of pendingPlaces) {
      if (
        finalMustVisitPlaces.length < 20 &&
        !finalMustVisitPlaces.some((p) => p.toLowerCase() === candidate.toLowerCase())
      ) {
        finalMustVisitPlaces.push(candidate);
      }
    }
    if (pendingPlaces.length > 0) {
      setMustVisitPlaces(finalMustVisitPlaces);
      setMustVisitInput("");
    }

    const payload: TravelPlanRequestPayload = {
      source: source.trim(),
      destination: destination.trim(),
      departure_date: departureDate,
      return_date: returnDate,
      travelers: Number(travelers),
      total_budget: totalBudget.trim() === "" ? null : Number(totalBudget),
      currency,
      travel_preferences: selectedPreferences,
      transport_preference: transportPreference,
      include_hotel_recommendations: includeHotels,
      must_visit_places: finalMustVisitPlaces,
    };

    try {
      if (isModifyingForm && planResult) {
        const modResult = await executeTripModification(planResult.request_id, {
          confirmed: true,
          modified_request: payload,
          message: "Updated trip parameters via planning form.",
        });
        if (modResult.updated_plan) {
          handleModificationComplete(modResult);
          setIsModifyingForm(false);
        } else {
          setFormBannerError(
            modResult.clarification_question?.question ||
              modResult.conflicting_instructions?.[0] ||
              "Unable to update this trip. Please review the details and try again."
          );
        }
        return;
      }

      const response = await submitTravelPlanRequest(
        payload,
        activeProfile?.profile_id ?? null,
        useProfileContext
      );
      setTripVersions([response]);
      setActiveRequestId(response.request_id);
      setModificationHistory([]);
      setIsModifyingForm(false);
      onTripCreated?.(response);
    } catch (error) {
      if (isModifyingForm) {
        if (error instanceof TripApiError) {
          setFormBannerError(error.message);
          if (Object.keys(error.fieldErrors).length > 0) {
            setFieldErrors(error.fieldErrors);
          }
        } else {
          setFormBannerError("An unexpected error occurred while updating your trip.");
        }
        return;
      }

      if (error instanceof TripApiError) {
        if (error.partialResponse) {
          setTripVersions([error.partialResponse]);
          setActiveRequestId(error.partialResponse.request_id);
          setIsModifyingForm(false);
          onTripCreated?.(error.partialResponse);
        } else {
          setTripVersions([]);
          setActiveRequestId(null);
        }
        setModificationHistory([]);
        setFormBannerError(error.message);
        if (Object.keys(error.fieldErrors).length > 0) {
          setFieldErrors(error.fieldErrors);
        }
      } else {
        setTripVersions([]);
        setActiveRequestId(null);
        setModificationHistory([]);
        setFormBannerError("An unexpected error occurred while submitting your travel plan.");
      }
    } finally {
      setIsSubmitting(false);
    }
  };

  const populateFormFromRequest = (req: TravelPlanRequestPayload) => {
    setSource(req.source);
    setDestination(req.destination);
    setDepartureDate(req.departure_date);
    setReturnDate(req.return_date);
    setTravelers(String(req.travelers));
    setTotalBudget(req.total_budget != null ? String(req.total_budget) : "");
    setCurrency(req.currency);
    setSelectedPreferences(req.travel_preferences);
    setTransportPreference(req.transport_preference);
    setIncludeHotels(req.include_hotel_recommendations);
    setMustVisitPlaces(req.must_visit_places ?? []);
    setMustVisitInput("");
    setFieldErrors({});
    setFormBannerError(null);
  };

  const handleEnterModifyMode = () => {
    if (!planResult) return;
    populateFormFromRequest(planResult.normalized_request);
    setIsModifyingForm(true);
  };

  const handlePlanNewTrip = () => {
    setTripVersions([]);
    setActiveRequestId(null);
    setModificationHistory([]);
    setIsModifyingForm(false);
    setFormBannerError(null);
    setFieldErrors({});
  };

  const handleRefreshTrip = async (requestId: string) => {
    setIsRefreshing(true);
    setFormBannerError(null);
    try {
      const updated = await fetchTravelPlanById(requestId);
      setTripVersions((prev) =>
        prev.some((item) => item.request_id === updated.request_id)
          ? prev.map((item) => (item.request_id === updated.request_id ? updated : item))
          : [...prev, updated]
      );
      setActiveRequestId(updated.request_id);
    } catch (error) {
      if (error instanceof TripApiError) {
        setFormBannerError(error.message);
      } else {
        setFormBannerError("Unable to refresh the saved trip plan.");
      }
    } finally {
      setIsRefreshing(false);
    }
  };

  const handleModificationComplete = (modResult: TripModificationResponse) => {
    if (modResult.updated_plan) {
      const newPlan = modResult.updated_plan;
      setTripVersions((prev) =>
        prev.some((v) => v.request_id === newPlan.request_id) ? prev : [...prev, newPlan]
      );
      setActiveRequestId(newPlan.request_id);
    }
    if (modResult.modification_history) {
      setModificationHistory(modResult.modification_history);
    }
    onTripModified?.(modResult);
  };

  const handleSelectVersion = (requestId: string) => {
    setActiveRequestId(requestId);
  };

  const showPlannerCard = !isSubmitting && (!planResult || isModifyingForm);

  const computedTripDays = useMemo(() => {
    if (!departureDate || !returnDate) return null;
    const start = new Date(`${departureDate}T00:00:00`);
    const end = new Date(`${returnDate}T00:00:00`);
    const diff = Math.round((end.getTime() - start.getTime()) / (1000 * 60 * 60 * 24)) + 1;
    return Number.isFinite(diff) && diff > 0 ? diff : null;
  }, [departureDate, returnDate]);

  const handleSwapCities = () => {
    const prevSource = source;
    const prevDest = destination;
    setSource(prevDest);
    setDestination(prevSource);
    markFieldDirty("destination");
    clearFieldError("source");
    clearFieldError("destination");
  };

  const quickRoutes = [
    { from: "Delhi", to: "Goa", tag: "Beach · 4–5d" },
    { from: "Bengaluru", to: "Manali", tag: "Mountains · 5d" },
    { from: "Mumbai", to: "Jaipur", tag: "Heritage · 3d" },
    { from: "Delhi", to: "Rishikesh", tag: "Adventure · 3d" },
  ];

  const getTransportIcon = (value: TransportPreference) => {
    if (value === "flight") return <Plane size={16} />;
    if (value === "train") return <TrainFront size={16} />;
    if (value === "bus") return <Bus size={16} />;
    return <Route size={16} />;
  };

  return (
    <section className="tm-planner-stage" id="plan-trip-section">
      <div className="tm-planner-stage__backdrop" aria-hidden="true" />

      {showPlannerCard && (
        <div className="tm-planner-layout">
          {/* Full-width Hero Banner */}
          <div className="tm-planner-hero">
            <div className="tm-planner-hero__copy">
              <div className="tm-planner-hero__eyebrow">
                <Sparkles size={14} />
                <span>
                  {isModifyingForm
                    ? `Modifying Trip Plan · Version ${activeVersionNumber}`
                    : "AI-Powered Multi-Agent Planner"}
                </span>
              </div>
              <h2>{isModifyingForm ? "Modify Your Trip" : "Plan Your Next Trip"}</h2>
              <p>
                {isModifyingForm
                  ? "Update your route, dates, transport, or preferences to generate a new version."
                  : "Combine live flights, trains, verified stays, and day-wise itineraries in one seamless plan."}
              </p>
            </div>
            <div className="tm-planner-hero__pills">
              <span className="tm-hero-pill">
                <Plane size={14} /> Live Fares
              </span>
              <span className="tm-hero-pill">
                <Building2 size={14} /> Verified Stays
              </span>
              <span className="tm-hero-pill">
                <Compass size={14} /> Smart Itinerary
              </span>
            </div>
          </div>

          <div className="tm-planner-workspace">
            {/* Left Primary Form Card */}
            <Card className="tm-form-card tm-form-card--wide">
              {isModifyingForm && (
                <div
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    gap: 12,
                    marginBottom: 18,
                    paddingBottom: 14,
                    borderBottom: "1px solid var(--color-border-subtle)",
                    flexWrap: "wrap",
                  }}
                >
                  <Badge variant="violet">Modifying Trip Plan (Version {activeVersionNumber})</Badge>
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    onClick={() => {
                      setIsModifyingForm(false);
                      setFormBannerError(null);
                      setFieldErrors({});
                    }}
                  >
                    Back to Results
                  </Button>
                </div>
              )}

              {formBannerError && (
                <div className="tm-alert tm-alert--error" role="alert">
                  <AlertCircle size={18} style={{ flexShrink: 0, marginTop: 1 }} />
                  <span>{formBannerError}</span>
                </div>
              )}

              <form onSubmit={handleSubmit} noValidate>
                <div className="tm-form-section-title">
                  <span>1</span>
                  <div>
                    <strong>Route, Dates &amp; Travelers</strong>
                    <p>Choose your origin, destination, travel window, and optional budget cap.</p>
                  </div>
                </div>

                <div className="tm-form-grid tm-form-grid--route">
                  {/* Source */}
                  <div className="tm-field">
                    <label className="tm-label" htmlFor="tm-source">
                      <span>From<span className="tm-required-star" aria-label="Mandatory field" title="Mandatory field">*</span></span>
                    </label>
                    <div className="tm-input-wrap">
                      <span className="tm-input-icon">
                        <MapPin size={16} />
                      </span>
                      <input
                        id="tm-source"
                        name="source"
                        type="text"
                        list="tm-city-suggestions"
                        className={`tm-input tm-input--with-icon ${fieldErrors.source ? "is-error" : ""}`}
                        placeholder="e.g., Delhi (DEL)"
                        value={source}
                        onChange={(e) => {
                          setSource(e.target.value);
                          clearFieldError("source");
                        }}
                      />
                    </div>
                    {fieldErrors.source && <span className="tm-field-error">{fieldErrors.source}</span>}
                  </div>

                  {/* Swap Button */}
                  <div className="tm-swap-wrap">
                    <button
                      type="button"
                      className="tm-swap-btn"
                      onClick={handleSwapCities}
                      title="Swap origin and destination"
                      aria-label="Swap origin and destination"
                    >
                      <ArrowLeftRight size={15} />
                    </button>
                  </div>

                  {/* Destination */}
                  <div className="tm-field">
                    <label className="tm-label" htmlFor="tm-destination">
                      <span>To<span className="tm-required-star" aria-label="Mandatory field" title="Mandatory field">*</span></span>
                    </label>
                    <div className="tm-input-wrap">
                      <span className="tm-input-icon">
                        <MapPin size={16} />
                      </span>
                      <input
                        id="tm-destination"
                        name="destination"
                        type="text"
                        list="tm-city-suggestions"
                        className={`tm-input tm-input--with-icon ${
                          fieldErrors.destination ? "is-error" : ""
                        }`}
                        placeholder="e.g., Goa (GOI)"
                        value={destination}
                        onChange={(e) => {
                          setDestination(e.target.value);
                          markFieldDirty("destination");
                          clearFieldError("destination");
                        }}
                      />
                    </div>
                    {fieldErrors.destination && (
                      <span className="tm-field-error">{fieldErrors.destination}</span>
                    )}
                  </div>
                </div>

                <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", marginTop: 10, marginBottom: 18 }}>
                  <span style={{ fontSize: "0.75rem", color: "var(--color-text-secondary)", fontWeight: 600 }}>
                    Popular:
                  </span>
                  {QUICK_DESTINATIONS.map((city) => (
                    <button
                      key={city}
                      type="button"
                      className={`tm-chip ${destination.toLowerCase() === city.toLowerCase() ? "is-selected" : ""}`}
                      style={{ padding: "4px 11px", fontSize: "0.75rem" }}
                      onClick={() => {
                        setDestination(city);
                        markFieldDirty("destination");
                        clearFieldError("destination");
                      }}
                    >
                      {city}
                    </button>
                  ))}
                </div>

                <datalist id="tm-city-suggestions">
                  {CITY_SUGGESTIONS.map((city) => (
                    <option key={city} value={city} />
                  ))}
                </datalist>

                <div className="tm-form-grid">
                  {/* Departure Date */}
                  <div className="tm-field">
                    <label className="tm-label" htmlFor="tm-departure">
                      <span>Departure Date<span className="tm-required-star" aria-label="Mandatory field" title="Mandatory field">*</span></span>
                    </label>
                    <div className="tm-input-wrap">
                      <span className="tm-input-icon">
                        <Calendar size={16} />
                      </span>
                      <input
                        id="tm-departure"
                        name="departure_date"
                        type="date"
                        min={todayIso}
                        className={`tm-input tm-input--with-icon ${
                          fieldErrors.departure_date ? "is-error" : ""
                        }`}
                        value={departureDate}
                        onChange={(e) => {
                          setDepartureDate(e.target.value);
                          clearFieldError("departure_date");
                          clearFieldError("return_date");
                        }}
                      />
                    </div>
                    {fieldErrors.departure_date && (
                      <span className="tm-field-error">{fieldErrors.departure_date}</span>
                    )}
                  </div>

                  {/* Return Date */}
                  <div className="tm-field">
                    <label className="tm-label" htmlFor="tm-return">
                      <span>Return Date<span className="tm-required-star" aria-label="Mandatory field" title="Mandatory field">*</span></span>
                    </label>
                    <div className="tm-input-wrap">
                      <span className="tm-input-icon">
                        <Calendar size={16} />
                      </span>
                      <input
                        id="tm-return"
                        name="return_date"
                        type="date"
                        min={departureDate || todayIso}
                        className={`tm-input tm-input--with-icon ${
                          fieldErrors.return_date ? "is-error" : ""
                        }`}
                        value={returnDate}
                        onChange={(e) => {
                          setReturnDate(e.target.value);
                          clearFieldError("return_date");
                        }}
                      />
                    </div>
                    {fieldErrors.return_date && (
                      <span className="tm-field-error">{fieldErrors.return_date}</span>
                    )}
                  </div>

                  {/* Travelers */}
                  <div className="tm-field">
                    <label className="tm-label" htmlFor="tm-travelers">
                      <span>Travelers<span className="tm-required-star" aria-label="Mandatory field" title="Mandatory field">*</span></span>
                    </label>
                    <div className="tm-input-wrap">
                      <span className="tm-input-icon">
                        <Users size={16} />
                      </span>
                      <input
                        id="tm-travelers"
                        name="travelers"
                        type="number"
                        min={1}
                        max={20}
                        step={1}
                        className={`tm-input tm-input--with-icon tabular-nums ${
                          fieldErrors.travelers ? "is-error" : ""
                        }`}
                        value={travelers}
                        onChange={(e) => {
                          setTravelers(e.target.value);
                          clearFieldError("travelers");
                        }}
                      />
                    </div>
                    {fieldErrors.travelers && (
                      <span className="tm-field-error">{fieldErrors.travelers}</span>
                    )}
                  </div>

                  {/* Total Budget + Currency */}
                  <div className="tm-field">
                    <label className="tm-label" htmlFor="tm-budget">
                      <span>Budget (Total, optional)</span>
                      <span style={{ color: "var(--color-text-secondary)", fontWeight: 500 }}>
                        {currency}
                      </span>
                    </label>
                    <div className="tm-budget-group">
                      <select
                        id="tm-currency"
                        name="currency"
                        aria-label="Budget Currency"
                        className="tm-select"
                        value={currency}
                        onChange={(e) => {
                          setCurrency(e.target.value as CurrencyCode);
                          markFieldDirty("currency");
                          clearFieldError("currency");
                        }}
                      >
                        {currencies.map((code) => (
                          <option key={code} value={code}>
                            {code} ({CURRENCY_SYMBOLS[code] ?? code})
                          </option>
                        ))}
                      </select>
                      <div className="tm-input-wrap">
                        <span className="tm-input-icon">
                          <Wallet size={16} />
                        </span>
                        <input
                          id="tm-budget"
                          name="total_budget"
                          type="number"
                          min={0}
                          step="any"
                          className={`tm-input tm-input--with-icon tabular-nums ${
                            fieldErrors.total_budget ? "is-error" : ""
                          }`}
                          placeholder="Optional (e.g., 50000)"
                          value={totalBudget}
                          onChange={(e) => {
                            setTotalBudget(e.target.value);
                            clearFieldError("total_budget");
                          }}
                        />
                      </div>
                    </div>
                    {fieldErrors.total_budget ? (
                      <span className="tm-field-error">{fieldErrors.total_budget}</span>
                    ) : (
                      <span className="tm-note-text" style={{ marginTop: 4 }}>
                        Optional — live quotes still appear without a budget cap.
                      </span>
                    )}
                  </div>
                </div>

                <div className="tm-form-section-title" style={{ marginTop: 24 }}>
                  <span>2</span>
                  <div>
                    <strong>Transport, Stays &amp; Interests</strong>
                    <p>Pick how you want to travel and tailor your itinerary vibe.</p>
                  </div>
                </div>

                <div className="tm-form-grid">
                  {/* Transport Preference */}
                  <div className="tm-field tm-field--full">
                    <label className="tm-label" htmlFor="tm-transport">
                      <span>Transport Preference<span className="tm-required-star" aria-label="Mandatory field" title="Mandatory field">*</span></span>
                    </label>
                    <div className="tm-transport-cards" role="radiogroup" aria-label="Transport Preference">
                      {transportOptions.map((opt) => {
                        const active = transportPreference === opt.value;
                        return (
                          <button
                            key={opt.value}
                            type="button"
                            role="radio"
                            aria-checked={active}
                            className={`tm-transport-card ${active ? "is-active" : ""}`}
                            onClick={() => {
                              setTransportPreference(opt.value);
                              markFieldDirty("transportPreference");
                              clearFieldError("transport_preference");
                            }}
                          >
                            <span className="tm-transport-card__icon">{getTransportIcon(opt.value)}</span>
                            <span className="tm-transport-card__label">{opt.label}</span>
                          </button>
                        );
                      })}
                    </div>
                    <select
                      id="tm-transport"
                      name="transport_preference"
                      aria-hidden="true"
                      tabIndex={-1}
                      className="tm-sr-select"
                      value={transportPreference}
                      onChange={(e) => {
                        setTransportPreference(e.target.value as TransportPreference);
                        markFieldDirty("transportPreference");
                        clearFieldError("transport_preference");
                      }}
                    >
                      {transportOptions.map((opt) => (
                        <option key={opt.value} value={opt.value}>
                          {opt.label}
                        </option>
                      ))}
                    </select>
                    {fieldErrors.transport_preference && (
                      <span className="tm-field-error">{fieldErrors.transport_preference}</span>
                    )}
                  </div>

                  {/* Travel Preferences */}
                  <div className="tm-field tm-field--full">
                    <div className="tm-label">
                      <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                        <Compass size={15} color="#5B46F6" /> Travel Preferences (optional)
                      </span>
                      <span style={{ color: "var(--color-text-secondary)", fontWeight: 500 }}>
                        {selectedPreferences.length > 0
                          ? `${selectedPreferences.length} selected`
                          : "Optional · auto-matched by destination"}
                      </span>
                    </div>
                    <div
                      className={`tm-chip-group ${fieldErrors.travel_preferences ? "is-error" : ""}`}
                      role="group"
                      aria-label="Travel Preferences"
                    >
                      {preferenceOptions.map((pref) => {
                        const selected = selectedPreferences.includes(pref);
                        return (
                          <button
                            key={pref}
                            type="button"
                            className={`tm-chip ${selected ? "is-selected" : ""}`}
                            aria-pressed={selected}
                            onClick={() => togglePreference(pref)}
                          >
                            {pref}
                          </button>
                        );
                      })}
                    </div>
                    {fieldErrors.travel_preferences ? (
                      <span className="tm-field-error">{fieldErrors.travel_preferences}</span>
                    ) : (
                      <span className="tm-note-text" style={{ marginTop: 6 }}>
                        Leave blank to get destination highlights automatically, or pick styles to tailor your plan.
                      </span>
                    )}
                  </div>

                  {/* Must-Visit Famous Places (Optional) */}
                  <div className="tm-field tm-field--full">
                    <div className="tm-must-visit-header">
                      <label htmlFor="tm-must-visit" className="tm-must-visit-label">
                        <MapPin size={15} color="#5B46F6" />
                        Must-Visit Places (Optional)
                      </label>
                      {mustVisitPlaces.length > 0 && (
                        <span className="tm-must-visit-count">
                          {mustVisitPlaces.length} added
                        </span>
                      )}
                    </div>
                    <div className="tm-must-visit-row">
                      <input
                        id="tm-must-visit"
                        type="text"
                        className="tm-input"
                        placeholder="e.g., Hawa Mahal, Amber Fort (press Enter or Add)"
                        value={mustVisitInput}
                        onChange={(e) => setMustVisitInput(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter") {
                            e.preventDefault();
                            const items = mustVisitInput
                              .split(",")
                              .map((s) => s.trim())
                              .filter(Boolean);
                            if (items.length === 0) return;
                            setMustVisitPlaces((prev) => {
                              const next = [...prev];
                              for (const item of items) {
                                if (
                                  next.length < 20 &&
                                  !next.some((p) => p.toLowerCase() === item.toLowerCase())
                                ) {
                                  next.push(item);
                                }
                              }
                              return next;
                            });
                            setMustVisitInput("");
                          }
                        }}
                      />
                      <button
                        type="button"
                        className="tm-must-visit-add-btn"
                        onClick={() => {
                          const items = mustVisitInput
                            .split(",")
                            .map((s) => s.trim())
                            .filter(Boolean);
                          if (items.length === 0) return;
                          setMustVisitPlaces((prev) => {
                            const next = [...prev];
                            for (const item of items) {
                              if (
                                next.length < 20 &&
                                !next.some((p) => p.toLowerCase() === item.toLowerCase())
                              ) {
                                next.push(item);
                              }
                            }
                            return next;
                          });
                          setMustVisitInput("");
                        }}
                      >
                        <Plus size={15} />
                        Add
                      </button>
                    </div>
                    {mustVisitPlaces.length > 0 && (
                      <div className="tm-must-visit-chips" role="list" aria-label="Must-visit places">
                        {mustVisitPlaces.map((place) => (
                          <span key={place} role="listitem" className="tm-must-visit-chip">
                            <MapPin size={12} color="#5B46F6" />
                            <span>{place}</span>
                            <button
                              type="button"
                              aria-label={`Remove ${place}`}
                              className="tm-must-visit-chip-remove"
                              onClick={() =>
                                setMustVisitPlaces((prev) => prev.filter((p) => p !== place))
                              }
                            >
                              <X size={12} />
                            </button>
                          </span>
                        ))}
                      </div>
                    )}
                    <span className="tm-note-text" style={{ marginTop: 6 }}>
                      Add any famous landmarks or custom spots you want covered — we&apos;ll schedule them into your day-wise itinerary.
                    </span>
                  </div>

                  {/* Hotel Recommendation Toggle */}
                  <div className="tm-field tm-field--full">
                    <label className="tm-stay-toggle-card" htmlFor="tm-hotels">
                      <input
                        id="tm-hotels"
                        name="include_hotel_recommendations"
                        type="checkbox"
                        className="tm-checkbox"
                        checked={includeHotels}
                        onChange={(e) => {
                          setIncludeHotels(e.target.checked);
                          markFieldDirty("includeHotels");
                        }}
                      />
                      <div>
                        <strong>Include Hotel &amp; Stay Recommendations</strong>
                        <span>Discover verified hotels and stays with real nightly pricing where available.</span>
                      </div>
                    </label>
                  </div>

                  {/* Submit CTA */}
                  <div className="tm-field tm-field--full" style={{ marginTop: 6 }}>
                    <Button type="submit" variant="primary" fullWidth disabled={isSubmitting}>
                      {isSubmitting ? (
                        <>
                          <Loader2 size={18} className="tm-spin" />
                          {isModifyingForm ? "Updating Your Trip..." : "Planning Your Trip..."}
                        </>
                      ) : (
                        <>
                          {isModifyingForm ? "Update & Re-Plan Trip" : "Generate Trip Plan"}
                          <Sparkles size={17} />
                        </>
                      )}
                    </Button>
                  </div>
                </div>
              </form>
            </Card>

            {/* Right Sidebar: Live Summary, Profile Context & Quick Routes */}
            <aside className="tm-planner-sidebar">
              <div className="tm-summary-preview-card">
                <div className="tm-summary-preview-card__head">
                  <span className="tm-summary-preview-card__eyebrow">Live Trip Blueprint</span>
                  <div className="tm-summary-preview-card__route">
                    <span>{source.trim() ? formatPlaceWithCode(source) : "Origin"}</span>
                    <ArrowRight size={16} />
                    <span>{destination.trim() ? formatPlaceWithCode(destination) : "Destination"}</span>
                  </div>
                </div>

                <div className="tm-summary-preview-card__grid">
                  <div>
                    <small>Schedule</small>
                    <strong>
                      {departureDate && returnDate
                        ? `${computedTripDays ? `${computedTripDays} days` : "Custom"}`
                        : "Select dates"}
                    </strong>
                    <span>
                      {departureDate || "—"} {returnDate ? `→ ${returnDate}` : ""}
                    </span>
                  </div>
                  <div>
                    <small>Travelers</small>
                    <strong>{travelers || "1"} Traveler(s)</strong>
                    <span>{includeHotels ? "With Stays" : "Transport Only"}</span>
                  </div>
                  <div>
                    <small>Budget</small>
                    <strong>
                      {totalBudget.trim()
                        ? `${CURRENCY_SYMBOLS[currency] ?? currency} ${Number(totalBudget).toLocaleString()}`
                        : "Flexible"}
                    </strong>
                    <span>{currency}</span>
                  </div>
                  <div>
                    <small>Transport</small>
                    <strong style={{ textTransform: "capitalize" }}>{transportPreference}</strong>
                    <span>
                      {selectedPreferences.length > 0
                        ? `${selectedPreferences.length} vibe(s)`
                        : "Auto highlights"}
                      {mustVisitPlaces.length > 0 ? ` • ${mustVisitPlaces.length} must-visit` : ""}
                    </span>
                  </div>
                </div>
              </div>

              {activeProfile && hasSavedProfile ? (
                <div className="tm-profile-context-bar" data-testid="planner-profile-context-bar">
                  <div className="tm-profile-context-bar__top">
                    <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                      <User size={15} color="#5B46F6" />
                      <strong style={{ fontSize: "0.875rem" }}>
                        Travel Profile Context
                        {activeProfile.display_name ? `: ${activeProfile.display_name}` : ""}
                      </strong>
                      <Badge variant={useProfileContext ? "violet" : "muted"}>
                        {useProfileContext ? "Active" : "Paused"}
                      </Badge>
                    </div>
                    <div className="tm-nl-actions">
                      {onToggleProfileContext && (
                        <label className="tm-checkbox-row" style={{ fontSize: "0.78rem" }}>
                          <input
                            type="checkbox"
                            className="tm-checkbox"
                            checked={useProfileContext}
                            onChange={(e) => onToggleProfileContext(e.target.checked)}
                          />
                          <span>Use context</span>
                        </label>
                      )}
                    </div>
                  </div>

                  <div className="tm-profile-context-bar__meta">
                    {activeProfile.preferred_currency && (
                      <span>Currency: {activeProfile.preferred_currency}</span>
                    )}
                    {activeProfile.preferred_travel_types.length > 0 && (
                      <span>Types: {activeProfile.preferred_travel_types.join(", ")}</span>
                    )}
                    {activeProfile.preferred_trip_pace && (
                      <span>Pace: {activeProfile.preferred_trip_pace}</span>
                    )}
                    {activeProfile.travel_style && (
                      <span>Style: {activeProfile.travel_style}</span>
                    )}
                    {activeProfile.dietary_preferences.length > 0 && (
                      <span>Dietary: {activeProfile.dietary_preferences.join(", ")}</span>
                    )}
                    {activeProfile.accessibility_preferences.length > 0 && (
                      <span>Accessibility: {activeProfile.accessibility_preferences.join(", ")}</span>
                    )}
                  </div>

                  <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 10 }}>
                    {useProfileContext && (
                      <Button
                        type="button"
                        variant="secondary"
                        size="sm"
                        onClick={handleApplyProfileDefaults}
                      >
                        Apply Profile Defaults
                      </Button>
                    )}
                    {onOpenProfile && (
                      <Button type="button" variant="outline" size="sm" onClick={onOpenProfile}>
                        Edit Profile
                      </Button>
                    )}
                  </div>

                  {useProfileContext &&
                    activeProfile.preferred_destinations.length > 0 && (
                      <div className="tm-profile-context-bar__chips">
                        <span className="tm-note-text" style={{ margin: 0 }}>
                          Saved destinations:
                        </span>
                        {activeProfile.preferred_destinations.map((dest) => (
                          <button
                            key={dest}
                            type="button"
                            className="tm-chip"
                            style={{ padding: "3px 9px", fontSize: "0.75rem" }}
                            onClick={() => {
                              setDestination(dest);
                              clearFieldError("destination");
                              markFieldDirty("destination");
                              setProfileNotice(`Selected destination '${dest}' from Travel Profile.`);
                            }}
                          >
                            {dest}
                          </button>
                        ))}
                      </div>
                    )}

                  {profileNotice && (
                    <p className="tm-note-text" style={{ marginTop: 6, color: "var(--color-brand-primary)" }}>
                      {profileNotice}
                    </p>
                  )}
                </div>
              ) : (
                onOpenProfile && (
                  <Card className="tm-sidebar-card">
                    <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6 }}>
                      <User size={15} color="#5B46F6" />
                      <strong style={{ fontSize: "0.9rem" }}>Personalize with a Profile</strong>
                    </div>
                    <p className="tm-note-text" style={{ margin: "0 0 12px" }}>
                      Save your preferred currency, transport mode, and interests to auto-fill future trips.
                    </p>
                    <Button type="button" variant="secondary" size="sm" onClick={onOpenProfile}>
                      Set Up Travel Profile
                    </Button>
                  </Card>
                )
              )}

              <Card className="tm-sidebar-card">
                <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 10 }}>
                  <Sparkles size={15} color="#5B46F6" />
                  <strong style={{ fontSize: "0.9rem" }}>Quick Route Ideas</strong>
                </div>
                <div className="tm-quick-routes-list">
                  {quickRoutes.map((r) => (
                    <button
                      key={`${r.from}-${r.to}`}
                      type="button"
                      className="tm-quick-route-btn"
                      onClick={() => {
                        setSource(r.from);
                        setDestination(r.to);
                        markFieldDirty("destination");
                        clearFieldError("source");
                        clearFieldError("destination");
                      }}
                    >
                      <span>
                        <strong>{r.from}</strong> → <strong>{r.to}</strong>
                      </span>
                      <small>{r.tag}</small>
                    </button>
                  ))}
                </div>
              </Card>
            </aside>
          </div>
        </div>
      )}

      {/* Loading Shimmer while Planning or Modifying */}
      {isSubmitting && (
        <div style={{ marginTop: 20 }}>
          <Card className="tm-result-card tm-result-card--wide">
            <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 16 }}>
              <Loader2 size={18} className="tm-spin" color="#5B46F6" />
              <strong>
                {isModifyingForm
                  ? "Updating your itinerary, transport options, stays & budget..."
                  : "Crafting your personalized itinerary, transport options, stays & budget..."}
              </strong>
            </div>
            <div className="tm-skeleton" style={{ height: 120, marginBottom: 16 }} />
            <div className="tm-summary-kpi-grid">
              <div className="tm-skeleton" style={{ height: 68 }} />
              <div className="tm-skeleton" style={{ height: 68 }} />
              <div className="tm-skeleton" style={{ height: 68 }} />
              <div className="tm-skeleton" style={{ height: 68 }} />
            </div>
          </Card>
        </div>
      )}

      {/* Structured Multi-Agent Workflow Results (shown alone unless modifying) */}
      {!isSubmitting && planResult && !isModifyingForm && (
        <TripPlanResults
          planResult={planResult}
          isRefreshing={isRefreshing}
          onRefreshTrip={handleRefreshTrip}
          versions={tripVersions}
          activeVersionNumber={activeVersionNumber}
          originalRequestId={tripVersions[0]?.request_id}
          modificationHistory={modificationHistory}
          onSelectVersion={handleSelectVersion}
          onModificationComplete={handleModificationComplete}
          onHistoryLoaded={setModificationHistory}
          onRequestModifyForm={handleEnterModifyMode}
          onPlanNewTrip={handlePlanNewTrip}
        />
      )}
    </section>
  );
};

