import React, { Suspense, lazy, useCallback, useEffect, useState } from "react";
import { HeroLanding } from "./components/HeroLanding";
import { Navbar, type NavTab } from "./components/Navbar";
import { TravelDashboard } from "./components/TravelDashboard";

const ExploreRecommendationsPanel = lazy(() =>
  import("./components/ExploreRecommendationsPanel").then((mod) => ({
    default: mod.ExploreRecommendationsPanel,
  }))
);
const SavedTripsPanel = lazy(() =>
  import("./components/SavedTripsPanel").then((mod) => ({
    default: mod.SavedTripsPanel,
  }))
);
const TravelPlanningForm = lazy(() =>
  import("./components/TravelPlanningForm").then((mod) => ({
    default: mod.TravelPlanningForm,
  }))
);
const TravelProfilePanel = lazy(() =>
  import("./components/TravelProfilePanel").then((mod) => ({
    default: mod.TravelProfilePanel,
  }))
);
import {
  fetchProfileClarifications,
  fetchProfileRecommendations,
  fetchProfileTripLineage,
  fetchProfileTrips,
  fetchTravelProfile,
  TripApiError,
} from "./services/api";
import type {
  ClarificationSessionResponse,
  ClarificationSessionSummary,
  RecommendationResponse,
  SavedTripSummary,
  TravelPlanResponse,
  TripLineageResponse,
  TripModificationResponse,
  UserTravelProfile,
} from "./types/trip";
import {
  syncTripCreationInCache,
  syncTripDeletionInCache,
  syncTripModificationInCache,
} from "./utils/tripManagement";

const PROFILE_STORAGE_KEY = "tripmate_travel_profile_id";

function getStoredProfileId(): string | null {
  try {
    if (typeof window !== "undefined" && window.localStorage) {
      return window.localStorage.getItem(PROFILE_STORAGE_KEY);
    }
  } catch {
    // Ignore storage access errors
  }
  return null;
}

function saveStoredProfileId(profileId: string | null): void {
  try {
    if (typeof window !== "undefined" && window.localStorage) {
      if (profileId) {
        window.localStorage.setItem(PROFILE_STORAGE_KEY, profileId);
      } else {
        window.localStorage.removeItem(PROFILE_STORAGE_KEY);
      }
    }
  } catch {
    // Ignore storage access errors
  }
}

export const App: React.FC = () => {
  const [activeTab, setActiveTab] = useState<NavTab>("home");
  const [activeProfile, setActiveProfile] = useState<UserTravelProfile | null>(null);
  const [profileLoading, setProfileLoading] = useState<boolean>(false);
  const [useProfileContext, setUseProfileContext] = useState<boolean>(true);

  // Synchronized trip memory, session continuity, and recommendation cache for activeProfile
  const [sharedTrips, setSharedTrips] = useState<SavedTripSummary[]>([]);
  const [sharedSessions, setSharedSessions] = useState<ClarificationSessionSummary[]>([]);
  const [sharedLineageCache, setSharedLineageCache] = useState<
    Record<string, TripLineageResponse>
  >({});
  const [sharedRecommendations, setSharedRecommendations] =
    useState<RecommendationResponse | null>(null);
  const [sharedLoading, setSharedLoading] = useState<boolean>(false);
  const [sharedError, setSharedError] = useState<string | null>(null);
  const [sharedRecWarning, setSharedRecWarning] = useState<string | null>(null);

  const [reopenedLineage, setReopenedLineage] = useState<TripLineageResponse | null>(null);
  const [resumedSession, setResumedSession] = useState<ClarificationSessionResponse | null>(null);
  const [destinationSuggestion, setDestinationSuggestion] = useState<{
    destination: string;
    nonce: number;
  } | null>(null);

  const refreshProfileMemory = useCallback(async (profileId: string) => {
    setSharedLoading(true);
    setSharedError(null);
    setSharedRecWarning(null);

    const [tripsRes, sessionsRes, recRes] = await Promise.allSettled([
      fetchProfileTrips(profileId),
      fetchProfileClarifications(profileId),
      fetchProfileRecommendations(profileId),
    ]);

    if (tripsRes.status === "fulfilled") {
      setSharedTrips(tripsRes.value.trips);
    } else {
      const reason = tripsRes.reason;
      setSharedError(
        reason instanceof TripApiError
          ? reason.message
          : "Unable to load saved trips from persistent storage."
      );
    }

    if (sessionsRes.status === "fulfilled") {
      setSharedSessions(sessionsRes.value.sessions);
    }

    if (recRes.status === "fulfilled") {
      setSharedRecommendations(recRes.value);
    } else {
      setSharedRecommendations(null);
      setSharedRecWarning("Personalized destination recommendations are temporarily unavailable.");
    }

    setSharedLoading(false);
  }, []);

  useEffect(() => {
    const savedId = getStoredProfileId();
    if (!savedId) return;

    let active = true;
    setProfileLoading(true);
    fetchTravelProfile(savedId)
      .then((res) => {
        if (!active) return;
        setActiveProfile(res.profile);
      })
      .catch((err) => {
        if (!active) return;
        if (err instanceof TripApiError && err.status === 404) {
          saveStoredProfileId(null);
        }
      })
      .finally(() => {
        if (active) setProfileLoading(false);
      });

    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (!activeProfile) {
      setSharedTrips([]);
      setSharedSessions([]);
      setSharedLineageCache({});
      setSharedRecommendations(null);
      setSharedError(null);
      setSharedRecWarning(null);
      return;
    }
    setSharedLineageCache({});
    refreshProfileMemory(activeProfile.profile_id);
  }, [activeProfile?.profile_id, refreshProfileMemory]);

  const handleProfileChange = useCallback((nextProfile: UserTravelProfile) => {
    setActiveProfile(nextProfile);
    saveStoredProfileId(nextProfile.profile_id);
    if (nextProfile.version > 1) {
      // Refresh profile-dependent recommendations when user updates saved preferences
      fetchProfileRecommendations(nextProfile.profile_id)
        .then((rec) => {
          setSharedRecommendations(rec);
          setSharedRecWarning(null);
        })
        .catch(() => {
          // Non-blocking background sync
        });
    }
  }, []);

  const handleProfileCleared = useCallback(() => {
    setActiveProfile(null);
    saveStoredProfileId(null);
    setReopenedLineage(null);
  }, []);

  const handleLoadLineage = useCallback(
    async (requestId: string): Promise<TripLineageResponse> => {
      for (const cached of Object.values(sharedLineageCache)) {
        if (
          cached.original_request_id === requestId ||
          cached.versions.some((v) => v.request_id === requestId)
        ) {
          return cached;
        }
      }
      if (!activeProfile) {
        throw new TripApiError("Active travel profile is required.", 400);
      }
      const lineage = await fetchProfileTripLineage(activeProfile.profile_id, requestId);
      setSharedLineageCache((prev) => ({
        ...prev,
        [lineage.original_request_id]: lineage,
      }));
      return lineage;
    },
    [activeProfile, sharedLineageCache]
  );

  const handleTripCreated = useCallback(
    (plan: TravelPlanResponse) => {
      if (!activeProfile || plan.profile_id !== activeProfile.profile_id) return;
      const { nextTrips, nextLineageCache } = syncTripCreationInCache(
        sharedTrips,
        sharedLineageCache,
        plan
      );
      setSharedTrips(nextTrips);
      setSharedLineageCache(nextLineageCache);
    },
    [activeProfile, sharedTrips, sharedLineageCache]
  );

  const handleTripModified = useCallback(
    (modResult: TripModificationResponse) => {
      if (!modResult.updated_plan) return;
      if (
        activeProfile &&
        modResult.updated_plan.profile_id &&
        modResult.updated_plan.profile_id !== activeProfile.profile_id
      ) {
        return;
      }
      const { nextTrips, nextLineageCache } = syncTripModificationInCache(
        sharedTrips,
        sharedLineageCache,
        modResult
      );
      setSharedTrips(nextTrips);
      setSharedLineageCache(nextLineageCache);
    },
    [activeProfile, sharedTrips, sharedLineageCache]
  );

  const handleDeleteTripSuccess = useCallback(
    async (
      trip: SavedTripSummary,
      deletedIds: string[],
      deleteLineage: boolean
    ) => {
      const { nextTrips, nextLineageCache, needsServerRefresh } = syncTripDeletionInCache(
        sharedTrips,
        sharedLineageCache,
        trip,
        deletedIds,
        deleteLineage
      );
      setSharedTrips(nextTrips);
      setSharedLineageCache(nextLineageCache);

      if (
        reopenedLineage &&
        (reopenedLineage.original_request_id === trip.original_request_id ||
          deletedIds.includes(reopenedLineage.active_request_id))
      ) {
        const updatedReopened = nextLineageCache[trip.original_request_id] ?? null;
        setReopenedLineage(updatedReopened);
      }

      if (needsServerRefresh && activeProfile) {
        await refreshProfileMemory(activeProfile.profile_id);
      }
    },
    [activeProfile, sharedTrips, sharedLineageCache, reopenedLineage, refreshProfileMemory]
  );

  const navigateTo = useCallback((tab: NavTab) => {
    setActiveTab(tab);
    if (tab === "plan") {
      requestAnimationFrame(() => {
        const el = document.getElementById("plan-trip-section");
        el?.scrollIntoView({ behavior: "smooth" });
      });
    } else if (
      tab === "home" ||
      tab === "dashboard" ||
      tab === "profile" ||
      tab === "saved" ||
      tab === "explore"
    ) {
      window.scrollTo({ top: 0, behavior: "smooth" });
    }
  }, []);

  const handleOpenTripLineage = useCallback((lineage: TripLineageResponse) => {
    setSharedLineageCache((prev) => ({
      ...prev,
      [lineage.original_request_id]: lineage,
    }));
    setResumedSession(null);
    setReopenedLineage(lineage);
    setActiveTab("plan");
    requestAnimationFrame(() => {
      const resultsEl = document.getElementById("trip-results-section");
      const targetEl = resultsEl ?? document.getElementById("plan-trip-section");
      targetEl?.scrollIntoView({ behavior: "smooth" });
    });
  }, []);

  const handleResumeClarificationSession = useCallback((session: ClarificationSessionResponse) => {
    setReopenedLineage(null);
    setResumedSession(session);
    setActiveTab("plan");
    requestAnimationFrame(() => {
      const el = document.getElementById("plan-trip-section");
      el?.scrollIntoView({ behavior: "smooth" });
    });
  }, []);

  const handleStartNewTrip = useCallback(
    (destination?: string) => {
      if (destination) {
        setDestinationSuggestion({ destination, nonce: Date.now() });
      }
      navigateTo("plan");
    },
    [navigateTo]
  );

  const handleManualRefresh = useCallback(async () => {
    if (!activeProfile) return;
    setSharedLineageCache({});
    await refreshProfileMemory(activeProfile.profile_id);
  }, [activeProfile, refreshProfileMemory]);

  const handleStartPlanning = useCallback(() => navigateTo("plan"), [navigateTo]);
  const handleNavigateToExplore = useCallback(() => navigateTo("explore"), [navigateTo]);
  const handleNavigateToSavedTrips = useCallback(() => navigateTo("saved"), [navigateTo]);
  const handleNavigateToProfile = useCallback(() => navigateTo("profile"), [navigateTo]);

  return (
    <div>
      {activeTab === "home" ? (
        <>
          <HeroLanding
            activeTab={activeTab}
            onSelectTab={navigateTo}
            onStartPlanning={handleStartPlanning}
          />
          <TravelDashboard
            activeProfile={activeProfile}
            sharedTrips={activeProfile ? sharedTrips : undefined}
            sharedRecommendations={activeProfile ? sharedRecommendations : undefined}
            sharedLineageCache={activeProfile ? sharedLineageCache : undefined}
            sharedLoading={sharedLoading}
            sharedError={sharedError}
            sharedRecWarning={sharedRecWarning}
            onRefreshRequested={handleManualRefresh}
            onLoadLineage={handleLoadLineage}
            onStartNewTrip={handleStartNewTrip}
            onOpenTripLineage={handleOpenTripLineage}
            onNavigateToExplore={handleNavigateToExplore}
            onNavigateToSavedTrips={handleNavigateToSavedTrips}
            onNavigateToProfile={handleNavigateToProfile}
          />
        </>
      ) : (
        <>
          <Navbar
            activeTab={activeTab}
            onSelectTab={navigateTo}
            profileLabel={activeProfile?.display_name ?? activeProfile?.profile_id ?? null}
          />
          {activeTab === "dashboard" && (
            <TravelDashboard
              activeProfile={activeProfile}
              sharedTrips={activeProfile ? sharedTrips : undefined}
              sharedRecommendations={activeProfile ? sharedRecommendations : undefined}
              sharedLineageCache={activeProfile ? sharedLineageCache : undefined}
              sharedLoading={sharedLoading}
              sharedError={sharedError}
              sharedRecWarning={sharedRecWarning}
              onRefreshRequested={handleManualRefresh}
              onLoadLineage={handleLoadLineage}
              onStartNewTrip={handleStartNewTrip}
              onOpenTripLineage={handleOpenTripLineage}
              onNavigateToExplore={handleNavigateToExplore}
              onNavigateToSavedTrips={handleNavigateToSavedTrips}
              onNavigateToProfile={handleNavigateToProfile}
            />
          )}
          <Suspense
            fallback={
              <div className="tm-planner-stage" role="status" aria-live="polite">
                Loading view...
              </div>
            }
          >
            {activeTab === "plan" && (
              <TravelPlanningForm
                activeProfile={activeProfile}
                useProfileContext={useProfileContext}
                onToggleProfileContext={setUseProfileContext}
                onOpenProfile={handleNavigateToProfile}
                externalTripLineage={reopenedLineage}
                externalClarificationSession={resumedSession}
                externalDestinationSuggestion={destinationSuggestion}
                onTripCreated={handleTripCreated}
                onTripModified={handleTripModified}
              />
            )}
            {activeTab === "profile" && (
              <TravelProfilePanel
                profile={activeProfile}
                isLoading={profileLoading}
                onProfileChange={handleProfileChange}
                onProfileCleared={handleProfileCleared}
                onNavigateToPlanner={handleStartPlanning}
              />
            )}
            {activeTab === "saved" && (
              <SavedTripsPanel
                activeProfile={activeProfile}
                sharedTrips={activeProfile ? sharedTrips : undefined}
                sharedSessions={activeProfile ? sharedSessions : undefined}
                sharedLineageCache={activeProfile ? sharedLineageCache : undefined}
                sharedLoading={sharedLoading}
                sharedError={sharedError}
                onRefreshRequested={handleManualRefresh}
                onLoadLineage={handleLoadLineage}
                onDeleteTripSuccess={handleDeleteTripSuccess}
                onOpenTripLineage={handleOpenTripLineage}
                onResumeClarificationSession={handleResumeClarificationSession}
                onNavigateToProfile={handleNavigateToProfile}
                onNavigateToPlanner={handleStartPlanning}
              />
            )}
            {activeTab === "explore" && (
              <ExploreRecommendationsPanel
                activeProfile={activeProfile}
                initialResponse={activeProfile ? sharedRecommendations : null}
                initialLoading={
                  activeProfile ? sharedLoading && sharedRecommendations === null : false
                }
                initialError={activeProfile ? sharedRecWarning : null}
                onSelectDestinationForTrip={handleStartNewTrip}
                onNavigateToProfile={handleNavigateToProfile}
              />
            )}
          </Suspense>
        </>
      )}
    </div>
  );
};

export default App;
