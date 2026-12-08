import React, { useState } from "react";
import {
  AlertCircle,
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  GitBranch,
  History,
  Loader2,
  Send,
  Sparkles,
} from "lucide-react";
import {
  executeTripModification,
  fetchTripModificationHistory,
  isStructuredModificationResponse,
  previewTripModification,
  TripApiError,
} from "../services/api";
import type {
  TravelPlanResponse,
  TripModificationHistoryEntry,
  TripModificationResponse,
} from "../types/trip";
import { Badge } from "./ui/Badge";
import { Button } from "./ui/Button";

interface TripModificationPanelProps {
  planResult: TravelPlanResponse;
  versions?: TravelPlanResponse[];
  activeVersionNumber?: number;
  originalRequestId?: string;
  modificationHistory?: TripModificationHistoryEntry[];
  onSelectVersion?: (requestId: string) => void;
  onModificationComplete?: (result: TripModificationResponse) => void;
  onHistoryLoaded?: (history: TripModificationHistoryEntry[]) => void;
  initialPreview?: TripModificationResponse | null;
}

function formatDiffValue(val: unknown): string {
  if (val === null || val === undefined) return "None";
  if (Array.isArray(val)) return val.join(", ");
  if (typeof val === "boolean") return val ? "Yes" : "No";
  return String(val);
}

function formatModTimestamp(raw: string): string {
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return raw;
  return d.toLocaleString(undefined, { dateStyle: "short", timeStyle: "short" });
}

export const TripModificationPanel: React.FC<TripModificationPanelProps> = ({
  planResult,
  versions,
  activeVersionNumber = 1,
  originalRequestId,
  modificationHistory = [],
  onSelectVersion,
  onModificationComplete,
  onHistoryLoaded,
  initialPreview = null,
}) => {
  const [instruction, setInstruction] = useState("");
  const [lastSubmittedInstruction, setLastSubmittedInstruction] = useState("");
  const [preview, setPreview] = useState<TripModificationResponse | null>(initialPreview);
  const [loadingMessage, setLoadingMessage] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [successNotice, setSuccessNotice] = useState<string | null>(null);

  const effectiveVersions = versions && versions.length > 0 ? versions : [planResult];
  const rootId = originalRequestId ?? effectiveVersions[0].request_id;

  const handlePreviewModification = async (event: React.FormEvent) => {
    event.preventDefault();
    const cleaned = instruction.trim();
    if (cleaned.length < 3) {
      setErrorMessage("Enter a modification instruction (at least 3 characters).");
      return;
    }

    setErrorMessage(null);
    setSuccessNotice(null);
    setPreview(null);
    setLoadingMessage("Extracting and validating trip changes...");
    setLastSubmittedInstruction(cleaned);

    try {
      const result = await previewTripModification(planResult.request_id, {
        request_id: planResult.request_id,
        message: cleaned,
      });
      setPreview(result);
    } catch (err) {
      if (
        err instanceof TripApiError &&
        isStructuredModificationResponse(err.structuredBody)
      ) {
        setPreview(err.structuredBody);
        setErrorMessage(err.message);
      } else if (err instanceof TripApiError) {
        setErrorMessage(err.message);
      } else {
        setErrorMessage("Unable to preview trip modification.");
      }
    } finally {
      setLoadingMessage(null);
    }
  };

  const handleConfirmModification = async () => {
    if (!preview || !preview.ready_to_execute || !preview.updated_request_preview) return;
    setErrorMessage(null);
    setSuccessNotice(null);
    setLoadingMessage("Re-running planning workflow for modified trip...");

    try {
      const execResult = await executeTripModification(planResult.request_id, {
        confirmed: true,
        modified_request: preview.updated_request_preview,
        message: lastSubmittedInstruction || instruction.trim() || "Confirmed trip modification",
        modification: preview.modification,
        changed_fields: preview.changed_fields,
      });

      if (execResult.updated_plan) {
        setPreview(null);
        setInstruction("");
        setSuccessNotice(
          `Created Version ${execResult.version} (${execResult.resulting_request_id}). Your original plan remains preserved.`
        );
        onModificationComplete?.(execResult);
      } else if (execResult.clarification_question || !execResult.ready_to_execute) {
        setPreview(execResult);
      }
    } catch (err) {
      if (
        err instanceof TripApiError &&
        isStructuredModificationResponse(err.structuredBody)
      ) {
        setErrorMessage(
          `Modification did not complete; your existing plan (${planResult.request_id}) was preserved. ${err.message}`
        );
        if (err.structuredBody.modification_history?.length) {
          onHistoryLoaded?.(err.structuredBody.modification_history);
        }
      } else {
        setErrorMessage(
          err instanceof TripApiError
            ? `Modification failed; existing plan preserved. ${err.message}`
            : "Modification execution failed; existing plan preserved."
        );
      }
      try {
        const refreshedHistory = await fetchTripModificationHistory(rootId);
        onHistoryLoaded?.(refreshedHistory);
      } catch {
        // Ignore secondary history fetch failure
      }
    } finally {
      setLoadingMessage(null);
    }
  };

  const handleRefreshHistory = async () => {
    setErrorMessage(null);
    setLoadingMessage("Loading modification history...");
    try {
      const history = await fetchTripModificationHistory(rootId);
      onHistoryLoaded?.(history);
    } catch (err) {
      setErrorMessage(
        err instanceof TripApiError ? err.message : "Unable to load modification history."
      );
    } finally {
      setLoadingMessage(null);
    }
  };

  return (
    <div className="tm-section" data-testid="trip-modification-panel">
      <div className="tm-section__header">
        <h4 className="tm-section__title">
          <Sparkles size={16} />
          Modify This Trip via Chat
        </h4>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
          <Badge variant="violet">
            Version {activeVersionNumber}
            {activeVersionNumber === 1 ? " · Original" : ""}
          </Badge>
          {effectiveVersions.length > 1 && onSelectVersion && (
            <div className="tm-version-pills" role="group" aria-label="Trip versions">
              {effectiveVersions.map((ver, idx) => {
                const vNum = idx + 1;
                const isActive = ver.request_id === planResult.request_id;
                return (
                  <button
                    key={ver.request_id}
                    type="button"
                    className={`tm-chip ${isActive ? "is-selected" : ""}`}
                    onClick={() => onSelectVersion(ver.request_id)}
                  >
                    <GitBranch size={12} />
                    v{vNum}
                    {vNum === 1 ? " (Original)" : ""}
                  </button>
                );
              })}
            </div>
          )}
        </div>
      </div>

      {successNotice && (
        <div className="tm-alert tm-alert--success" role="status">
          <CheckCircle2 size={17} style={{ flexShrink: 0, marginTop: 2 }} />
          <span>{successNotice}</span>
        </div>
      )}

      {errorMessage && (
        <div className="tm-alert tm-alert--error" role="alert">
          <AlertCircle size={17} style={{ flexShrink: 0, marginTop: 2 }} />
          <span>{errorMessage}</span>
        </div>
      )}

      {loadingMessage && (
        <div className="tm-alert tm-alert--violet" role="status">
          <Loader2 size={17} className="tm-spin" style={{ flexShrink: 0, marginTop: 2 }} />
          <span>{loadingMessage}</span>
        </div>
      )}

      <form onSubmit={handlePreviewModification} className="tm-chat-reply-form">
        <input
          type="text"
          className="tm-input"
          aria-label="Natural-language trip modification"
          placeholder='e.g., "Extend it by two days" or "Change destination to Jaipur"'
          value={instruction}
          onChange={(e) => setInstruction(e.target.value)}
          disabled={loadingMessage !== null}
        />
        <Button type="submit" variant="secondary" disabled={loadingMessage !== null}>
          <Send size={14} />
          Preview Changes
        </Button>
      </form>

      {/* Modification Preview / Clarification Box */}
      {preview && (
        <div className="tm-mod-preview-card" data-testid="trip-modification-preview">
          <div className="tm-item-card__top" style={{ marginBottom: 10 }}>
            <span className="tm-item-card__title">
              Proposed Modification ({preview.status.replace(/_/g, " ")})
            </span>
            <Badge
              variant={
                preview.ready_to_execute
                  ? "success"
                  : preview.status === "conflict"
                  ? "error"
                  : "warning"
              }
            >
              {preview.ready_to_execute
                ? "Ready to Confirm"
                : preview.status === "conflict"
                ? "Conflict Detected"
                : "Clarification Needed"}
            </Badge>
          </div>

          {preview.clarification_question && (
            <div className="tm-alert tm-alert--warning" style={{ marginBottom: 12 }}>
              <AlertTriangle size={16} style={{ flexShrink: 0, marginTop: 2 }} />
              <div>
                <strong>Clarification Required:</strong> {preview.clarification_question.question}
                {preview.clarification_requirements.length > 0 && (
                  <ul style={{ margin: "6px 0 0", paddingLeft: 18 }}>
                    {preview.clarification_requirements.map((req, idx) => (
                      <li key={idx}>{req}</li>
                    ))}
                  </ul>
                )}
              </div>
            </div>
          )}

          {preview.changes.length > 0 && (
            <div className="tm-mod-diff-list">
              {preview.changes.map((chg) => (
                <div key={chg.field} className="tm-mod-diff-row">
                  <span className="tm-stat-tile__label" style={{ textTransform: "capitalize" }}>
                    {chg.field.replace(/_/g, " ")}
                  </span>
                  <span className="tm-mod-diff-values">
                    <span className="tm-mod-old">{formatDiffValue(chg.previous_value)}</span>
                    <ArrowRight size={13} />
                    <span className="tm-mod-new">{formatDiffValue(chg.new_value)}</span>
                  </span>
                </div>
              ))}
            </div>
          )}

          {preview.warnings.length > 0 && (
            <ul className="tm-note-text" style={{ paddingLeft: 18, marginBottom: 10 }}>
              {preview.warnings.map((w, idx) => (
                <li key={idx}>{w}</li>
              ))}
            </ul>
          )}

          {preview.unchanged_fields.length > 0 && preview.ready_to_execute && (
            <div className="tm-note-text" style={{ marginBottom: 12 }}>
              Unchanged fields preserved: {preview.unchanged_fields.join(", ")}
            </div>
          )}

          <div className="tm-confirm-actions">
            {preview.ready_to_execute && preview.updated_request_preview && (
              <Button
                type="button"
                variant="primary"
                onClick={handleConfirmModification}
                disabled={loadingMessage !== null}
              >
                <CheckCircle2 size={15} />
                Confirm &amp; Apply Modification
              </Button>
            )}
            <Button
              type="button"
              variant="secondary"
              onClick={() => setPreview(null)}
              disabled={loadingMessage !== null}
            >
              Dismiss Preview
            </Button>
          </div>
        </div>
      )}

      {/* Modification History Timeline */}
      {modificationHistory.length > 0 && (
        <div style={{ marginTop: 14 }} data-testid="trip-modification-history">
          <div className="tm-section__header" style={{ marginBottom: 8 }}>
            <span className="tm-stat-tile__label" style={{ display: "inline-flex", gap: 6, alignItems: "center" }}>
              <History size={14} />
              Modification History ({modificationHistory.length})
            </span>
            <Button
              type="button"
              variant="secondary"
              size="sm"
              onClick={handleRefreshHistory}
              disabled={loadingMessage !== null}
            >
              Refresh History
            </Button>
          </div>
          <div className="tm-step-list">
            {modificationHistory.map((entry) => (
              <div key={entry.modification_id} className="tm-step-row">
                <div>
                  <div style={{ fontWeight: 600 }}>
                    v{entry.version} · {entry.message}
                  </div>
                  <div className="tm-item-card__meta">
                    {formatModTimestamp(entry.timestamp)} · Changed:{" "}
                    {entry.changed_fields.length > 0
                      ? entry.changed_fields.join(", ")
                      : "None"}
                    {entry.resulting_request_id
                      ? ` · Trip ID: ${entry.resulting_request_id}`
                      : " · Original preserved"}
                  </div>
                </div>
                <Badge
                  variant={
                    entry.status === "completed"
                      ? "success"
                      : entry.status === "failed"
                      ? "error"
                      : "warning"
                  }
                >
                  {entry.status}
                </Badge>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
};

