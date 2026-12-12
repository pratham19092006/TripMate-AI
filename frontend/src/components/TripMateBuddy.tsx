import React, { useEffect, useRef, useState } from "react";
import { ArrowRight, Bot, Loader2, MessageCircle, Send, Sparkles, X } from "lucide-react";
import {
  previewTravelIntent,
  replyClarificationSession,
  sendBuddyChatMessage,
  startClarificationSession,
  submitTravelPlanRequest,
  TripApiError,
} from "../services/api";
import type {
  ClarificationSessionResponse,
  TravelPlanRequestPayload,
  TravelPlanResponse,
  UserTravelProfile,
} from "../types/trip";

export type BuddyMode = "general" | "agent";

interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  generatedTrip?: TravelPlanResponse;
  pendingSaveRequest?: TravelPlanRequestPayload;
}

interface TripMateBuddyProps {
  activeProfile?: UserTravelProfile | null;
  onTripGenerated?: (plan: TravelPlanResponse) => void;
  defaultOpen?: boolean;
}

export const TripMateBuddy: React.FC<TripMateBuddyProps> = ({
  activeProfile = null,
  onTripGenerated,
  defaultOpen = false,
}) => {
  const [isOpen, setIsOpen] = useState(defaultOpen);
  const [mode, setMode] = useState<BuddyMode>("general");
  const [input, setInput] = useState("");
  const [isSending, setIsSending] = useState(false);

  const [generalMessages, setGeneralMessages] = useState<ChatMessage[]>([
    {
      id: "gen-welcome",
      role: "assistant",
      content:
        "Hi! I’m TripMate Buddy. Ask me anything about destinations, best seasons, packing tips, or indicative trip budgets.",
    },
  ]);

  const [agentMessages, setAgentMessages] = useState<ChatMessage[]>([
    {
      id: "agent-welcome",
      role: "assistant",
      content:
        "Hi! Tell me where you’d like to go, from which city, your dates, and how many travelers — we’ll plan it together right here. Nothing will be saved until you tell me to save this trip.",
    },
  ]);
  const [clarificationSession, setClarificationSession] =
    useState<ClarificationSessionResponse | null>(null);
  const [pendingTravelRequest, setPendingTravelRequest] =
    useState<TravelPlanRequestPayload | null>(null);
  const [showClosePrompt, setShowClosePrompt] = useState(false);

  const endRef = useRef<HTMLDivElement | null>(null);
  const activeMessages = mode === "general" ? generalMessages : agentMessages;

  useEffect(() => {
    if (isOpen) {
      endRef.current?.scrollIntoView({ behavior: "smooth" });
    }
  }, [activeMessages, isOpen, mode]);

  const appendMsg = (targetMode: BuddyMode, msg: ChatMessage) => {
    if (targetMode === "general") {
      setGeneralMessages((prev) => [...prev, msg]);
    } else {
      setAgentMessages((prev) => [...prev, msg]);
    }
  };

  const isSaveConfirmation = (text: string): boolean => {
    const clean = text.trim();
    return (
      /^(yes|yep|yeah|ok|okay|sure|confirm|save|save it|save trip|generate|plan it|go ahead|do it|proceed|book|book it)\b/i.test(
        clean
      ) || /\b(save|confirm|generate|proceed|book)\s+(the\s+|this\s+|my\s+)?(trip|plan)\b/i.test(clean)
    );
  };

  const presentForConfirmation = (travelRequest: TravelPlanRequestPayload) => {
    setClarificationSession(null);
    setPendingTravelRequest(travelRequest);
    const budgetText =
      travelRequest.total_budget != null
        ? `${travelRequest.total_budget.toLocaleString()} ${travelRequest.currency || "INR"}`
        : "Flexible (no fixed cap)";
    const prefsText =
      travelRequest.travel_preferences && travelRequest.travel_preferences.length > 0
        ? `\n• Interests: ${travelRequest.travel_preferences.join(", ")}`
        : "";
    appendMsg("agent", {
      id: `a-confirm-${Date.now()}`,
      role: "assistant",
      content:
        `I have your trip details ready:\n` +
        `• Route: ${travelRequest.source} → ${travelRequest.destination}\n` +
        `• Dates: ${travelRequest.departure_date}${travelRequest.return_date ? ` to ${travelRequest.return_date}` : ""}\n` +
        `• Travelers: ${travelRequest.travelers}\n` +
        `• Budget: ${budgetText}\n` +
        `• Transport: ${travelRequest.transport_preference || "any"}${prefsText}\n\n` +
        `Nothing is saved yet. Tell me if you want to change anything, or say "save trip" (or click below) when you're ready to generate & save it.`,
      pendingSaveRequest: travelRequest,
    });
  };

  const generateFromRequest = async (travelRequest: TravelPlanRequestPayload) => {
    setPendingTravelRequest(null);
    appendMsg("agent", {
      id: `a-prep-${Date.now()}`,
      role: "assistant",
      content: `Saving & generating your trip from ${travelRequest.source} to ${travelRequest.destination}...`,
    });

    const plan = await submitTravelPlanRequest(
      travelRequest,
      activeProfile?.profile_id ?? undefined,
      true
    );
    setClarificationSession(null);
    appendMsg("agent", {
      id: `a-done-${Date.now()}`,
      role: "assistant",
      content: `Your trip from ${travelRequest.source} to ${travelRequest.destination} is saved and ready!`,
      generatedTrip: plan,
    });
  };

  const handleSessionUpdate = async (session: ClarificationSessionResponse) => {
    if (session.ready && session.travel_request) {
      presentForConfirmation(session.travel_request);
      return;
    }

    if (session.ready) {
      const preview = await previewTravelIntent({
        intent: session.accumulated_intent,
        profile_id: activeProfile?.profile_id ?? undefined,
      });
      if (preview.ready && preview.travel_request) {
        presentForConfirmation(preview.travel_request);
        return;
      }
      setClarificationSession(session);
      appendMsg("agent", {
        id: `a-${Date.now()}`,
        role: "assistant",
        content:
          preview.clarification_requirements?.[0] ||
          "Could you share your origin city, destination, departure date, and number of travelers?",
      });
      return;
    }

    setClarificationSession(session);
    appendMsg("agent", {
      id: `a-${Date.now()}`,
      role: "assistant",
      content:
        session.current_question?.question ||
        "Could you share a few more details like your origin city, destination, departure date, or number of travelers?",
    });
  };

  const handleSend = async (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    const text = input.trim();
    if (!text || isSending) return;

    const currentMode = mode;
    setInput("");
    appendMsg(currentMode, {
      id: `u-${Date.now()}`,
      role: "user",
      content: text,
    });
    setIsSending(true);

    try {
      if (currentMode === "general") {
        const history = generalMessages.slice(-6).map((m) => ({
          role: m.role,
          content: m.content,
        }));
        const res = await sendBuddyChatMessage({
          message: text,
          history,
          profile_id: activeProfile?.profile_id ?? null,
        });
        appendMsg("general", {
          id: `g-${Date.now()}`,
          role: "assistant",
          content: res.reply,
        });
      } else {
        if (pendingTravelRequest) {
          if (isSaveConfirmation(text)) {
            await generateFromRequest(pendingTravelRequest);
          } else {
            const combinedQuery =
              `Current draft trip: from ${pendingTravelRequest.source} to ${pendingTravelRequest.destination}, ` +
              `departure ${pendingTravelRequest.departure_date}` +
              `${pendingTravelRequest.return_date ? `, return ${pendingTravelRequest.return_date}` : ""}, ` +
              `${pendingTravelRequest.travelers} traveler(s), transport ${pendingTravelRequest.transport_preference || "any"}` +
              `${pendingTravelRequest.total_budget != null ? `, budget ${pendingTravelRequest.total_budget} ${pendingTravelRequest.currency || "INR"}` : ""}. ` +
              `Update requested by user: ${text}`;
            const updated = await startClarificationSession({
              query: combinedQuery,
              profile_id: activeProfile?.profile_id ?? undefined,
            });
            await handleSessionUpdate(updated);
          }
        } else if (clarificationSession && !clarificationSession.ready) {
          const updated = await replyClarificationSession(clarificationSession.session_id, {
            answer: text,
          });
          await handleSessionUpdate(updated);
        } else {
          const started = await startClarificationSession({
            query: text,
            profile_id: activeProfile?.profile_id ?? undefined,
          });
          await handleSessionUpdate(started);
        }
      }
    } catch (err) {
      const msg =
        err instanceof TripApiError
          ? err.message
          : "Something went wrong while talking to TripMate Buddy. Please try again.";
      appendMsg(currentMode, {
        id: `err-${Date.now()}`,
        role: "assistant",
        content: msg,
      });
    } finally {
      setIsSending(false);
    }
  };

  const handleRequestClose = () => {
    if (pendingTravelRequest && !isSending) {
      setShowClosePrompt(true);
      return;
    }
    setShowClosePrompt(false);
    setIsOpen(false);
  };

  return (
    <div className="tm-buddy-root" data-testid="tripmate-buddy">
      {isOpen && (
        <div className="tm-buddy-window" role="dialog" aria-label="TripMate Buddy Chatbot">
          <div className="tm-buddy-header">
            <div className="tm-buddy-header__title">
              <span className="tm-buddy-avatar">
                <Bot size={16} />
              </span>
              <div>
                <strong>TripMate Buddy</strong>
                <span>{mode === "general" ? "General Travel Help" : "Trip Planning Agent"}</span>
              </div>
            </div>
            <button
              type="button"
              className="tm-buddy-close"
              onClick={handleRequestClose}
              aria-label="Close TripMate Buddy"
            >
              <X size={16} />
            </button>
          </div>

          <div className="tm-buddy-modes" role="tablist" aria-label="Buddy Mode">
            <button
              type="button"
              role="tab"
              aria-selected={mode === "general"}
              className={`tm-buddy-mode-btn ${mode === "general" ? "is-active" : ""}`}
              onClick={() => setMode("general")}
            >
              <MessageCircle size={13} />
              General
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={mode === "agent"}
              className={`tm-buddy-mode-btn ${mode === "agent" ? "is-active" : ""}`}
              onClick={() => setMode("agent")}
            >
              <Sparkles size={13} />
              Trip with Agent
            </button>
          </div>

          <div className="tm-buddy-messages">
            {activeMessages.map((m) => (
              <div key={m.id} className={`tm-buddy-msg tm-buddy-msg--${m.role}`}>
                <div className="tm-buddy-bubble">
                  <p style={{ whiteSpace: "pre-line" }}>{m.content}</p>
                  {m.pendingSaveRequest && pendingTravelRequest && (
                    <button
                      type="button"
                      className="tm-buddy-trip-link"
                      disabled={isSending}
                      onClick={async () => {
                        setIsSending(true);
                        try {
                          await generateFromRequest(m.pendingSaveRequest!);
                        } finally {
                          setIsSending(false);
                        }
                      }}
                    >
                      Save &amp; Generate Trip <ArrowRight size={13} />
                    </button>
                  )}
                  {m.generatedTrip && (
                    <button
                      type="button"
                      className="tm-buddy-trip-link"
                      onClick={() => {
                        onTripGenerated?.(m.generatedTrip!);
                        setIsOpen(false);
                      }}
                    >
                      View Full Trip Plan <ArrowRight size={13} />
                    </button>
                  )}
                </div>
              </div>
            ))}
            {isSending && (
              <div className="tm-buddy-msg tm-buddy-msg--assistant">
                <div className="tm-buddy-bubble tm-buddy-bubble--typing">
                  <Loader2 size={14} className="tm-spin" />
                  <span>{mode === "agent" ? "Working on your trip..." : "Thinking..."}</span>
                </div>
              </div>
            )}
            <div ref={endRef} />
          </div>

          {showClosePrompt && pendingTravelRequest && (
            <div className="tm-buddy-close-prompt" role="alertdialog" aria-label="Save trip confirmation">
              <p>
                Save your planned trip ({pendingTravelRequest.source} →{" "}
                {pendingTravelRequest.destination}) before closing?
              </p>
              <div className="tm-buddy-close-prompt__actions">
                <button
                  type="button"
                  className="tm-buddy-close-btn tm-buddy-close-btn--save"
                  disabled={isSending}
                  onClick={async () => {
                    setShowClosePrompt(false);
                    setIsSending(true);
                    try {
                      await generateFromRequest(pendingTravelRequest);
                    } finally {
                      setIsSending(false);
                    }
                  }}
                >
                  Save Trip
                </button>
                <button
                  type="button"
                  className="tm-buddy-close-btn tm-buddy-close-btn--discard"
                  disabled={isSending}
                  onClick={() => {
                    setPendingTravelRequest(null);
                    setShowClosePrompt(false);
                    setIsOpen(false);
                  }}
                >
                  Don&apos;t Save &amp; Close
                </button>
                <button
                  type="button"
                  className="tm-buddy-close-btn tm-buddy-close-btn--cancel"
                  disabled={isSending}
                  onClick={() => setShowClosePrompt(false)}
                >
                  Keep Chatting
                </button>
              </div>
            </div>
          )}

          <form className="tm-buddy-input-bar" onSubmit={handleSend}>
            <input
              type="text"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder={
                mode === "general"
                  ? "Ask about places, budgets, seasons..."
                  : "Describe your trip (e.g. Delhi to Goa, Dec 20)..."
              }
              aria-label="Message TripMate Buddy"
              disabled={isSending}
            />
            <button type="submit" disabled={isSending || !input.trim()} aria-label="Send message">
              <Send size={15} />
            </button>
          </form>
        </div>
      )}

      <button
        type="button"
        className="tm-buddy-fab"
        onClick={() => {
          if (isOpen) {
            handleRequestClose();
          } else {
            setIsOpen(true);
          }
        }}
        aria-label={isOpen ? "Minimize TripMate Buddy" : "Open TripMate Buddy"}
      >
        {isOpen ? <X size={20} /> : <MessageCircle size={20} />}
        <span>TripMate Buddy</span>
      </button>
    </div>
  );
};
