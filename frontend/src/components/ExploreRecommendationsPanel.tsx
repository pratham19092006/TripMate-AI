import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  ArrowRight,
  Building2,
  Compass,
  ExternalLink,
  Loader2,
  MapPin,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  User,
  Wallet,
} from "lucide-react";
import {
  fetchPersonalizedRecommendations,
  TripApiError,
} from "../services/api";
import {
  buildDestinationLandmarkQuery,
  fetchDynamicStopThumbnail,
  resolveDestinationVisual,
} from "../utils/destinationMedia";
import type {
  CurrencyCode,
  RecommendationRequestPayload,
  RecommendationResponse,
  TravelStyle,
  UserTravelProfile,
} from "../types/trip";
import { Badge, type BadgeVariant } from "./ui/Badge";
import { Button } from "./ui/Button";
import { Card } from "./ui/Card";

const PREFERENCE_OPTIONS: string[] = [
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

const STYLE_OPTIONS: Array<{ value: TravelStyle; label: string }> = [
  { value: "budget", label: "Budget-conscious" },
  { value: "mid_range", label: "Mid-range" },
  { value: "luxury", label: "Luxury" },
  { value: "backpacking", label: "Backpacking" },
  { value: "family", label: "Family" },
  { value: "solo", label: "Solo" },
];

const CURRENCY_OPTIONS: CurrencyCode[] = ["INR", "USD", "EUR", "GBP", "AED"];

function matchBadgeVariant(score: number): BadgeVariant {
  if (score >= 70) return "success";
  if (score >= 45) return "violet";
  return "warning";
}

const DestinationBannerMedia: React.FC<{
  destination: string;
  countryOrRegion?: string | null;
  previouslyVisited?: boolean;
  matchScore: number;
}> = ({ destination, countryOrRegion, previouslyVisited, matchScore }) => {
  const visual = resolveDestinationVisual(destination);
  const [dynamicUrl, setDynamicUrl] = useState<string | null>(visual.imageUrl);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setFailed(false);
    if (visual.imageUrl) {
      setDynamicUrl(visual.imageUrl);
      return;
    }
    const landmarkQuery = buildDestinationLandmarkQuery(destination, countryOrRegion);
    fetchDynamicStopThumbnail(landmarkQuery, destination).then((url) => {
      if (!cancelled && url) {
        setDynamicUrl(url);
      }
    });
    return () => {
      cancelled = true;
    };
  }, [destination, countryOrRegion, visual.imageUrl]);

  return (
    <div
      className="tm-explore-dest-card__media"
      style={{ background: visual.gradient }}
    >
      {dynamicUrl && !failed && (
        <img
          src={dynamicUrl}
          alt={visual.alt}
          loading="lazy"
          onError={() => setFailed(true)}
        />
      )}
      <div className="tm-explore-dest-card__scrim" />
      <div className="tm-explore-dest-card__media-top">
        {previouslyVisited && <Badge variant="muted">Previously Visited</Badge>}
        <Badge variant={matchBadgeVariant(matchScore)}>{matchScore}% Match</Badge>
      </div>
      <div className="tm-explore-dest-card__media-title">
        <strong>{destination}</strong>
        {countryOrRegion && <span>{countryOrRegion}</span>}
      </div>
    </div>
  );
};

function suitabilityVariant(status: string): BadgeVariant {
  if (status === "aligned") return "success";
  if (status === "caution") return "warning";
  return "muted";
}

interface ExploreRecommendationsPanelProps {
  activeProfile: UserTravelProfile | null;
  initialResponse?: RecommendationResponse | null;
  initialLoading?: boolean;
  initialError?: string | null;
  onSelectDestinationForTrip: (destination: string) => void;
  onNavigateToProfile: () => void;
}

export const ExploreRecommendationsPanel: React.FC<ExploreRecommendationsPanelProps> = ({
  activeProfile,
  initialResponse = null,
  initialLoading = false,
  initialError = null,
  onSelectDestinationForTrip,
  onNavigateToProfile,
}) => {
  const [destinationOverride, setDestinationOverride] = useState("");
  const [budgetOverride, setBudgetOverride] = useState("");
  const [currencyOverride, setCurrencyOverride] = useState<CurrencyCode | "">("");
  const [styleOverride, setStyleOverride] = useState<TravelStyle | "">("");
  const [prefOverrides, setPrefOverrides] = useState<string[]>([]);

  const [result, setResult] = useState<RecommendationResponse | null>(initialResponse);
  const [isLoading, setIsLoading] = useState<boolean>(initialLoading);
  const [errorMessage, setErrorMessage] = useState<string | null>(initialError);
  const hasManualOverrideRun = useRef<boolean>(false);
  const fetchedProfileIdRef = useRef<string | null>(
    initialResponse ? activeProfile?.profile_id ?? null : null
  );

  useEffect(() => {
    if (hasManualOverrideRun.current) return;
    setResult(initialResponse);
    setIsLoading(initialLoading);
    setErrorMessage(initialError);
    if (initialResponse && activeProfile?.profile_id) {
      fetchedProfileIdRef.current = activeProfile.profile_id;
    }
  }, [activeProfile?.profile_id, initialResponse, initialLoading, initialError]);

  const runRecommendations = useCallback(
    async (overrides?: {
      destination?: string;
      budget?: string;
      currency?: CurrencyCode | "";
      style?: TravelStyle | "";
      prefs?: string[];
    }) => {
      const destVal = (overrides?.destination ?? destinationOverride).trim();
      const budgetRaw = (overrides?.budget ?? budgetOverride).trim();
      const currVal = overrides?.currency ?? currencyOverride;
      const styleVal = overrides?.style ?? styleOverride;
      const prefsVal = overrides?.prefs ?? prefOverrides;

      const hasOverrides = Boolean(
        destVal || budgetRaw !== "" || currVal || styleVal || prefsVal.length > 0
      );
      hasManualOverrideRun.current = hasOverrides;

      const payload: RecommendationRequestPayload = {
        ...(activeProfile ? { profile_id: activeProfile.profile_id } : {}),
        ...(destVal ? { destination: destVal } : {}),
        ...(budgetRaw !== "" && Number.isFinite(Number(budgetRaw))
          ? { budget_amount: Number(budgetRaw) }
          : {}),
        ...(currVal ? { currency: currVal } : {}),
        ...(styleVal ? { travel_style: styleVal } : {}),
        ...(prefsVal.length > 0 ? { travel_preferences: prefsVal } : {}),
        include_activities: true,
        include_accommodations: true,
      };

      setIsLoading(true);
      setErrorMessage(null);
      try {
        const res = await fetchPersonalizedRecommendations(payload);
        setResult(res);
      } catch (err) {
        setErrorMessage(
          err instanceof TripApiError
            ? err.message
            : "Unable to load personalized recommendations."
        );
      } finally {
        setIsLoading(false);
      }
    },
    [
      activeProfile,
      destinationOverride,
      budgetOverride,
      currencyOverride,
      styleOverride,
      prefOverrides,
    ]
  );

  useEffect(() => {
    if (initialResponse !== null || initialLoading || initialError !== null) return;
    if (!activeProfile) {
      fetchedProfileIdRef.current = null;
      return;
    }
    if (hasManualOverrideRun.current) return;
    if (fetchedProfileIdRef.current === activeProfile.profile_id) return;
    fetchedProfileIdRef.current = activeProfile.profile_id;
    void runRecommendations({
      destination: "",
      budget: "",
      currency: "",
      style: "",
      prefs: [],
    });
  }, [activeProfile, initialResponse, initialLoading, initialError, runRecommendations]);

  const togglePrefOverride = (pref: string) => {
    setPrefOverrides((prev) =>
      prev.includes(pref) ? prev.filter((item) => item !== pref) : [...prev, pref]
    );
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (budgetOverride.trim() !== "") {
      const parsed = Number(budgetOverride);
      if (!Number.isFinite(parsed) || parsed < 0 || parsed > 100_000_000) {
        setErrorMessage("Budget amount must be between 0 and 100,000,000.");
        return;
      }
    }
    await runRecommendations();
  };

  const handleResetOverrides = () => {
    setDestinationOverride("");
    setBudgetOverride("");
    setCurrencyOverride("");
    setStyleOverride("");
    setPrefOverrides([]);
    setErrorMessage(null);
    if (activeProfile) {
      runRecommendations({
        destination: "",
        budget: "",
        currency: "",
        style: "",
        prefs: [],
      });
    } else {
      setResult(null);
    }
  };

  return (
    <main className="tm-planner-stage" data-testid="explore-recommendations-panel">
      <div className="tm-explore-layout">
        <div className="tm-explore-hero">
          <div className="tm-explore-hero__copy">
            <div className="tm-planner-hero__eyebrow">
              <Compass size={14} />
              <span>Personalized Travel Discovery</span>
            </div>
            <h2>Explore Personalized Recommendations</h2>
            <p>
              Discover top-matched destinations, real-world attractions, stays, and style-budget
              compatibility tailored to your profile and preferences.
            </p>
          </div>
          <div className="tm-planner-hero__pills">
            <span className="tm-hero-pill">
              <Sparkles size={14} /> Smart Matching
            </span>
            <span className="tm-hero-pill">
              <MapPin size={14} /> Real Places
            </span>
            <span className="tm-hero-pill">
              <ShieldCheck size={14} /> Budget &amp; Style Fit
            </span>
          </div>
        </div>

        {/* Override & Context Controls */}
        <Card className="tm-explore-filter-card">
          <div className="tm-profile-header" style={{ marginBottom: 16 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
              <Compass size={18} color="#5B46F6" />
              <h3 className="tm-results-header__title" style={{ fontSize: "1.125rem", margin: 0 }}>
                Recommendation Context
              </h3>
              {activeProfile ? (
                <Badge variant="violet">
                  Profile: {activeProfile.display_name || activeProfile.profile_id}
                </Badge>
              ) : (
                <Badge variant="muted">No active profile (using request inputs only)</Badge>
              )}
            </div>
            {!activeProfile && (
              <Button type="button" variant="secondary" size="sm" onClick={onNavigateToProfile}>
                <User size={14} />
                Set Up Travel Profile
              </Button>
            )}
          </div>

          <form onSubmit={handleSubmit} noValidate>
            <div className="tm-explore-form-grid">
              <div className="tm-field">
                <label className="tm-label" htmlFor="tm-rec-destination">
                  Destination Focus (optional override)
                </label>
                <div className="tm-input-wrap">
                  <span className="tm-input-icon">
                    <MapPin size={15} />
                  </span>
                  <input
                    id="tm-rec-destination"
                    type="text"
                    className="tm-input tm-input--with-icon"
                    placeholder="e.g., Goa, Kyoto, Lisbon"
                    value={destinationOverride}
                    onChange={(e) => setDestinationOverride(e.target.value)}
                    disabled={isLoading}
                  />
                </div>
              </div>

              <div className="tm-field">
                <label className="tm-label" htmlFor="tm-rec-style">
                  Travel Style (optional override)
                </label>
                <select
                  id="tm-rec-style"
                  className="tm-select"
                  value={styleOverride}
                  onChange={(e) => setStyleOverride(e.target.value as TravelStyle | "")}
                  disabled={isLoading}
                >
                  <option value="">Use saved profile / flexible</option>
                  {STYLE_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </div>

              <div className="tm-field">
                <label className="tm-label" htmlFor="tm-rec-budget">
                  Trip Budget Override (optional)
                </label>
                <div className="tm-budget-group">
                  <select
                    aria-label="Recommendation Currency"
                    className="tm-select"
                    value={currencyOverride}
                    onChange={(e) => setCurrencyOverride(e.target.value as CurrencyCode | "")}
                    disabled={isLoading}
                  >
                    <option value="">Profile currency</option>
                    {CURRENCY_OPTIONS.map((c) => (
                      <option key={c} value={c}>
                        {c}
                      </option>
                    ))}
                  </select>
                  <div className="tm-input-wrap">
                    <span className="tm-input-icon">
                      <Wallet size={15} />
                    </span>
                    <input
                      id="tm-rec-budget"
                      type="number"
                      min={0}
                      step="any"
                      className="tm-input tm-input--with-icon tabular-nums"
                      placeholder="Override budget amount"
                      value={budgetOverride}
                      onChange={(e) => setBudgetOverride(e.target.value)}
                      disabled={isLoading}
                    />
                  </div>
                </div>
              </div>

              <div className="tm-field tm-explore-form-grid__full">
                <div className="tm-label">
                  <span>Travel Preferences Override (current selections take priority)</span>
                  <span style={{ color: "var(--color-text-secondary)", fontWeight: 500 }}>
                    {prefOverrides.length > 0 ? `${prefOverrides.length} selected` : "Using profile"}
                  </span>
                </div>
                <div className="tm-chip-group" role="group" aria-label="Recommendation Preferences">
                  {PREFERENCE_OPTIONS.map((pref) => {
                    const selected = prefOverrides.includes(pref);
                    return (
                      <button
                        key={pref}
                        type="button"
                        className={`tm-chip ${selected ? "is-selected" : ""}`}
                        aria-pressed={selected}
                        onClick={() => togglePrefOverride(pref)}
                        disabled={isLoading}
                      >
                        {pref}
                      </button>
                    );
                  })}
                </div>
              </div>
            </div>

            <div className="tm-confirm-actions" style={{ marginTop: 18 }}>
              <Button type="submit" variant="primary" disabled={isLoading}>
                {isLoading ? (
                  <>
                    <Loader2 size={16} className="tm-spin" />
                    Finding Recommendations...
                  </>
                ) : (
                  <>
                    <Sparkles size={16} />
                    Generate Recommendations
                  </>
                )}
              </Button>
              {(destinationOverride ||
                budgetOverride ||
                currencyOverride ||
                styleOverride ||
                prefOverrides.length > 0) && (
                <Button
                  type="button"
                  variant="outline"
                  onClick={handleResetOverrides}
                  disabled={isLoading}
                >
                  <RefreshCw size={14} />
                  Reset Overrides
                </Button>
              )}
            </div>
          </form>

          {errorMessage && (
            <div className="tm-alert tm-alert--error" role="alert" style={{ marginTop: 16, marginBottom: 0 }}>
              <AlertCircle size={18} style={{ flexShrink: 0, marginTop: 1 }} />
              <span>{errorMessage}</span>
            </div>
          )}

          {isLoading && (
            <div className="tm-alert tm-alert--violet" role="status" style={{ marginTop: 16, marginBottom: 0 }}>
              <Loader2 size={18} className="tm-spin" />
              <span>Computing personalized scores &amp; discovering real-world Geoapify places...</span>
            </div>
          )}
        </Card>

        {/* No Result Yet / Empty Guide */}
        {!result && !isLoading && !errorMessage && (
          <Card className="tm-explore-section-card">
            <div className="tm-empty-state" data-testid="explore-initial-empty">
              <p style={{ margin: "0 0 12px" }}>
                Select one or more travel preferences above (or configure a Travel Profile) and click{" "}
                <strong>Generate Recommendations</strong> to see scored destinations, real-world
                attractions, accommodations, and budget/style compatibility.
              </p>
              {!activeProfile && (
                <Button type="button" variant="secondary" size="sm" onClick={onNavigateToProfile}>
                  Create Travel Profile
                </Button>
              )}
            </div>
          </Card>
        )}

        {/* Structured Recommendation Output */}
        {result && !isLoading && (
          <div className="tm-explore-results-stack" data-testid="explore-results">
            {result.status === "insufficient_data" ? (
              <Card className="tm-explore-section-card">
                <div className="tm-empty-state" data-testid="explore-insufficient-data">
                  <h3 className="tm-results-header__title" style={{ fontSize: "1.15rem", marginBottom: 6 }}>
                    Not Enough Personalization Signals Yet
                  </h3>
                  <p style={{ margin: "0 0 12px" }}>
                    {result.insufficient_data_reasons[0] ||
                      "Add preferences to your Travel Profile or select preferences above."}
                  </p>
                  {result.sufficiency.missing_signals.length > 0 && (
                    <p className="tm-note-text" style={{ marginBottom: 12 }}>
                      Helpful signals to add: {result.sufficiency.missing_signals.join(", ")}.
                    </p>
                  )}
                  <Button type="button" variant="primary" size="sm" onClick={onNavigateToProfile}>
                    Update Travel Profile
                  </Button>
                </div>
              </Card>
            ) : (
              <>
                {/* 1. Travel-Style & Budget Suitability */}
                <Card className="tm-explore-section-card">
                  <div className="tm-section__header" style={{ marginBottom: 14 }}>
                    <h3 className="tm-section__title" style={{ fontSize: "1.125rem" }}>
                      <ShieldCheck size={18} color="#5B46F6" />
                      Travel-Style &amp; Budget Compatibility
                    </h3>
                    <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                      <Badge variant={suitabilityVariant(result.suitability_assessment.status)}>
                        {result.suitability_assessment.status.toUpperCase()}
                      </Badge>
                      {result.suitability_assessment.compatibility_score !== null &&
                        result.suitability_assessment.compatibility_score !== undefined && (
                          <Badge variant="violet">
                            {result.suitability_assessment.compatibility_score}% Compatible
                          </Badge>
                        )}
                    </div>
                  </div>

                  <div className="tm-explore-kpi-grid">
                    <div className="tm-stat-tile tm-explore-stat-tile">
                      <div className="tm-stat-tile__label">Budget Fit</div>
                      <div className="tm-stat-tile__value" style={{ fontSize: "0.875rem", fontWeight: 500 }}>
                        {result.suitability_assessment.budget_suitability}
                      </div>
                    </div>
                    <div className="tm-stat-tile tm-explore-stat-tile">
                      <div className="tm-stat-tile__label">Travel Style</div>
                      <div className="tm-stat-tile__value" style={{ fontSize: "0.875rem", fontWeight: 500 }}>
                        {result.suitability_assessment.travel_style_summary}
                      </div>
                    </div>
                    <div className="tm-stat-tile tm-explore-stat-tile">
                      <div className="tm-stat-tile__label">Trip Pace</div>
                      <div className="tm-stat-tile__value" style={{ fontSize: "0.875rem", fontWeight: 500 }}>
                        {result.suitability_assessment.pace_summary}
                      </div>
                    </div>
                    <div className="tm-stat-tile tm-explore-stat-tile">
                      <div className="tm-stat-tile__label">Transport</div>
                      <div className="tm-stat-tile__value" style={{ fontSize: "0.875rem", fontWeight: 500 }}>
                        {result.suitability_assessment.transport_summary}
                      </div>
                    </div>
                  </div>

                  {result.suitability_assessment.dietary_and_accessibility_notes.length > 0 && (
                    <p className="tm-note-text" style={{ marginTop: 10 }}>
                      {result.suitability_assessment.dietary_and_accessibility_notes.join(" · ")}
                    </p>
                  )}

                  {result.suitability_assessment.recommendations.length > 0 && (
                    <ul className="tm-note-text" style={{ paddingLeft: 18, marginTop: 8 }}>
                      {result.suitability_assessment.recommendations.map((rec, i) => (
                        <li key={i}>{rec}</li>
                      ))}
                    </ul>
                  )}
                </Card>

                {/* 2. Recommended Destinations */}
                <Card className="tm-explore-section-card">
                  <div className="tm-section__header">
                    <h3 className="tm-section__title" style={{ fontSize: "1.125rem" }}>
                      <Compass size={18} color="#5B46F6" />
                      Recommended Destinations
                    </h3>
                    <Badge variant="muted">{result.destinations.length} match(es)</Badge>
                  </div>

                  {result.destinations.length === 0 ? (
                    <div className="tm-empty-state">
                      No matching catalog destinations found for the supplied filters.
                    </div>
                  ) : (
                    <div className="tm-explore-cards-grid">
                      {result.destinations.map((dest) => (
                        <article
                          key={dest.destination}
                          className="tm-explore-dest-card"
                          data-testid={`rec-dest-${dest.destination}`}
                        >
                          <DestinationBannerMedia
                            destination={dest.destination}
                            countryOrRegion={dest.country_or_region}
                            previouslyVisited={dest.previously_visited}
                            matchScore={dest.match_score}
                          />

                          <div className="tm-explore-dest-card__body">
                            <div className="tm-item-card__badges">
                              {dest.matched_preferences.map((p) => (
                                <Badge key={p} variant="violet">
                                  {p}
                                </Badge>
                              ))}
                            </div>

                            <p className="tm-explore-dest-card__desc">{dest.explanation}</p>

                            <div className="tm-explore-dest-card__footer">
                              <Button
                                type="button"
                                variant="primary"
                                size="sm"
                                fullWidth
                                onClick={() => onSelectDestinationForTrip(dest.destination)}
                              >
                                Plan Trip Here
                                <ArrowRight size={14} />
                              </Button>
                            </div>
                          </div>
                        </article>
                      ))}
                    </div>
                  )}
                </Card>

                {/* 3. Attractions & Activities */}
                <Card className="tm-explore-section-card">
                  <div className="tm-section__header">
                    <h3 className="tm-section__title" style={{ fontSize: "1.125rem" }}>
                      <Sparkles size={18} color="#5B46F6" />
                      Attractions &amp; Activities
                      {result.active_destination ? ` in ${result.active_destination}` : ""}
                    </h3>
                    <Badge variant="muted">{result.activities.length} found</Badge>
                  </div>

                  {result.activities.length === 0 ? (
                    <div className="tm-empty-state">
                      No live destination places were returned (provider unavailable or no matching POIs
                      in range).
                    </div>
                  ) : (
                    <div className="tm-explore-place-grid">
                      {result.activities.map((act) => (
                        <article key={act.place_id} className="tm-explore-place-card">
                          <div className="tm-item-card__top">
                            <strong className="tm-item-card__title">{act.name}</strong>
                            <Badge variant={matchBadgeVariant(act.match_score)}>
                              {act.match_score}% Match
                            </Badge>
                          </div>
                          <div className="tm-item-card__badges">
                            {act.category && <Badge variant="muted">{act.category}</Badge>}
                            <Badge variant="muted">{act.provider_id} · Static Reference</Badge>
                          </div>
                          <p
                            className="tm-note-text"
                            style={{ marginTop: 4, color: "var(--color-text-primary)" }}
                          >
                            {act.explanation}
                          </p>
                          {act.address && <div className="tm-item-card__meta">{act.address}</div>}
                          {act.opening_hours && (
                            <div className="tm-item-card__meta">Hours: {act.opening_hours}</div>
                          )}
                          {act.website && (
                            <a
                              href={act.website}
                              target="_blank"
                              rel="noreferrer"
                              className="tm-ext-link"
                              style={{ marginTop: "auto" }}
                            >
                              Official Website <ExternalLink size={12} />
                            </a>
                          )}
                        </article>
                      ))}
                    </div>
                  )}
                </Card>

                {/* 4. Accommodation Discovery */}
                <Card className="tm-explore-section-card">
                  <div className="tm-section__header">
                    <h3 className="tm-section__title" style={{ fontSize: "1.125rem" }}>
                      <Building2 size={18} color="#5B46F6" />
                      Recommended Stays &amp; Accommodations
                      {result.active_destination ? ` near ${result.active_destination}` : ""}
                    </h3>
                    <Badge variant="muted">Place discovery only (no live pricing)</Badge>
                  </div>

                  {result.accommodations.length === 0 ? (
                    <div className="tm-empty-state">
                      No accommodation place listings returned for this query.
                    </div>
                  ) : (
                    <div className="tm-explore-place-grid">
                      {result.accommodations.map((acc) => (
                        <article key={acc.place_id} className="tm-explore-place-card">
                          <div className="tm-item-card__top">
                            <strong className="tm-item-card__title">{acc.name}</strong>
                            <Badge variant={matchBadgeVariant(acc.match_score)}>
                              {acc.match_score}% Match
                            </Badge>
                          </div>
                          <div className="tm-item-card__badges">
                            {acc.category && <Badge variant="muted">{acc.category}</Badge>}
                            <Badge variant="muted">
                              {acc.provider_id} · Price &amp; availability not live
                            </Badge>
                          </div>
                          <p
                            className="tm-note-text"
                            style={{ marginTop: 4, color: "var(--color-text-primary)" }}
                          >
                            {acc.explanation}
                          </p>
                          {acc.address && <div className="tm-item-card__meta">{acc.address}</div>}
                          {acc.website && (
                            <a
                              href={acc.website}
                              target="_blank"
                              rel="noreferrer"
                              className="tm-ext-link"
                              style={{ marginTop: "auto" }}
                            >
                              Property Website <ExternalLink size={12} />
                            </a>
                          )}
                        </article>
                      ))}
                    </div>
                  )}
                </Card>
              </>
            )}
          </div>
        )}
      </div>
    </main>
  );
};

