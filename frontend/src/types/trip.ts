export type CurrencyCode = "INR" | "USD" | "EUR" | "GBP" | "AED";

export type TransportPreference = "any" | "flight" | "train" | "bus";

export type WorkflowStatus =
  | "initialized"
  | "completed"
  | "completed_with_warnings"
  | "failed";

export type WorkflowStepStatusValue = "completed" | "pending" | "skipped" | "failed";

export type AgentExecutionStatusValue =
  | "pending"
  | "running"
  | "completed"
  | "failed"
  | "skipped";

export type ValidationOverallStatus = "valid" | "valid_with_warnings" | "invalid";

export type DataKind =
  | "live_provider"
  | "estimate"
  | "static_reference"
  | "unavailable";

export interface TravelPlanRequestPayload {
  source: string;
  destination: string;
  departure_date: string;
  return_date: string;
  travelers: number;
  total_budget: number | null;
  currency: CurrencyCode;
  travel_preferences: string[];
  transport_preference: TransportPreference;
  include_hotel_recommendations: boolean;
  must_visit_places?: string[];
}

export interface WorkflowStepStatus {
  id: string;
  label: string;
  status: WorkflowStepStatusValue;
}

export interface AgentExecutionRecord {
  agent_id: string;
  display_name: string;
  status: AgentExecutionStatusValue;
  implemented: boolean;
  started_at: string | null;
  completed_at: string | null;
  message: string | null;
  error: string | null;
}

export interface AgentErrorRecord {
  agent_id: string;
  error_type: string;
  message: string;
  error_category: string;
  is_critical: boolean;
  node_id: string | null;
  timestamp: string;
}

export interface ProviderSourceMeta {
  domain: string;
  provider_id: string | null;
  data_kind: DataKind;
  retrieved_at: string | null;
  attribution: string | null;
  status: string;
}

export interface ExternalLinkRecord {
  label: string;
  url: string;
  category: "flight" | "train" | "bus" | "hotel" | "activity" | "provider";
  provider_id: string | null;
  is_booking_completed: boolean;
}

export interface TripOverviewSummary {
  request_id: string;
  source: string;
  destination: string;
  departure_date: string;
  return_date: string;
  trip_duration_days: number;
  travelers: number;
  total_budget: number | null;
  currency: string;
  travel_preferences: string[];
  transport_preference: string;
  include_hotel_recommendations: boolean;
  must_visit_places?: string[];
  highlights: string[];
}

export interface TransportOptionSummary {
  mode: "flight" | "train" | "bus" | "public_transit";
  direction?: "outbound" | "return";
  journey_date?: string | null;
  title: string;
  provider_id: string;
  data_kind: "live_provider" | "estimate" | "static_reference";
  carrier_or_operator: string | null;
  service_number?: string | null;
  route: string | null;
  origin_name?: string | null;
  destination_name?: string | null;
  departure_time: string | null;
  arrival_time: string | null;
  departure_timezone?: string | null;
  arrival_timezone?: string | null;
  duration_minutes: number | null;
  stops?: number | null;
  travel_class?: string | null;
  price: number | null;
  fare_basis?: "total" | "per_person";
  currency: string | null;
  offer_id?: string | null;
  availability_status: string | null;
  availability_provider?: string | null;
  available_seats?: number | null;
  total_seats?: number | null;
  availability_detail?: string | null;
  availability_checked_at?: string | null;
  external_url: string | null;
}

export interface TransportSectionSummary {
  status: "available" | "partial" | "skipped" | "failed" | "unavailable";
  flights_status: string;
  trains_status: string;
  buses_status: string;
  options: TransportOptionSummary[];
  alternatives_count: number;
  notes: string[];
}

export interface AccommodationOptionSummary {
  name: string;
  category: string | null;
  address: string | null;
  coordinates?: PlaceCoordinates | null;
  distance_meters?: number | null;
  amenities?: string[];
  stars?: number | null;
  rating?: number | null;
  reviews?: number | null;
  price_per_night?: number | null;
  total_price?: number | null;
  currency?: string | null;
  phone?: string | null;
  website: string | null;
  image_url?: string | null;
  provider_id: string;
  data_kind: "static_reference" | "live_provider";
  is_bookable: boolean;
  price_available: boolean;
}

export interface HotelSectionSummary {
  status: "available" | "skipped" | "failed" | "unavailable";
  supports_live_pricing: boolean;
  supports_live_availability: boolean;
  accommodations: AccommodationOptionSummary[];
  total_found: number;
  attribution: string | null;
  notes: string[];
}

export interface ActivityOptionSummary {
  name: string;
  category: string | null;
  address: string | null;
  coordinates?: PlaceCoordinates | null;
  distance_meters?: number | null;
  opening_hours: string | null;
  website: string | null;
  image_url?: string | null;
  provider_id: string;
  data_kind: "static_reference" | "live_provider";
}

export interface DestinationActivitiesSummary {
  status: "available" | "skipped" | "failed" | "unavailable";
  destination: string | null;
  activities: ActivityOptionSummary[];
  total_found: number;
  attribution: string | null;
  notes: string[];
}

export interface PlaceCoordinates {
  latitude: number;
  longitude: number;
}

export interface ItineraryActivityItem {
  title: string;
  category: "attraction" | "meal" | "free_time" | "transit" | "accommodation";
  description: string;
  start_time: string;
  end_time: string;
  duration_minutes: number;
  location_name: string | null;
  address: string | null;
  coordinates: PlaceCoordinates | null;
  travel_distance_meters: number | null;
  travel_duration_seconds: number | null;
  source_place_id: string | null;
  source_provider: string | null;
  is_confirmed: boolean;
  data_source_note: string | null;
}

export interface ItineraryDayItem {
  day_number: number;
  date: string | null;
  title: string;
  weather_summary: string | null;
  accommodation_base: string | null;
  activities: string[];
  items: ItineraryActivityItem[];
  notes: string | null;
}

export interface ItinerarySectionSummary {
  status: "available" | "partial" | "unavailable" | "failed";
  trip_duration_days: number;
  days: ItineraryDayItem[];
  notes: string[];
}

export interface BudgetCategoryItem {
  category: string;
  estimated_amount: number;
  currency: string;
  status: "quoted" | "estimated" | "unknown" | "partially_quoted";
  percentage: number | null;
  source_provider: string | null;
  notes: string | null;
}

export interface OptimizationRecommendation {
  category: "transport" | "accommodation" | "itinerary" | "budget";
  title: string;
  description: string;
  potential_savings: number | null;
  currency: string | null;
}

export interface BudgetSectionSummary {
  status: "available" | "incomplete_pricing" | "unavailable" | "failed";
  currency: string;
  user_budget: number | null;
  total_estimated: number | null;
  quoted_total?: number;
  estimated_guidance_total?: number;
  per_person_estimated: number | null;
  budget_delta: number | null;
  within_budget?: boolean | null;
  budget_fit_status: string | null;
  llm_guidance?: string | null;
  unconverted_totals: Record<string, number>;
  categories: BudgetCategoryItem[];
  missing_cost_categories: string[];
  recommendations: OptimizationRecommendation[];
  notes: string[];
}

export interface UnavailableSectionInfo {
  section: string;
  status: "skipped" | "failed" | "unavailable" | "incomplete";
  reason: string;
}

export interface FinalTripResponse {
  request_id: string;
  generated_at: string;
  workflow_status: WorkflowStatus;
  validation_status: ValidationOverallStatus | null;
  is_consistent: boolean | null;
  booking_completed: boolean;
  summary_text: string;
  trip_summary: TripOverviewSummary;
  transport: TransportSectionSummary;
  hotels: HotelSectionSummary;
  destination_activities: DestinationActivitiesSummary;
  itinerary: ItinerarySectionSummary;
  budget: BudgetSectionSummary;
  warnings: string[];
  unavailable_sections: UnavailableSectionInfo[];
  provider_sources: ProviderSourceMeta[];
  external_links: ExternalLinkRecord[];
}

export interface TravelPlanResponse {
  request_id: string;
  profile_id?: string | null;
  status: WorkflowStatus;
  phase: string;
  message: string;
  created_at: string;
  trip_duration_days: number;
  normalized_request: TravelPlanRequestPayload;
  next_route: string;
  workflow_steps: WorkflowStepStatus[];
  final_response?: FinalTripResponse | null;
  warnings?: string[];
  workflow_errors?: AgentErrorRecord[];
  agent_statuses?: Record<string, AgentExecutionRecord>;
}

export interface TravelFormOptionsResponse {
  currencies: CurrencyCode[];
  travel_preferences: string[];
  transport_preferences: Array<{ value: TransportPreference; label: string }>;
}

export interface ApiErrorBody {
  message?: string;
  errors?: Record<string, string>;
  detail?: unknown;
  request_id?: string;
  status?: WorkflowStatus;
}

/* ============================================================
 * Phase 6: Natural Language Intent, Clarification & Modification
 * ============================================================ */

export type LLMProviderId = "gemini" | "groq" | "openrouter" | "llm";

export type FieldExtractionStatus =
  | "extracted"
  | "missing"
  | "unspecified"
  | "unresolved";

export interface ExtractedField<T> {
  status: FieldExtractionStatus;
  value: T | null;
  raw_text?: string | null;
  confidence?: number | null;
  notes?: string | null;
}

export interface TravelIntent {
  source: ExtractedField<string>;
  destination: ExtractedField<string>;
  departure_date: ExtractedField<string>;
  return_date: ExtractedField<string>;
  trip_duration_days: ExtractedField<number>;
  travelers: ExtractedField<number>;
  total_budget: ExtractedField<number>;
  currency: ExtractedField<CurrencyCode>;
  transport_preference: ExtractedField<TransportPreference>;
  include_hotel_recommendations: ExtractedField<boolean>;
  travel_preferences: ExtractedField<string[]>;
  interests_and_activities: ExtractedField<string[]>;
  accommodation_preferences: ExtractedField<string[]>;
  constraints: ExtractedField<string[]>;
}

export interface TravelIntentRequestPayload {
  query: string;
  reference_date?: string | null;
}

export interface IntentExtractionErrorDetail {
  error_type: string;
  category:
    | "configuration"
    | "unavailable"
    | "timeout"
    | "invalid_json"
    | "validation_error"
    | "upstream_error"
    | "internal_error";
  message: string;
  retryable: boolean;
}

export interface TravelIntentResponse {
  request_id: string;
  status: "extracted" | "incomplete" | "failed";
  provider: string;
  model_id: string;
  fallback_used?: boolean;
  created_at: string;
  extracted_intent: TravelIntent | null;
  missing_required_fields: string[];
  unresolved_fields: string[];
  unspecified_fields: string[];
  warnings: string[];
  error?: IntentExtractionErrorDetail | null;
}

export type DateResolutionStatus =
  | "explicit"
  | "resolved_from_reference"
  | "derived_from_duration"
  | "missing"
  | "unresolved"
  | "conflict";

export interface DateResolutionSummary {
  reference_date: string | null;
  departure_date: string | null;
  departure_status: DateResolutionStatus;
  return_date: string | null;
  return_status: DateResolutionStatus;
  trip_duration_days: number | null;
  clarification_required: boolean;
  clarification_reason: string | null;
}

export interface PreservedIntentContext {
  trip_duration_days: number | null;
  interests_and_activities: string[];
  accommodation_preferences: string[];
  constraints: string[];
  profile_id?: string | null;
  profile_applied_fields?: string[];
  dietary_preferences?: string[];
  accessibility_preferences?: string[];
  preferred_trip_pace?: string | null;
  travel_style?: string | null;
}

export interface TravelIntentPreviewRequestPayload {
  intent: TravelIntent;
  reference_date?: string | null;
  profile_id?: string | null;
}

export interface TravelIntentPreviewResponse {
  request_id: string;
  status: "ready" | "incomplete" | "validation_error";
  ready: boolean;
  created_at: string;
  travel_request: TravelPlanRequestPayload | null;
  mapped_fields: Record<string, unknown>;
  preserved_context: PreservedIntentContext;
  date_resolution: DateResolutionSummary;
  missing_required_fields: string[];
  unresolved_fields: string[];
  unspecified_fields: string[];
  warnings: string[];
  clarification_requirements: string[];
  validation_errors: Record<string, string>;
}

export type ClarificationSessionStatus = "collecting" | "ready" | "expired";

export interface ClarificationTurn {
  role: "user" | "assistant";
  content: string;
  target_field?: string | null;
  timestamp: string;
}

export interface ClarificationQuestion {
  target_field: string;
  question: string;
  reason: "missing" | "unresolved" | "conflict";
}

export interface ClarificationStartPayload {
  query: string;
  reference_date?: string | null;
  profile_id?: string | null;
}

export interface ClarificationReplyPayload {
  answer: string;
  reference_date?: string | null;
}

export interface ClarificationSessionResponse {
  session_id: string;
  status: ClarificationSessionStatus;
  provider: string;
  model_id: string;
  fallback_used?: boolean;
  original_query: string;
  accumulated_intent: TravelIntent;
  conversation_history: ClarificationTurn[];
  current_question: ClarificationQuestion | null;
  missing_required_fields: string[];
  unresolved_fields: string[];
  unspecified_fields: string[];
  ready: boolean;
  travel_request: TravelPlanRequestPayload | null;
  preserved_context: PreservedIntentContext;
  date_resolution: DateResolutionSummary;
  warnings: string[];
  validation_errors: Record<string, string>;
  reference_date?: string | null;
  profile_id?: string | null;
  created_at: string;
  updated_at: string;
  expires_at: string;
}

export type TripModificationFieldStatus =
  | "changed"
  | "unchanged"
  | "unresolved"
  | "conflicting";

export type TripModificationStatus =
  | "ready"
  | "needs_clarification"
  | "conflict"
  | "completed"
  | "completed_with_warnings"
  | "failed";

export interface TripModificationField<T> {
  status: TripModificationFieldStatus;
  value: T | null;
  raw_text?: string | null;
  notes?: string | null;
}

export interface TripModification {
  source: TripModificationField<string>;
  destination: TripModificationField<string>;
  departure_date: TripModificationField<string>;
  return_date: TripModificationField<string>;
  trip_duration_days: TripModificationField<number>;
  duration_delta_days: TripModificationField<number>;
  travelers: TripModificationField<number>;
  total_budget: TripModificationField<number>;
  currency: TripModificationField<CurrencyCode>;
  transport_preference: TripModificationField<TransportPreference>;
  include_hotel_recommendations: TripModificationField<boolean>;
  travel_preferences: TripModificationField<string[]>;
  interests_and_activities: TripModificationField<string[]>;
  accommodation_preferences: TripModificationField<string[]>;
  constraints: TripModificationField<string[]>;
  budget_optimization_requested: boolean;
}

export interface TripModificationPreviewPayload {
  request_id?: string | null;
  message: string;
  session_id?: string | null;
  reference_date?: string | null;
}

export interface TripModificationExecutePayload {
  confirmed: boolean;
  modified_request?: TravelPlanRequestPayload | null;
  message?: string | null;
  modification?: TripModification | null;
  changed_fields?: string[];
  session_id?: string | null;
  reference_date?: string | null;
}

export interface ModificationChangeEntry {
  field: string;
  previous_value: unknown;
  new_value: unknown;
}

export interface TripModificationHistoryEntry {
  modification_id: string;
  timestamp: string;
  original_request_id: string;
  parent_request_id: string;
  resulting_request_id: string | null;
  version: number;
  status: TripModificationStatus;
  message: string;
  changed_fields: string[];
  changes: ModificationChangeEntry[];
  summary: string;
}

export interface TripModificationResponse {
  modification_id: string;
  original_request_id: string;
  parent_request_id: string;
  resulting_request_id: string | null;
  version: number;
  status: TripModificationStatus;
  ready_to_execute: boolean;
  original_request: TravelPlanRequestPayload;
  modification: TripModification;
  changed_fields: string[];
  changes: ModificationChangeEntry[];
  unchanged_fields: string[];
  unresolved_instructions: string[];
  conflicting_instructions: string[];
  clarification_question: ClarificationQuestion | null;
  clarification_requirements: string[];
  updated_request_preview: TravelPlanRequestPayload | null;
  updated_plan: TravelPlanResponse | null;
  preserved_context: PreservedIntentContext;
  warnings: string[];
  validation_errors: Record<string, string>;
  modification_history: TripModificationHistoryEntry[];
  session_id?: string | null;
  created_at: string;
}

/* ============================================================
 * Phase 7 Step 7.1: Persistent User Travel Profile
 * ============================================================ */

export type TripPace = "relaxed" | "balanced" | "packed";

export type TravelStyle =
  | "budget"
  | "mid_range"
  | "luxury"
  | "backpacking"
  | "family"
  | "solo";

export interface BudgetRange {
  min_amount: number | null;
  max_amount: number | null;
}

export interface AccommodationPreferences {
  preferred_types: string[];
  preferred_amenities: string[];
  include_hotel_recommendations: boolean | null;
  notes: string | null;
}

export interface AccommodationPreferencesPatch {
  preferred_types?: string[] | null;
  preferred_amenities?: string[] | null;
  include_hotel_recommendations?: boolean | null;
  notes?: string | null;
}

export interface UserTravelProfile {
  profile_id: string;
  display_name: string | null;
  preferred_travel_types: string[];
  preferred_destinations: string[];
  budget_range: BudgetRange | null;
  preferred_currency: CurrencyCode | null;
  preferred_transport_modes: TransportPreference[];
  accommodation_preferences: AccommodationPreferences;
  interests_and_activities: string[];
  dietary_preferences: string[];
  accessibility_preferences: string[];
  preferred_trip_pace: TripPace | null;
  travel_style: TravelStyle | null;
  created_at: string;
  updated_at: string;
  version: number;
}

export interface TravelProfileCreatePayload {
  profile_id?: string | null;
  display_name?: string | null;
  preferred_travel_types?: string[];
  preferred_destinations?: string[];
  budget_range?: BudgetRange | null;
  preferred_currency?: CurrencyCode | null;
  preferred_transport_modes?: TransportPreference[];
  accommodation_preferences?: Partial<AccommodationPreferences>;
  interests_and_activities?: string[];
  dietary_preferences?: string[];
  accessibility_preferences?: string[];
  preferred_trip_pace?: TripPace | null;
  travel_style?: TravelStyle | null;
}

export interface TravelProfileUpdatePayload {
  display_name?: string | null;
  preferred_travel_types?: string[] | null;
  preferred_destinations?: string[] | null;
  budget_range?: Partial<BudgetRange> | null;
  preferred_currency?: CurrencyCode | null;
  preferred_transport_modes?: TransportPreference[] | null;
  accommodation_preferences?: AccommodationPreferencesPatch | null;
  interests_and_activities?: string[] | null;
  dietary_preferences?: string[] | null;
  accessibility_preferences?: string[] | null;
  preferred_trip_pace?: TripPace | null;
  travel_style?: TravelStyle | null;
}

export interface TravelProfileResponse {
  profile: UserTravelProfile;
  has_saved_preferences: boolean;
  message: string;
}

export interface TravelProfileDeleteResponse {
  deleted: boolean;
  profile_id: string;
  message: string;
}

export interface TravelProfileOptionsResponse {
  currencies: CurrencyCode[];
  travel_preferences: string[];
  transport_preferences: Array<{ value: TransportPreference; label: string }>;
  trip_paces: Array<{ value: TripPace; label: string }>;
  travel_styles: Array<{ value: TravelStyle; label: string }>;
}

/* ============================================================
 * Phase 7 Step 7.2: Persistent Trip History & Session Continuity
 * ============================================================ */

export interface SavedTripSummary {
  request_id: string;
  original_request_id: string;
  parent_request_id?: string | null;
  profile_id?: string | null;
  version: number;
  latest_version: number;
  versions_count: number;
  status: WorkflowStatus;
  source: string;
  destination: string;
  departure_date: string;
  return_date: string;
  trip_duration_days: number;
  travelers: number;
  total_budget: number | null;
  currency: CurrencyCode;
  summary_text: string;
  created_at: string;
  updated_at: string;
  has_modifications: boolean;
}

export interface ProfileTripHistoryResponse {
  profile_id: string;
  trips: SavedTripSummary[];
  total_count: number;
}

export interface TripLineageResponse {
  original_request_id: string;
  active_request_id: string;
  profile_id?: string | null;
  versions: TravelPlanResponse[];
  modification_history: TripModificationHistoryEntry[];
  total_versions: number;
}

export interface TripDeleteResponse {
  deleted: boolean;
  request_id: string;
  deleted_request_ids: string[];
  profile_id?: string | null;
  message: string;
}

export interface ClarificationSessionSummary {
  session_id: string;
  profile_id?: string | null;
  original_query: string;
  status: ClarificationSessionStatus;
  ready: boolean;
  destination?: string | null;
  created_at: string;
  updated_at: string;
  expires_at: string;
}

export interface ProfileClarificationListResponse {
  profile_id: string;
  sessions: ClarificationSessionSummary[];
  total_count: number;
}

/* ============================================================
 * Phase 7 Step 7.3: Personalized Recommendations
 * ============================================================ */

export interface RecommendationRequestPayload {
  profile_id?: string | null;
  request_id?: string | null;
  destination?: string | null;
  travel_preferences?: string[] | null;
  interests?: string[] | null;
  budget_amount?: number | null;
  currency?: CurrencyCode | null;
  transport_preference?: TransportPreference | null;
  travel_style?: TravelStyle | null;
  preferred_trip_pace?: TripPace | null;
  accommodation_types?: string[] | null;
  accessibility_requirements?: string[] | null;
  include_accommodations?: boolean;
  include_activities?: boolean;
  max_results_per_category?: number;
}

export interface ScoreFactor {
  factor: string;
  points: number;
  reason: string;
}

export interface RecommendationSufficiency {
  has_profile: boolean;
  has_trip_history: boolean;
  has_request_preferences: boolean;
  sufficient_for_personalization: boolean;
  missing_signals: string[];
}

export interface EffectiveRecommendationContext {
  profile_id?: string | null;
  active_destination?: string | null;
  travel_preferences: string[];
  interests: string[];
  budget_amount?: number | null;
  budget_range_min?: number | null;
  budget_range_max?: number | null;
  currency?: string | null;
  transport_modes: string[];
  travel_style?: string | null;
  preferred_trip_pace?: string | null;
  accommodation_types: string[];
  dietary_preferences: string[];
  accessibility_preferences: string[];
  visited_destinations: string[];
  applied_overrides: string[];
}

export interface DestinationRecommendation {
  destination: string;
  country_or_region: string;
  match_score: number;
  score_breakdown: ScoreFactor[];
  matched_preferences: string[];
  previously_visited: boolean;
  explanation: string;
  suitability_tags: string[];
  source_attribution: string;
}

export interface ActivityRecommendation {
  name: string;
  place_id: string;
  category?: string | null;
  address?: string | null;
  opening_hours?: string | null;
  website?: string | null;
  distance_meters?: number | null;
  match_score: number;
  score_breakdown: ScoreFactor[];
  matched_preferences: string[];
  explanation: string;
  provider_id: string;
  data_kind: "static_reference" | "live_provider";
  retrieved_at?: string | null;
}

export interface AccommodationRecommendation {
  name: string;
  place_id: string;
  category?: string | null;
  address?: string | null;
  website?: string | null;
  distance_meters?: number | null;
  match_score: number;
  score_breakdown: ScoreFactor[];
  matched_preferences: string[];
  explanation: string;
  provider_id: string;
  data_kind: "static_reference" | "live_provider";
  is_bookable: boolean;
  price_available: boolean;
  supports_live_pricing: boolean;
  retrieved_at?: string | null;
}

export interface StyleBudgetSuitability {
  status: "aligned" | "caution" | "insufficient_data";
  compatibility_score?: number | null;
  budget_suitability: string;
  travel_style_summary: string;
  pace_summary: string;
  transport_summary: string;
  dietary_and_accessibility_notes: string[];
  recommendations: string[];
}

export interface RecommendationResponse {
  recommendation_id: string;
  status: "completed" | "partial" | "insufficient_data" | "failed";
  generated_at: string;
  profile_id?: string | null;
  active_destination?: string | null;
  sufficiency: RecommendationSufficiency;
  effective_context: EffectiveRecommendationContext;
  destinations: DestinationRecommendation[];
  activities: ActivityRecommendation[];
  accommodations: AccommodationRecommendation[];
  suitability_assessment: StyleBudgetSuitability;
  provider_sources: ProviderSourceMeta[];
  warnings: string[];
  insufficient_data_reasons: string[];
}
