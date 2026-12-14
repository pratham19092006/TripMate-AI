import React, { useEffect, useRef, useState } from "react";
import { ArrowRight, Loader2, MessageCircle, Send, Sparkles, Square, X } from "lucide-react";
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
import { formatPlaceWithCode } from "../utils/journeyOverview";

export type BuddyMode = "general" | "agent";

const TripMateMascot: React.FC<{ size?: number; animated?: boolean }> = ({
  size = 64,
  animated = true,
}) => (
  <svg
    width={size}
    height={size}
    viewBox="-8 -16 136 148"
    fill="none"
    xmlns="http://www.w3.org/2000/svg"
    className={animated ? "tm-mascot-svg is-animated" : "tm-mascot-svg"}
    style={{ overflow: "visible" }}
    aria-hidden="true"
  >
    <defs>
      <radialGradient id="tmMascotGlow" cx="50%" cy="50%" r="50%">
        <stop offset="0%" stopColor="#d8b4fe" stopOpacity="1" />
        <stop offset="55%" stopColor="#a855f7" stopOpacity="0.9" />
        <stop offset="100%" stopColor="#7c3aed" stopOpacity="0" />
      </radialGradient>
      <linearGradient id="tmHelmetWhite" x1="25" y1="22" x2="95" y2="90" gradientUnits="userSpaceOnUse">
        <stop offset="0%" stopColor="#ffffff" />
        <stop offset="60%" stopColor="#eef2ff" />
        <stop offset="100%" stopColor="#cbd5e1" />
      </linearGradient>
      <linearGradient id="tmVioletGrad" x1="30" y1="24" x2="90" y2="100" gradientUnits="userSpaceOnUse">
        <stop offset="0%" stopColor="#a78bfa" />
        <stop offset="55%" stopColor="#7c3aed" />
        <stop offset="100%" stopColor="#5b21b6" />
      </linearGradient>
      <linearGradient id="tmVisorGrad" x1="35" y1="42" x2="85" y2="76" gradientUnits="userSpaceOnUse">
        <stop offset="0%" stopColor="#1e293b" />
        <stop offset="50%" stopColor="#0f172a" />
        <stop offset="100%" stopColor="#020617" />
      </linearGradient>
      <radialGradient id="tmCyanOrb" cx="45%" cy="35%" r="55%">
        <stop offset="0%" stopColor="#e0f2fe" />
        <stop offset="50%" stopColor="#38bdf8" />
        <stop offset="100%" stopColor="#0284c7" />
      </radialGradient>
    </defs>

    {/* Ground Shadow */}
    <ellipse cx="60" cy="121" rx="22" ry="4" fill="rgba(15, 23, 42, 0.16)" className="tm-mascot-shadow" />

    <g className="tm-mascot-body-group">
      {/* Backpack */}
      <rect x="75" y="76" width="16" height="24" rx="6" fill="url(#tmVioletGrad)" stroke="#4c1d95" strokeWidth="1.2" />

      {/* Waving Left Arm */}
      <g className="tm-mascot-arm-wave">
        <path
          d="M36 84 C24 81 18 71 15 62"
          stroke="#cbd5e1"
          strokeWidth="8.5"
          strokeLinecap="round"
        />
        <path
          d="M36 84 C24 81 18 71 15 62"
          stroke="#ffffff"
          strokeWidth="5"
          strokeLinecap="round"
        />
        <circle cx="14" cy="59" r="6" fill="url(#tmVioletGrad)" />
        <path d="M10 54 L8 49 M14 53 L14 47 M18 55 L21 50" stroke="#e2e8f0" strokeWidth="2.5" strokeLinecap="round" />
      </g>

      {/* Right Arm */}
      <path d="M84 84 C93 87 96 96 96 102" stroke="#cbd5e1" strokeWidth="8" strokeLinecap="round" />
      <path d="M84 84 C93 87 96 96 96 102" stroke="#ffffff" strokeWidth="4.5" strokeLinecap="round" />
      <circle cx="96" cy="105" r="5.5" fill="url(#tmVioletGrad)" />

      {/* Torso */}
      <path
        d="M38 78 C38 74 82 74 82 78 C84 96 76 112 60 112 C44 112 36 96 38 78 Z"
        fill="url(#tmHelmetWhite)"
        stroke="#cbd5e1"
        strokeWidth="1.2"
      />
      <path
        d="M38 78 C38 73 82 73 82 78 C82 85 73 90 60 90 C47 90 38 85 38 78 Z"
        fill="url(#tmVioletGrad)"
      />
      {/* Chest Glowing Orb */}
      <circle cx="60" cy="95" r="8" fill="#6d28d9" />
      <circle cx="60" cy="95" r="6" fill="url(#tmCyanOrb)" />

      {/* Neck */}
      <rect x="52" y="70" width="16" height="7" rx="3" fill="#475569" />

      {/* Antenna */}
      <g className="tm-mascot-antenna">
        <circle cx="60" cy="13" r="10" fill="url(#tmMascotGlow)" />
        <line x1="60" y1="26" x2="60" y2="14" stroke="#94a3b8" strokeWidth="3" strokeLinecap="round" />
        <circle cx="60" cy="13" r="4.8" fill="#d946ef" stroke="#f5d0fe" strokeWidth="1" />
      </g>

      {/* Ear Pads */}
      <rect x="23" y="45" width="9" height="22" rx="4.5" fill="url(#tmVioletGrad)" />
      <rect x="88" y="45" width="9" height="22" rx="4.5" fill="url(#tmVioletGrad)" />
      <line x1="25.5" y1="50" x2="25.5" y2="62" stroke="#38bdf8" strokeWidth="1.8" strokeLinecap="round" />
      <line x1="94.5" y1="50" x2="94.5" y2="62" stroke="#38bdf8" strokeWidth="1.8" strokeLinecap="round" />

      {/* Head Shell */}
      <rect
        x="28"
        y="27"
        width="64"
        height="48"
        rx="23"
        fill="url(#tmHelmetWhite)"
        stroke="#cbd5e1"
        strokeWidth="1.2"
      />
      {/* Forehead Violet Cap */}
      <path d="M43 27 C50 24 70 24 77 27 C75 34 69 36 60 36 C51 36 45 34 43 27 Z" fill="url(#tmVioletGrad)" />

      {/* Dark Glass Visor */}
      <rect x="34" y="37" width="52" height="33" rx="15" fill="url(#tmVisorGrad)" stroke="#334155" strokeWidth="1.2" />
      <path d="M40 42 C48 39 72 39 80 42" stroke="rgba(255,255,255,0.22)" strokeWidth="2" strokeLinecap="round" />

      {/* Happy Cyan Eyes & Smile */}
      <path d="M43 52 Q48 45 53 52" stroke="#38bdf8" strokeWidth="3.6" strokeLinecap="round" fill="none" />
      <path d="M67 52 Q72 45 77 52" stroke="#38bdf8" strokeWidth="3.6" strokeLinecap="round" fill="none" />
      <path d="M53 59 Q60 66 67 59" stroke="#38bdf8" strokeWidth="3.6" strokeLinecap="round" fill="none" />
    </g>
  </svg>
);

interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  notice?: string;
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
  const abortControllerRef = useRef<AbortController | null>(null);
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
    const mustVisitText =
      travelRequest.must_visit_places && travelRequest.must_visit_places.length > 0
        ? `\n• Must-Visit Places: ${travelRequest.must_visit_places.join(", ")}`
        : "";
    appendMsg("agent", {
      id: `a-confirm-${Date.now()}`,
      role: "assistant",
      content:
        `I have your trip details ready:\n` +
        `• Route: ${formatPlaceWithCode(travelRequest.source)} → ${formatPlaceWithCode(travelRequest.destination)}\n` +
        `• Dates: ${travelRequest.departure_date}${travelRequest.return_date ? ` to ${travelRequest.return_date}` : ""}\n` +
        `• Travelers: ${travelRequest.travelers}\n` +
        `• Budget: ${budgetText}\n` +
        `• Transport: ${travelRequest.transport_preference || "any"}${prefsText}${mustVisitText}\n\n` +
        `Nothing is saved yet. Tell me if you want to change anything, or say "save trip" (or click below) when you're ready to generate & save it.`,
      pendingSaveRequest: travelRequest,
    });
  };

  const generateFromRequest = async (
    travelRequest: TravelPlanRequestPayload,
    signal?: AbortSignal
  ) => {
    setPendingTravelRequest(null);
    appendMsg("agent", {
      id: `a-prep-${Date.now()}`,
      role: "assistant",
      content: `Saving & generating your trip from ${travelRequest.source} to ${travelRequest.destination}...`,
    });

    const plan = await submitTravelPlanRequest(
      travelRequest,
      activeProfile?.profile_id ?? undefined,
      true,
      signal
    );
    setClarificationSession(null);
    appendMsg("agent", {
      id: `a-done-${Date.now()}`,
      role: "assistant",
      content: `Your trip from ${travelRequest.source} to ${travelRequest.destination} is saved and ready!`,
      generatedTrip: plan,
    });
  };

  const handleSessionUpdate = async (
    session: ClarificationSessionResponse,
    signal?: AbortSignal
  ) => {
    if (session.ready && session.travel_request) {
      presentForConfirmation(session.travel_request);
      return;
    }

    if (session.ready) {
      const preview = await previewTravelIntent(
        {
          intent: session.accumulated_intent,
          profile_id: activeProfile?.profile_id ?? undefined,
        },
        signal
      );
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

  const handleStopGeneration = () => {
    if (!isSending) return;
    abortControllerRef.current?.abort();
    abortControllerRef.current = null;
    setIsSending(false);
    appendMsg(mode, {
      id: `a-stopped-${Date.now()}`,
      role: "assistant",
      content: "Stopped generating. You can edit your message or send a new one.",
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
    const controller = new AbortController();
    abortControllerRef.current = controller;
    setIsSending(true);

    try {
      if (currentMode === "general") {
        const history = generalMessages.slice(-6).map((m) => ({
          role: m.role,
          content: m.content,
        }));
        const res = await sendBuddyChatMessage(
          {
            message: text,
            history,
            profile_id: activeProfile?.profile_id ?? null,
          },
          controller.signal
        );
        appendMsg("general", {
          id: `g-${Date.now()}`,
          role: "assistant",
          content: res.reply,
          notice: res.warning
            ? "Optional conversation context was trimmed to fit AI processing limits."
            : undefined,
        });
      } else {
        const looksLikeFullTripRequest =
          /\bfrom\s+[a-z].+\bto\s+[a-z]/i.test(text) ||
          /\b(plan|planning)\s+(a\s+|my\s+)?trip\b/i.test(text);
        const looksLikeGeneralOffTopic =
          !looksLikeFullTripRequest &&
          !/\b(trip|travel|flight|train|bus|hotel|stay|budget|day|days|date|dates|goa|delhi|mumbai|nepal|canada|jaipur|manali|bali|traveler|traveller|people|adults?|solo|couple|save|confirm|yes|ok|okay)\b/i.test(
            text
          ) &&
          (/\b(hi|hello|hey|how to|what is|why|who|recipe|maggie|maggi)\b/i.test(text) ||
            text.endsWith("?"));

        if (looksLikeGeneralOffTopic && (!clarificationSession || clarificationSession.ready)) {
          const history = agentMessages.slice(-4).map((m) => ({
            role: m.role,
            content: m.content,
          }));
          const res = await sendBuddyChatMessage(
            {
              message: text,
              history,
              profile_id: activeProfile?.profile_id ?? null,
            },
            controller.signal
          );
          appendMsg("agent", {
            id: `a-gen-${Date.now()}`,
            role: "assistant",
            content: `${res.reply}\n\nWhenever you’re ready to plan a trip, just share your origin, destination, and dates!`,
          });
        } else if (pendingTravelRequest) {
          if (isSaveConfirmation(text)) {
            await generateFromRequest(pendingTravelRequest, controller.signal);
          } else {
            const combinedQuery =
              `Current draft trip: from ${pendingTravelRequest.source} to ${pendingTravelRequest.destination}, ` +
              `departure ${pendingTravelRequest.departure_date}` +
              `${pendingTravelRequest.return_date ? `, return ${pendingTravelRequest.return_date}` : ""}, ` +
              `${pendingTravelRequest.travelers} traveler(s), transport ${pendingTravelRequest.transport_preference || "any"}` +
              `${pendingTravelRequest.total_budget != null ? `, budget ${pendingTravelRequest.total_budget} ${pendingTravelRequest.currency || "INR"}` : ""}` +
              `${pendingTravelRequest.travel_preferences?.length ? `, preferences ${pendingTravelRequest.travel_preferences.join(", ")}` : ""}` +
              `${pendingTravelRequest.must_visit_places?.length ? `, must-visit places ${pendingTravelRequest.must_visit_places.join(", ")}` : ""}. ` +
              `Update requested by user: ${text}`;
            const updated = await startClarificationSession(
              {
                query: combinedQuery,
                profile_id: activeProfile?.profile_id ?? undefined,
              },
              controller.signal
            );
            await handleSessionUpdate(updated, controller.signal);
          }
        } else if (clarificationSession && !clarificationSession.ready && !looksLikeFullTripRequest) {
          const updated = await replyClarificationSession(
            clarificationSession.session_id,
            { answer: text },
            controller.signal
          );
          await handleSessionUpdate(updated, controller.signal);
        } else {
          const started = await startClarificationSession(
            {
              query: text,
              profile_id: activeProfile?.profile_id ?? undefined,
            },
            controller.signal
          );
          await handleSessionUpdate(started, controller.signal);
        }
      }
    } catch (err) {
      if (
        controller.signal.aborted ||
        ((err instanceof DOMException || err instanceof Error) && err.name === "AbortError")
      ) {
        return;
      }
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
      if (abortControllerRef.current === controller) {
        abortControllerRef.current = null;
      }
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
                <TripMateMascot size={28} animated={false} />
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
                  {m.notice && (
                    <div
                      role="status"
                      data-testid="buddy-context-notice"
                      style={{
                        marginTop: 6,
                        paddingTop: 6,
                        borderTop: "1px solid rgba(91, 70, 246, 0.16)",
                        fontSize: "0.75rem",
                        color: "#5b46f6",
                      }}
                    >
                      {m.notice}
                    </div>
                  )}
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
            />
            {isSending ? (
              <button
                type="button"
                className="tm-buddy-stop-btn"
                onClick={handleStopGeneration}
                aria-label="Stop generating"
                title="Stop generating"
              >
                <Square size={13} fill="currentColor" />
              </button>
            ) : (
              <button type="submit" disabled={!input.trim()} aria-label="Send message">
                <Send size={15} />
              </button>
            )}
          </form>
        </div>
      )}

      <button
        type="button"
        className={`tm-buddy-fab ${isOpen ? "is-open" : ""}`}
        onClick={() => {
          if (isOpen) {
            handleRequestClose();
          } else {
            setIsOpen(true);
          }
        }}
        aria-label={isOpen ? "Minimize TripMate Buddy" : "Open TripMate Buddy"}
        title="TripMate Buddy"
      >
        {isOpen ? (
          <>
            <X size={18} />
            <span>Close Buddy</span>
          </>
        ) : (
          <span className="tm-buddy-mascot-wrap">
            <TripMateMascot size={108} animated />
          </span>
        )}
      </button>
    </div>
  );
};
