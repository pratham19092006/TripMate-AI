import React, { useState } from "react";
import {
  AlertCircle,
  AlertTriangle,
  ArrowRight,
  Bot,
  Calendar,
  CheckCircle2,
  Loader2,
  MessageSquare,
  RefreshCw,
  Send,
  Sparkles,
} from "lucide-react";
import {
  extractTravelIntent,
  fetchClarificationSession,
  isStructuredIntentPreviewResponse,
  previewTravelIntent,
  replyClarificationSession,
  startClarificationSession,
  submitTravelPlanRequest,
  TripApiError,
} from "../services/api";
import type {
  ClarificationSessionResponse,
  ExtractedField,
  FieldExtractionStatus,
  TravelIntent,
  TravelIntentPreviewResponse,
  TravelIntentResponse,
  TravelPlanRequestPayload,
  TravelPlanResponse,
  UserTravelProfile,
} from "../types/trip";
import { Badge, type BadgeVariant } from "./ui/Badge";
import { Button } from "./ui/Button";

interface NaturalLanguageTripAssistantProps {
  onPlanGenerated: (plan: TravelPlanResponse, partialErrorMessage?: string | null) => void;
  onPopulateForm: (request: TravelPlanRequestPayload) => void;
  initialSession?: ClarificationSessionResponse | null;
  initialIntentResponse?: TravelIntentResponse | null;
  initialPreviewResponse?: TravelIntentPreviewResponse | null;
  activeProfile?: UserTravelProfile | null;
  useProfileContext?: boolean;
}

const INTENT_FIELD_LABELS: Array<{ key: keyof TravelIntent; label: string }> = [
  { key: "source", label: "Origin" },
  { key: "destination", label: "Destination" },
  { key: "departure_date", label: "Departure Date" },
  { key: "return_date", label: "Return Date" },
  { key: "trip_duration_days", label: "Duration (Days)" },
  { key: "travelers", label: "Travelers" },
  { key: "total_budget", label: "Total Budget" },
  { key: "currency", label: "Currency" },
  { key: "transport_preference", label: "Transport" },
  { key: "include_hotel_recommendations", label: "Hotels" },
  { key: "travel_preferences", label: "Interests / Style" },
  { key: "accommodation_preferences", label: "Stay Notes" },
  { key: "constraints", label: "Constraints" },
];

function fieldBadgeMeta(status: FieldExtractionStatus): { label: string; variant: BadgeVariant } {
  switch (status) {
    case "extracted":
      return { label: "Extracted", variant: "success" };
    case "unresolved":
      return { label: "Needs Clarification", variant: "warning" };
    case "missing":
      return { label: "Missing", variant: "error" };
    default:
      return { label: "Unspecified", variant: "muted" };
  }
}

function formatExtractedValue(field: ExtractedField<unknown>): string {
  if (field.status === "extracted" && field.value !== null) {
    if (Array.isArray(field.value)) {
      return field.value.join(", ");
    }
    if (typeof field.value === "boolean") {
      return field.value ? "Yes" : "No";
    }
    return String(field.value);
  }
  if (field.status === "unresolved" && field.raw_text) {
    return `"${field.raw_text}" (unresolved)`;
  }
  if (field.status === "missing") {
    return "Not provided yet";
  }
  return "Unspecified";
}

function saveSessionIdSafely(sessionId: string | null) {
  try {
    if (typeof window !== "undefined" && window.sessionStorage) {
      if (sessionId) {
        window.sessionStorage.setItem("tripmate_clarification_session_id", sessionId);
      } else {
        window.sessionStorage.removeItem("tripmate_clarification_session_id");
      }
    }
  } catch {
    // Ignore storage restrictions
  }
}

export function getSavedClarificationSessionId(): string | null {
  try {
    if (typeof window !== "undefined" && window.sessionStorage) {
      return window.sessionStorage.getItem("tripmate_clarification_session_id");
    }
  } catch {
    // Ignore storage errors
  }
  return null;
}

export const NaturalLanguageTripAssistant: React.FC<NaturalLanguageTripAssistantProps> = ({
  onPlanGenerated,
  onPopulateForm,
  initialSession = null,
  initialIntentResponse = null,
  initialPreviewResponse = null,
  activeProfile = null,
  useProfileContext = false,
}) => {
  const [query, setQuery] = useState(initialSession?.original_query ?? "");
  const [referenceDate, setReferenceDate] = useState(initialSession?.reference_date ?? "");
  const [replyText, setReplyText] = useState("");
  const [resumeSessionInput, setResumeSessionInput] = useState(
    () => initialSession?.session_id ?? getSavedClarificationSessionId() ?? ""
  );

  const [intentResult, setIntentResult] = useState<TravelIntentResponse | null>(
    initialIntentResponse
  );
  const [previewResult, setPreviewResult] = useState<TravelIntentPreviewResponse | null>(
    initialPreviewResponse
  );
  const [clarificationSession, setClarificationSession] =
    useState<ClarificationSessionResponse | null>(initialSession);

  const [loadingStatus, setLoadingStatus] = useState<string | null>(null);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);

  const activeIntent: TravelIntent | null =
    clarificationSession?.accumulated_intent ?? intentResult?.extracted_intent ?? null;

  const readyRequest: TravelPlanRequestPayload | null =
    clarificationSession?.ready && clarificationSession.travel_request
      ? clarificationSession.travel_request
      : previewResult?.ready && previewResult.travel_request
      ? previewResult.travel_request
      : null;

  const activePreservedContext =
    clarificationSession?.preserved_context ?? previewResult?.preserved_context ?? null;

  const activeProviderLabel =
    clarificationSession?.provider ?? intentResult?.provider ?? null;
  const activeModelId =
    clarificationSession?.model_id ?? intentResult?.model_id ?? null;
  const aiProviderBadgeText =
    activeProviderLabel && activeModelId
      ? `${activeProviderLabel} · ${activeModelId}`
      : "TripMate AI Cloud Assistant";

  const warningsList = Array.from(
    new Set([
      ...(intentResult?.warnings ?? []),
      ...(previewResult?.warnings ?? []),
      ...(clarificationSession?.warnings ?? []),
    ])
  );

  const handleAnalyzeRequest = async (event: React.FormEvent) => {
    event.preventDefault();
    const cleanedQuery = query.trim();
    if (cleanedQuery.length < 3) {
      setErrorBanner("Please describe your trip in at least 3 characters.");
      return;
    }

    setErrorBanner(null);
    setClarificationSession(null);
    setPreviewResult(null);
    setIntentResult(null);
    setLoadingStatus("Extracting travel intent...");

    const normalizedRefDate = referenceDate.trim() || null;

    try {
      const extracted = await extractTravelIntent({
        query: cleanedQuery,
        reference_date: normalizedRefDate,
      });
      setIntentResult(extracted);

      if (!extracted.extracted_intent) {
        setErrorBanner("Intent extraction returned no structured fields. Please rephrase.");
        return;
      }

      setLoadingStatus("Validating structured request readiness...");
      const optionalProfileId =
        useProfileContext && activeProfile ? activeProfile.profile_id : undefined;
      let preview: TravelIntentPreviewResponse | null = null;
      try {
        preview = await previewTravelIntent({
          intent: extracted.extracted_intent,
          reference_date: normalizedRefDate,
          ...(optionalProfileId ? { profile_id: optionalProfileId } : {}),
        });
        setPreviewResult(preview);
      } catch (previewErr) {
        if (
          previewErr instanceof TripApiError &&
          isStructuredIntentPreviewResponse(previewErr.structuredBody)
        ) {
          preview = previewErr.structuredBody;
          setPreviewResult(preview);
        } else {
          throw previewErr;
        }
      }

      if (preview && preview.ready && preview.travel_request) {
        saveSessionIdSafely(null);
        return;
      }

      setLoadingStatus("Starting multi-turn clarification session...");
      const session = await startClarificationSession({
        query: cleanedQuery,
        reference_date: normalizedRefDate,
        ...(optionalProfileId ? { profile_id: optionalProfileId } : {}),
      });
      setClarificationSession(session);
      setResumeSessionInput(session.session_id);
      saveSessionIdSafely(session.session_id);
    } catch (err) {
      if (err instanceof TripApiError) {
        setErrorBanner(err.message);
      } else {
        setErrorBanner("Unable to process natural-language travel request.");
      }
    } finally {
      setLoadingStatus(null);
    }
  };

  const handleSendClarificationReply = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!clarificationSession) return;
    const cleanedAnswer = replyText.trim();
    if (!cleanedAnswer) {
      setErrorBanner("Enter a reply to continue clarifying your trip.");
      return;
    }

    setErrorBanner(null);
    setLoadingStatus("Updating travel intent...");
    const normalizedRefDate = referenceDate.trim() || null;

    try {
      const updated = await replyClarificationSession(clarificationSession.session_id, {
        answer: cleanedAnswer,
        reference_date: normalizedRefDate,
      });
      setClarificationSession(updated);
      setReplyText("");
      saveSessionIdSafely(updated.session_id);

      if (updated.ready && updated.travel_request) {
        try {
          const validatedPreview = await previewTravelIntent({
            intent: updated.accumulated_intent,
            reference_date: normalizedRefDate,
          });
          setPreviewResult(validatedPreview);
        } catch {
          // Clarification session already contains validated travel_request
        }
      }
    } catch (err) {
      if (err instanceof TripApiError) {
        if (
          err.status === 410 &&
          err.structuredBody &&
          typeof err.structuredBody === "object"
        ) {
          setClarificationSession(err.structuredBody as ClarificationSessionResponse);
        }
        setErrorBanner(err.message);
      } else {
        setErrorBanner("Unable to send clarification reply.");
      }
    } finally {
      setLoadingStatus(null);
    }
  };

  const handleRefreshSession = async (targetSessionId?: string) => {
    const sid = (targetSessionId ?? clarificationSession?.session_id ?? resumeSessionInput).trim();
    if (!sid) return;
    setErrorBanner(null);
    setLoadingStatus("Retrieving clarification session...");
    try {
      const fetched = await fetchClarificationSession(sid);
      setClarificationSession(fetched);
      setQuery(fetched.original_query);
      setResumeSessionInput(fetched.session_id);
      saveSessionIdSafely(fetched.session_id);
    } catch (err) {
      setErrorBanner(
        err instanceof TripApiError ? err.message : "Unable to load clarification session."
      );
    } finally {
      setLoadingStatus(null);
    }
  };

  const handleConfirmAndPlan = async () => {
    if (!readyRequest) return;
    setErrorBanner(null);
    setLoadingStatus("Running multi-agent travel planning workflow...");
    try {
      const plan = await submitTravelPlanRequest(
        readyRequest,
        activeProfile?.profile_id ?? null
      );
      saveSessionIdSafely(null);
      onPlanGenerated(plan, null);
    } catch (err) {
      if (err instanceof TripApiError) {
        if (err.partialResponse) {
          onPlanGenerated(err.partialResponse, err.message);
        } else {
          setErrorBanner(err.message);
        }
      } else {
        setErrorBanner("Unable to execute travel planning workflow.");
      }
    } finally {
      setLoadingStatus(null);
    }
  };

  const handleReset = () => {
    setQuery("");
    setReplyText("");
    setIntentResult(null);
    setPreviewResult(null);
    setClarificationSession(null);
    setErrorBanner(null);
    saveSessionIdSafely(null);
    setResumeSessionInput("");
  };

  return (
    <div className="tm-nl-assistant" data-testid="nl-trip-assistant">
      {errorBanner && (
        <div className="tm-alert tm-alert--error" role="alert">
          <AlertCircle size={18} style={{ flexShrink: 0, marginTop: 2 }} />
          <span>{errorBanner}</span>
        </div>
      )}

      {loadingStatus && (
        <div className="tm-alert tm-alert--violet" role="status">
          <Loader2 size={18} className="tm-spin" style={{ flexShrink: 0, marginTop: 2 }} />
          <span>{loadingStatus}</span>
        </div>
      )}

      {/* Initial Natural Language Query Form */}
      <form onSubmit={handleAnalyzeRequest} noValidate>
        <div className="tm-field">
          <label className="tm-label" htmlFor="tm-nl-query">
            <span>Describe your trip in plain English</span>
            <Badge variant="violet">{aiProviderBadgeText}</Badge>
          </label>
          <textarea
            id="tm-nl-query"
            name="nl_query"
            className="tm-textarea"
            rows={3}
            placeholder='e.g., "Plan a 5-day beach trip from Delhi to Goa for two people under ₹30,000."'
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            disabled={loadingStatus !== null}
          />
        </div>

        <div className="tm-nl-controls-row">
          <div className="tm-field" style={{ minWidth: 200 }}>
            <label className="tm-label" htmlFor="tm-nl-ref-date">
              Reference Date (optional, for &ldquo;tomorrow&rdquo; / &ldquo;in 5 days&rdquo;)
            </label>
            <div className="tm-input-wrap">
              <span className="tm-input-icon">
                <Calendar size={15} />
              </span>
              <input
                id="tm-nl-ref-date"
                type="date"
                className="tm-input tm-input--with-icon"
                value={referenceDate}
                onChange={(e) => setReferenceDate(e.target.value)}
                disabled={loadingStatus !== null}
              />
            </div>
          </div>

          <div className="tm-nl-actions">
            <Button type="submit" variant="primary" disabled={loadingStatus !== null}>
              {loadingStatus ? (
                <>
                  <Loader2 size={16} className="tm-spin" />
                  Working...
                </>
              ) : (
                <>
                  <Sparkles size={16} />
                  Analyze Trip Request
                </>
              )}
            </Button>
            {(activeIntent || clarificationSession) && (
              <Button
                type="button"
                variant="secondary"
                onClick={handleReset}
                disabled={loadingStatus !== null}
              >
                New Request
              </Button>
            )}
          </div>
        </div>
      </form>

      {/* Session Resume Utility (when session ID exists or user wants to reload) */}
      {resumeSessionInput && !clarificationSession && (
        <div className="tm-nl-resume-bar">
          <span className="tm-item-card__meta">
            Previous clarification session saved: <code>{resumeSessionInput}</code>
          </span>
          <Button
            type="button"
            variant="secondary"
            size="sm"
            onClick={() => handleRefreshSession(resumeSessionInput)}
            disabled={loadingStatus !== null}
          >
            <RefreshCw size={14} />
            Resume Session
          </Button>
        </div>
      )}

      {/* Warnings Banner */}
      {warningsList.length > 0 && (
        <div className="tm-alert tm-alert--warning" style={{ marginTop: 16, marginBottom: 0 }}>
          <AlertTriangle size={17} style={{ flexShrink: 0, marginTop: 2 }} />
          <div>
            <strong>Extraction &amp; Resolution Notes</strong>
            <ul style={{ margin: "6px 0 0", paddingLeft: 18 }}>
              {warningsList.map((w, i) => (
                <li key={i}>{w}</li>
              ))}
            </ul>
          </div>
        </div>
      )}

      {/* Extracted Intent Grid */}
      {activeIntent && (
        <div className="tm-section">
          <div className="tm-section__header">
            <h4 className="tm-section__title">
              <Bot size={16} />
              Extracted Travel Intent
            </h4>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
              {clarificationSession && (
                <Badge variant="muted">Session: {clarificationSession.session_id}</Badge>
              )}
              <Badge
                variant={
                  readyRequest
                    ? "success"
                    : clarificationSession?.status === "expired"
                    ? "error"
                    : "warning"
                }
              >
                {readyRequest
                  ? "Ready for Confirmation"
                  : clarificationSession?.status === "expired"
                  ? "Session Expired"
                  : "Clarification Needed"}
              </Badge>
            </div>
          </div>

          <div className="tm-intent-grid">
            {INTENT_FIELD_LABELS.map(({ key, label }) => {
              const field = activeIntent[key] as ExtractedField<unknown>;
              if (!field) return null;
              if (
                field.status === "unspecified" &&
                (key === "accommodation_preferences" || key === "constraints")
              ) {
                return null;
              }
              const badge = fieldBadgeMeta(field.status);
              return (
                <div key={String(key)} className="tm-intent-chip-card">
                  <div className="tm-item-card__top">
                    <span className="tm-stat-tile__label">{label}</span>
                    <Badge variant={badge.variant}>{badge.label}</Badge>
                  </div>
                  <div className="tm-stat-tile__value">{formatExtractedValue(field)}</div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Multi-Turn Clarification History & Follow-Up Reply */}
      {clarificationSession && (
        <div className="tm-section">
          <div className="tm-section__header">
            <h4 className="tm-section__title">
              <MessageSquare size={16} />
              Clarification Dialogue
            </h4>
            <Button
              type="button"
              variant="secondary"
              size="sm"
              onClick={() => handleRefreshSession()}
              disabled={loadingStatus !== null}
            >
              <RefreshCw size={14} />
              Refresh Session
            </Button>
          </div>

          {clarificationSession.missing_required_fields.length > 0 && (
            <div className="tm-note-text" style={{ marginBottom: 10 }}>
              <strong>Still needed:</strong>{" "}
              {clarificationSession.missing_required_fields.join(", ")}
            </div>
          )}

          <div className="tm-chat-thread">
            {clarificationSession.conversation_history.map((turn, idx) => (
              <div
                key={`${turn.timestamp}-${idx}`}
                className={`tm-chat-bubble tm-chat-bubble--${turn.role}`}
              >
                <div className="tm-chat-bubble__meta">
                  <span>{turn.role === "user" ? "You" : "TripMate AI"}</span>
                  {turn.target_field && <span>· {turn.target_field}</span>}
                </div>
                <div>{turn.content}</div>
              </div>
            ))}
          </div>

          {clarificationSession.status === "expired" && (
            <div className="tm-alert tm-alert--error" style={{ marginTop: 12 }}>
              <AlertCircle size={17} />
              <span>
                This clarification session has expired. Click &ldquo;New Request&rdquo; to start a
                fresh session.
              </span>
            </div>
          )}

          {clarificationSession.status === "collecting" && (
            <form onSubmit={handleSendClarificationReply} className="tm-chat-reply-form">
              <input
                type="text"
                className="tm-input"
                aria-label="Clarification reply"
                placeholder={
                  clarificationSession.current_question
                    ? `Reply for ${clarificationSession.current_question.target_field}...`
                    : "Add or update any trip detail..."
                }
                value={replyText}
                onChange={(e) => setReplyText(e.target.value)}
                disabled={loadingStatus !== null}
              />
              <Button type="submit" variant="primary" disabled={loadingStatus !== null}>
                <Send size={15} />
                Send Reply
              </Button>
            </form>
          )}
        </div>
      )}

      {/* Structured Request Preview & Explicit Confirmation Gate */}
      {readyRequest && (
        <div className="tm-section" data-testid="nl-preview-confirm">
          <div className="tm-section__header">
            <h4 className="tm-section__title">
              <CheckCircle2 size={16} color="#15803d" />
              Structured Request Preview — Confirm Before Planning
            </h4>
            <Badge variant="success">Validated for Planner</Badge>
          </div>

          <div className="tm-result-meta-grid">
            <div className="tm-stat-tile">
              <div className="tm-stat-tile__label">Route</div>
              <div className="tm-stat-tile__value">
                {readyRequest.source} → {readyRequest.destination}
              </div>
            </div>
            <div className="tm-stat-tile">
              <div className="tm-stat-tile__label">Dates</div>
              <div className="tm-stat-tile__value">
                {readyRequest.departure_date} to {readyRequest.return_date}
              </div>
            </div>
            <div className="tm-stat-tile">
              <div className="tm-stat-tile__label">Budget &amp; Travelers</div>
              <div className="tm-stat-tile__value">
                {readyRequest.total_budget != null
                  ? `${readyRequest.total_budget} ${readyRequest.currency}`
                  : `No budget cap (${readyRequest.currency})`}{" "}
                · {readyRequest.travelers} traveler(s)
              </div>
            </div>
            <div className="tm-stat-tile">
              <div className="tm-stat-tile__label">Transport &amp; Hotels</div>
              <div className="tm-stat-tile__value" style={{ textTransform: "capitalize" }}>
                {readyRequest.transport_preference} ·{" "}
                {readyRequest.include_hotel_recommendations ? "Hotels included" : "No hotels"}
              </div>
            </div>
            <div className="tm-stat-tile" style={{ gridColumn: "span 2" }}>
              <div className="tm-stat-tile__label">Travel Preferences</div>
              <div className="tm-stat-tile__value">
                {readyRequest.travel_preferences.length > 0
                  ? readyRequest.travel_preferences.join(", ")
                  : "Destination-based highlights (optional)"}
              </div>
            </div>
            {activePreservedContext?.profile_id && (
              <div className="tm-stat-tile" style={{ gridColumn: "span 2" }}>
                <div className="tm-stat-tile__label">
                  Optional Profile Context ({activePreservedContext.profile_id})
                </div>
                <div className="tm-stat-tile__value" style={{ fontSize: "0.85rem", fontWeight: 500 }}>
                  {[
                    activePreservedContext.profile_applied_fields?.length
                      ? `Applied to empty fields: ${activePreservedContext.profile_applied_fields.join(", ")}`
                      : null,
                    activePreservedContext.preferred_trip_pace
                      ? `Pace: ${activePreservedContext.preferred_trip_pace}`
                      : null,
                    activePreservedContext.travel_style
                      ? `Style: ${activePreservedContext.travel_style}`
                      : null,
                    activePreservedContext.dietary_preferences?.length
                      ? `Dietary: ${activePreservedContext.dietary_preferences.join(", ")}`
                      : null,
                    activePreservedContext.accessibility_preferences?.length
                      ? `Accessibility: ${activePreservedContext.accessibility_preferences.join(", ")}`
                      : null,
                  ]
                    .filter(Boolean)
                    .join(" · ") || "Profile linked (current request took priority)"}
                </div>
              </div>
            )}
          </div>

          <div className="tm-confirm-actions">
            <Button
              type="button"
              variant="primary"
              onClick={handleConfirmAndPlan}
              disabled={loadingStatus !== null}
            >
              {loadingStatus ? (
                <>
                  <Loader2 size={16} className="tm-spin" />
                  Planning...
                </>
              ) : (
                <>
                  Confirm &amp; Generate Trip Plan
                  <ArrowRight size={16} />
                </>
              )}
            </Button>
            <Button
              type="button"
              variant="secondary"
              onClick={() => onPopulateForm(readyRequest)}
              disabled={loadingStatus !== null}
            >
              Edit in Structured Form
            </Button>
          </div>
        </div>
      )}
    </div>
  );
};

