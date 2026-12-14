import type {
  ApiErrorBody,
  ClarificationReplyPayload,
  ClarificationSessionResponse,
  ClarificationStartPayload,
  ProfileClarificationListResponse,
  ProfileTripHistoryResponse,
  RecommendationRequestPayload,
  RecommendationResponse,
  TravelFormOptionsResponse,
  TravelIntentPreviewRequestPayload,
  TravelIntentPreviewResponse,
  TravelIntentRequestPayload,
  TravelIntentResponse,
  TravelPlanRequestPayload,
  TravelPlanResponse,
  TravelProfileCreatePayload,
  TravelProfileDeleteResponse,
  TravelProfileOptionsResponse,
  TravelProfileResponse,
  TravelProfileUpdatePayload,
  TripDeleteResponse,
  TripLineageResponse,
  TripModificationExecutePayload,
  TripModificationHistoryEntry,
  TripModificationPreviewPayload,
  TripModificationResponse,
} from "../types/trip";

export function normalizeApiBaseUrl(raw?: string | null): string {
  const trimmed = (raw ?? "").trim().replace(/\/+$/, "");
  if (!trimmed) return "";
  if (
    trimmed.startsWith("http://") ||
    trimmed.startsWith("https://") ||
    trimmed.startsWith("/")
  ) {
    return trimmed;
  }
  const scheme =
    trimmed.startsWith("localhost") || trimmed.startsWith("127.0.0.1")
      ? "http://"
      : "https://";
  return `${scheme}${trimmed}`;
}

const API_BASE_URL = normalizeApiBaseUrl(
  import.meta.env.VITE_API_BASE_URL as string | undefined
);

export class TripApiError extends Error {
  status: number;
  fieldErrors: Record<string, string>;
  partialResponse: TravelPlanResponse | null;
  structuredBody: unknown;

  constructor(
    message: string,
    status = 500,
    fieldErrors: Record<string, string> = {},
    partialResponse: TravelPlanResponse | null = null,
    structuredBody: unknown = null
  ) {
    super(message);
    this.name = "TripApiError";
    this.status = status;
    this.fieldErrors = fieldErrors;
    this.partialResponse = partialResponse;
    this.structuredBody = structuredBody;
  }
}

function isObjectRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function isStructuredTravelPlanResponse(value: unknown): value is TravelPlanResponse {
  if (!isObjectRecord(value)) return false;
  return (
    typeof value.request_id === "string" &&
    typeof value.status === "string" &&
    typeof value.phase === "string" &&
    typeof value.message === "string" &&
    typeof value.trip_duration_days === "number" &&
    isObjectRecord(value.normalized_request) &&
    Array.isArray(value.workflow_steps)
  );
}

export function isStructuredTravelIntentResponse(value: unknown): value is TravelIntentResponse {
  if (!isObjectRecord(value)) return false;
  return (
    typeof value.request_id === "string" &&
    typeof value.status === "string" &&
    typeof value.provider === "string" &&
    typeof value.model_id === "string" &&
    Array.isArray(value.missing_required_fields)
  );
}

export function isStructuredIntentPreviewResponse(
  value: unknown
): value is TravelIntentPreviewResponse {
  if (!isObjectRecord(value)) return false;
  return (
    typeof value.request_id === "string" &&
    typeof value.status === "string" &&
    typeof value.ready === "boolean" &&
    Array.isArray(value.missing_required_fields)
  );
}

export function isStructuredClarificationResponse(
  value: unknown
): value is ClarificationSessionResponse {
  if (!isObjectRecord(value)) return false;
  return (
    typeof value.session_id === "string" &&
    typeof value.status === "string" &&
    typeof value.provider === "string" &&
    typeof value.ready === "boolean" &&
    isObjectRecord(value.accumulated_intent) &&
    Array.isArray(value.conversation_history)
  );
}

export function isStructuredModificationResponse(
  value: unknown
): value is TripModificationResponse {
  if (!isObjectRecord(value)) return false;
  return (
    typeof value.modification_id === "string" &&
    typeof value.original_request_id === "string" &&
    typeof value.status === "string" &&
    typeof value.ready_to_execute === "boolean" &&
    isObjectRecord(value.original_request) &&
    isObjectRecord(value.modification)
  );
}

export function isStructuredTravelProfileResponse(
  value: unknown
): value is TravelProfileResponse {
  if (!isObjectRecord(value)) return false;
  return (
    isObjectRecord(value.profile) &&
    typeof value.profile.profile_id === "string" &&
    typeof value.has_saved_preferences === "boolean" &&
    typeof value.message === "string"
  );
}

export function isStructuredTripLineageResponse(
  value: unknown
): value is TripLineageResponse {
  if (!isObjectRecord(value)) return false;
  return (
    typeof value.original_request_id === "string" &&
    typeof value.active_request_id === "string" &&
    Array.isArray(value.versions) &&
    Array.isArray(value.modification_history)
  );
}

export function isStructuredRecommendationResponse(
  value: unknown
): value is RecommendationResponse {
  if (!isObjectRecord(value)) return false;
  return (
    typeof value.recommendation_id === "string" &&
    typeof value.status === "string" &&
    isObjectRecord(value.sufficiency) &&
    isObjectRecord(value.effective_context) &&
    isObjectRecord(value.suitability_assessment) &&
    Array.isArray(value.destinations) &&
    Array.isArray(value.activities) &&
    Array.isArray(value.accommodations)
  );
}

function extractFieldErrors(rawErrors: unknown): Record<string, string> {
  if (!isObjectRecord(rawErrors)) return {};
  const result: Record<string, string> = {};
  for (const [key, val] of Object.entries(rawErrors)) {
    if (typeof val === "string" && val.trim()) {
      result[key] = val;
    }
  }
  return result;
}

async function parseApiError(response: Response, fallbackMessage: string): Promise<TripApiError> {
  let rawBody: unknown = null;
  try {
    rawBody = await response.json();
  } catch {
    return new TripApiError(fallbackMessage, response.status);
  }

  if (!isObjectRecord(rawBody)) {
    return new TripApiError(fallbackMessage, response.status);
  }

  const body = rawBody as ApiErrorBody;
  const fieldErrors = extractFieldErrors(body.errors);
  const partialResponse = isStructuredTravelPlanResponse(rawBody) ? rawBody : null;

  const fallbackDetail = typeof body.detail === "string" ? body.detail : undefined;
  const safeMessage =
    typeof body.message === "string" && body.message.trim()
      ? body.message
      : fallbackDetail ?? fallbackMessage;

  return new TripApiError(safeMessage, response.status, fieldErrors, partialResponse, rawBody);
}

async function requestJson<T>(
  path: string,
  options: {
    method?: string;
    body?: unknown;
    signal?: AbortSignal;
    networkErrorMessage: string;
    fallbackErrorMessage: string;
    invalidShapeMessage: string;
    validator?: (value: unknown) => value is T;
  }
): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      method: options.method ?? "GET",
      signal: options.signal,
      headers:
        options.body !== undefined
          ? {
              "Content-Type": "application/json",
            }
          : undefined,
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
    });
  } catch (err) {
    if ((err instanceof DOMException || err instanceof Error) && err.name === "AbortError") {
      throw err;
    }
    throw new TripApiError(options.networkErrorMessage, 0);
  }

  if (!response.ok) {
    throw await parseApiError(response, options.fallbackErrorMessage);
  }

  let parsed: unknown;
  try {
    parsed = await response.json();
  } catch {
    throw new TripApiError(options.invalidShapeMessage, 502);
  }

  if (options.validator && !options.validator(parsed)) {
    throw new TripApiError(options.invalidShapeMessage, 502);
  }
  return parsed as T;
}

const BACKEND_UNREACHABLE_MSG =
  "Could not reach the TripMate AI backend service. Please make sure the FastAPI server is running.";

let cachedFormOptions: {
  fetchFn: typeof fetch;
  promise: Promise<TravelFormOptionsResponse>;
} | null = null;

let cachedProfileOptions: {
  fetchFn: typeof fetch;
  promise: Promise<TravelProfileOptionsResponse>;
} | null = null;

export async function fetchTravelFormOptions(): Promise<TravelFormOptionsResponse> {
  const currentFetch = globalThis.fetch;
  if (cachedFormOptions && cachedFormOptions.fetchFn === currentFetch) {
    return cachedFormOptions.promise;
  }
  const promise = (async () => {
    const response = await fetch(`${API_BASE_URL}/api/trips/metadata/options`);
    if (!response.ok) {
      throw new TripApiError("Unable to load travel form options.", response.status);
    }
    return (await response.json()) as TravelFormOptionsResponse;
  })().catch((err) => {
    if (cachedFormOptions?.promise === promise) {
      cachedFormOptions = null;
    }
    throw err;
  });
  cachedFormOptions = { fetchFn: currentFetch, promise };
  return promise;
}

export async function submitTravelPlanRequest(
  payload: TravelPlanRequestPayload,
  profileId?: string | null,
  useProfileContext = true,
  signal?: AbortSignal
): Promise<TravelPlanResponse> {
  const params = new URLSearchParams();
  if (profileId) {
    params.set("profile_id", profileId);
    if (!useProfileContext) {
      params.set("use_profile_context", "false");
    }
  }
  const query = params.toString() ? `?${params.toString()}` : "";
  return requestJson<TravelPlanResponse>(`/api/trips/plan${query}`, {
    method: "POST",
    body: payload,
    signal,
    networkErrorMessage: BACKEND_UNREACHABLE_MSG,
    fallbackErrorMessage: "Unable to process your travel planning request.",
    invalidShapeMessage: "Received an invalid trip response payload from server.",
    validator: isStructuredTravelPlanResponse,
  });
}

export async function fetchTravelPlanById(requestId: string): Promise<TravelPlanResponse> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}/api/trips/${encodeURIComponent(requestId)}`);
  } catch {
    throw new TripApiError(
      "Could not reach the TripMate AI backend service while retrieving saved trip data.",
      0
    );
  }

  if (!response.ok) {
    throw await parseApiError(
      response,
      response.status === 404
        ? `Saved trip '${requestId}' was not found.`
        : "Unable to retrieve trip status."
    );
  }

  const parsed: unknown = await response.json();
  if (!isStructuredTravelPlanResponse(parsed)) {
    throw new TripApiError("Received an invalid trip response payload from server.", 502);
  }
  return parsed;
}

export async function extractTravelIntent(
  payload: TravelIntentRequestPayload
): Promise<TravelIntentResponse> {
  return requestJson<TravelIntentResponse>("/api/trips/intent", {
    method: "POST",
    body: payload,
    networkErrorMessage: BACKEND_UNREACHABLE_MSG,
    fallbackErrorMessage: "Unable to extract travel intent from your request.",
    invalidShapeMessage: "Received an invalid travel intent payload from server.",
    validator: isStructuredTravelIntentResponse,
  });
}

export async function previewTravelIntent(
  payload: TravelIntentPreviewRequestPayload,
  signal?: AbortSignal
): Promise<TravelIntentPreviewResponse> {
  return requestJson<TravelIntentPreviewResponse>("/api/trips/intent/preview", {
    method: "POST",
    body: payload,
    signal,
    networkErrorMessage: BACKEND_UNREACHABLE_MSG,
    fallbackErrorMessage: "Unable to generate structured travel request preview.",
    invalidShapeMessage: "Received an invalid request preview payload from server.",
    validator: isStructuredIntentPreviewResponse,
  });
}

export async function startClarificationSession(
  payload: ClarificationStartPayload,
  signal?: AbortSignal
): Promise<ClarificationSessionResponse> {
  return requestJson<ClarificationSessionResponse>("/api/trips/clarification", {
    method: "POST",
    body: payload,
    signal,
    networkErrorMessage: BACKEND_UNREACHABLE_MSG,
    fallbackErrorMessage: "Unable to start multi-turn clarification session.",
    invalidShapeMessage: "Received an invalid clarification session payload from server.",
    validator: isStructuredClarificationResponse,
  });
}

export async function replyClarificationSession(
  sessionId: string,
  payload: ClarificationReplyPayload,
  signal?: AbortSignal
): Promise<ClarificationSessionResponse> {
  return requestJson<ClarificationSessionResponse>(
    `/api/trips/clarification/${encodeURIComponent(sessionId)}/reply`,
    {
      method: "POST",
      body: payload,
      signal,
      networkErrorMessage: BACKEND_UNREACHABLE_MSG,
      fallbackErrorMessage: "Unable to process your clarification reply.",
      invalidShapeMessage: "Received an invalid clarification reply payload from server.",
      validator: isStructuredClarificationResponse,
    }
  );
}

export async function fetchClarificationSession(
  sessionId: string,
  profileId?: string | null
): Promise<ClarificationSessionResponse> {
  const query = profileId ? `?profile_id=${encodeURIComponent(profileId)}` : "";
  return requestJson<ClarificationSessionResponse>(
    `/api/trips/clarification/${encodeURIComponent(sessionId)}${query}`,
    {
      method: "GET",
      networkErrorMessage: BACKEND_UNREACHABLE_MSG,
      fallbackErrorMessage: `Clarification session '${sessionId}' could not be retrieved.`,
      invalidShapeMessage: "Received an invalid clarification session payload from server.",
      validator: isStructuredClarificationResponse,
    }
  );
}

export async function previewTripModification(
  requestId: string,
  payload: TripModificationPreviewPayload
): Promise<TripModificationResponse> {
  return requestJson<TripModificationResponse>(
    `/api/trips/${encodeURIComponent(requestId)}/modify/preview`,
    {
      method: "POST",
      body: payload,
      networkErrorMessage: BACKEND_UNREACHABLE_MSG,
      fallbackErrorMessage: "Unable to preview trip modification.",
      invalidShapeMessage: "Received an invalid modification preview payload from server.",
      validator: isStructuredModificationResponse,
    }
  );
}

export async function executeTripModification(
  requestId: string,
  payload: TripModificationExecutePayload
): Promise<TripModificationResponse> {
  return requestJson<TripModificationResponse>(
    `/api/trips/${encodeURIComponent(requestId)}/modify`,
    {
      method: "POST",
      body: payload,
      networkErrorMessage: BACKEND_UNREACHABLE_MSG,
      fallbackErrorMessage: "Unable to execute trip modification.",
      invalidShapeMessage: "Received an invalid modification response payload from server.",
      validator: isStructuredModificationResponse,
    }
  );
}

export async function fetchTripModificationHistory(
  requestId: string
): Promise<TripModificationHistoryEntry[]> {
  return requestJson<TripModificationHistoryEntry[]>(
    `/api/trips/${encodeURIComponent(requestId)}/modifications`,
    {
      method: "GET",
      networkErrorMessage: BACKEND_UNREACHABLE_MSG,
      fallbackErrorMessage: "Unable to retrieve trip modification history.",
      invalidShapeMessage: "Received an invalid modification history payload from server.",
      validator: (val): val is TripModificationHistoryEntry[] => Array.isArray(val),
    }
  );
}

export async function fetchTravelProfileOptions(): Promise<TravelProfileOptionsResponse> {
  const currentFetch = globalThis.fetch;
  if (cachedProfileOptions && cachedProfileOptions.fetchFn === currentFetch) {
    return cachedProfileOptions.promise;
  }
  const promise = requestJson<TravelProfileOptionsResponse>(
    "/api/profiles/metadata/options",
    {
      method: "GET",
      networkErrorMessage: BACKEND_UNREACHABLE_MSG,
      fallbackErrorMessage: "Unable to load travel profile options.",
      invalidShapeMessage: "Received an invalid travel profile options payload from server.",
    }
  ).catch((err) => {
    if (cachedProfileOptions?.promise === promise) {
      cachedProfileOptions = null;
    }
    throw err;
  });
  cachedProfileOptions = { fetchFn: currentFetch, promise };
  return promise;
}

export async function createTravelProfile(
  payload: TravelProfileCreatePayload
): Promise<TravelProfileResponse> {
  return requestJson<TravelProfileResponse>("/api/profiles", {
    method: "POST",
    body: payload,
    networkErrorMessage: BACKEND_UNREACHABLE_MSG,
    fallbackErrorMessage: "Unable to create travel profile.",
    invalidShapeMessage: "Received an invalid travel profile response from server.",
    validator: isStructuredTravelProfileResponse,
  });
}

export async function fetchTravelProfile(profileId: string): Promise<TravelProfileResponse> {
  return requestJson<TravelProfileResponse>(
    `/api/profiles/${encodeURIComponent(profileId)}`,
    {
      method: "GET",
      networkErrorMessage: BACKEND_UNREACHABLE_MSG,
      fallbackErrorMessage: `Unable to retrieve travel profile '${profileId}'.`,
      invalidShapeMessage: "Received an invalid travel profile response from server.",
      validator: isStructuredTravelProfileResponse,
    }
  );
}

export async function updateTravelProfile(
  profileId: string,
  payload: TravelProfileUpdatePayload
): Promise<TravelProfileResponse> {
  return requestJson<TravelProfileResponse>(
    `/api/profiles/${encodeURIComponent(profileId)}`,
    {
      method: "PATCH",
      body: payload,
      networkErrorMessage: BACKEND_UNREACHABLE_MSG,
      fallbackErrorMessage: "Unable to update travel profile.",
      invalidShapeMessage: "Received an invalid travel profile response from server.",
      validator: isStructuredTravelProfileResponse,
    }
  );
}

export async function deleteTravelProfile(
  profileId: string
): Promise<TravelProfileDeleteResponse> {
  return requestJson<TravelProfileDeleteResponse>(
    `/api/profiles/${encodeURIComponent(profileId)}`,
    {
      method: "DELETE",
      networkErrorMessage: BACKEND_UNREACHABLE_MSG,
      fallbackErrorMessage: "Unable to delete travel profile.",
      invalidShapeMessage: "Received an invalid delete response from server.",
    }
  );
}

export async function fetchProfileTrips(
  profileId: string,
  includeAllVersions = false
): Promise<ProfileTripHistoryResponse> {
  const query = includeAllVersions ? "?include_all_versions=true" : "";
  return requestJson<ProfileTripHistoryResponse>(
    `/api/profiles/${encodeURIComponent(profileId)}/trips${query}`,
    {
      method: "GET",
      networkErrorMessage: BACKEND_UNREACHABLE_MSG,
      fallbackErrorMessage: "Unable to retrieve saved trip history.",
      invalidShapeMessage: "Received an invalid trip history payload from server.",
      validator: (val): val is ProfileTripHistoryResponse =>
        isObjectRecord(val) && Array.isArray(val.trips),
    }
  );
}

export async function fetchProfileTripLineage(
  profileId: string,
  requestId: string
): Promise<TripLineageResponse> {
  return requestJson<TripLineageResponse>(
    `/api/profiles/${encodeURIComponent(profileId)}/trips/${encodeURIComponent(requestId)}`,
    {
      method: "GET",
      networkErrorMessage: BACKEND_UNREACHABLE_MSG,
      fallbackErrorMessage: `Unable to retrieve saved trip '${requestId}'.`,
      invalidShapeMessage: "Received an invalid trip lineage payload from server.",
      validator: isStructuredTripLineageResponse,
    }
  );
}

export async function deleteProfileTrip(
  profileId: string,
  requestId: string,
  deleteLineage = true
): Promise<TripDeleteResponse> {
  const query = `?delete_lineage=${deleteLineage ? "true" : "false"}`;
  return requestJson<TripDeleteResponse>(
    `/api/profiles/${encodeURIComponent(profileId)}/trips/${encodeURIComponent(requestId)}${query}`,
    {
      method: "DELETE",
      networkErrorMessage: BACKEND_UNREACHABLE_MSG,
      fallbackErrorMessage: `Unable to delete saved trip '${requestId}'.`,
      invalidShapeMessage: "Received an invalid delete trip response from server.",
    }
  );
}

export async function fetchProfileClarifications(
  profileId: string
): Promise<ProfileClarificationListResponse> {
  return requestJson<ProfileClarificationListResponse>(
    `/api/profiles/${encodeURIComponent(profileId)}/clarifications`,
    {
      method: "GET",
      networkErrorMessage: BACKEND_UNREACHABLE_MSG,
      fallbackErrorMessage: "Unable to retrieve saved clarification sessions.",
      invalidShapeMessage: "Received an invalid clarification list payload from server.",
      validator: (val): val is ProfileClarificationListResponse =>
        isObjectRecord(val) && Array.isArray(val.sessions),
    }
  );
}

export async function fetchPersonalizedRecommendations(
  payload: RecommendationRequestPayload
): Promise<RecommendationResponse> {
  return requestJson<RecommendationResponse>("/api/recommendations", {
    method: "POST",
    body: payload,
    networkErrorMessage: BACKEND_UNREACHABLE_MSG,
    fallbackErrorMessage: "Unable to generate personalized recommendations.",
    invalidShapeMessage: "Received an invalid recommendation payload from server.",
    validator: isStructuredRecommendationResponse,
  });
}

export async function fetchProfileRecommendations(
  profileId: string,
  destination?: string
): Promise<RecommendationResponse> {
  const query = destination ? `?destination=${encodeURIComponent(destination)}` : "";
  return requestJson<RecommendationResponse>(
    `/api/recommendations/profile/${encodeURIComponent(profileId)}${query}`,
    {
      method: "GET",
      networkErrorMessage: BACKEND_UNREACHABLE_MSG,
      fallbackErrorMessage: "Unable to load profile-based recommendations.",
      invalidShapeMessage: "Received an invalid recommendation payload from server.",
      validator: isStructuredRecommendationResponse,
    }
  );
}

export interface BuddyChatHistoryItem {
  role: "user" | "assistant";
  content: string;
}

export async function sendBuddyChatMessage(
  payload: {
    message: string;
    history: BuddyChatHistoryItem[];
    profile_id?: string | null;
  },
  signal?: AbortSignal
): Promise<{ reply: string; provider_id?: string | null; warning?: string | null }> {
  return requestJson<{ reply: string; provider_id?: string | null; warning?: string | null }>(
    "/api/trips/chat",
    {
      method: "POST",
      body: payload,
      signal,
      networkErrorMessage: BACKEND_UNREACHABLE_MSG,
      fallbackErrorMessage: "TripMate Buddy could not reply right now.",
      invalidShapeMessage: "Received an invalid reply from TripMate Buddy.",
      validator: (d): d is { reply: string; provider_id?: string | null; warning?: string | null } =>
        isObjectRecord(d) && typeof d.reply === "string",
    }
  );
}

export interface FlightAvailabilityVerifyResponse {
  provider_id: string;
  offer_id?: string | null;
  availability_status: "AVAILABLE" | "UNAVAILABLE" | "UNKNOWN";
  is_bookable?: boolean | null;
  available_seats?: number | null;
  total_seats?: number | null;
  total_price?: number | null;
  currency?: string | null;
  expires_at?: string | null;
  checked_at?: string | null;
}

export async function verifyFlightAvailability(payload: {
  offer_id?: string | null;
  origin_iata?: string | null;
  destination_iata?: string | null;
  departure_date?: string | null;
  carrier_code?: string | null;
  flight_number?: string | null;
  adults?: number;
  currency?: string;
}): Promise<FlightAvailabilityVerifyResponse> {
  return requestJson<FlightAvailabilityVerifyResponse>("/api/trips/flights/verify", {
    method: "POST",
    body: payload,
    networkErrorMessage: BACKEND_UNREACHABLE_MSG,
    fallbackErrorMessage: "Unable to verify flight availability.",
    invalidShapeMessage: "Received an invalid availability verification response.",
    validator: (d): d is FlightAvailabilityVerifyResponse =>
      isObjectRecord(d) && typeof d.availability_status === "string",
  });
}
