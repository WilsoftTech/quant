/**
 * Types mirroring the backend API contract (services/api/app/schemas).
 * Monetary and ratio values arrive as strings and must never be parsed with parseFloat for
 * any authoritative purpose.
 */

export type DataMode = "LIVE" | "MOCK";
export type FreshnessState = "LIVE" | "STALE" | "MOCK" | "UNAVAILABLE";
export type HealthStatus = "HEALTHY" | "DEGRADED" | "UNAVAILABLE" | "DISABLED" | "UNKNOWN";
export type CapabilityStatus =
  | "VERIFIED_LIVE"
  | "DOCUMENTED_NOT_TESTED"
  | "REQUIRES_AUTHENTICATION"
  | "REQUIRES_MERCHANT_APPROVAL"
  | "UNSUPPORTED"
  | "BLOCKED"
  | "UNKNOWN"
  | "SIMULATED";

export interface ResponseMeta {
  request_id: string | null;
  generated_at: string;
  data_mode: DataMode | null;
}

export interface ApiEnvelope<T> {
  data: T;
  meta: ResponseMeta;
}

export interface ApiErrorBody {
  error: {
    code: string;
    message: string;
    request_id: string | null;
    details?: Record<string, unknown>;
  };
}

export interface TradingPair {
  asset: string;
  fiat: string;
}

export interface SafetyStatus {
  read_only: true;
  live_trading_enabled: false;
  withdrawals_enabled: false;
  payment_automation_enabled: false;
  financial_mutation_endpoints: 0;
}

export interface IntegrationStatus {
  name: string;
  status: "reserved_inactive" | "active";
  planned_phase: string;
}

export interface SystemInfo {
  name: string;
  version: string;
  phase: string;
  environment: "development" | "test" | "production";
  data_mode: DataMode;
  active_provider: string;
  timezone: string;
  default_pair: TradingPair;
  authentication: "not_implemented";
  docs_enabled: boolean;
  ingestion_enabled: boolean;
  safety: SafetyStatus;
  integrations: IntegrationStatus[];
}

export interface ProviderCapability {
  capability: string;
  status: CapabilityStatus;
  implemented: boolean;
  notes: string | null;
  verified_on: string | null;
}

export interface ProviderSummary {
  id: string;
  display_name: string;
  data_mode: DataMode;
  enabled: boolean;
  active: boolean;
  capabilities: ProviderCapability[];
}

export interface ProviderHealth {
  provider_id: string;
  status: HealthStatus;
  data_mode: DataMode;
  checked_at: string | null;
  latency_ms: number | null;
  error_code: string | null;
  message: string | null;
  cached: boolean;
}

export interface DataFreshness {
  state: FreshnessState;
  observed_at: string | null;
  max_age_seconds: number | null;
}

export interface PaymentMethod {
  identifier: string;
  name: string;
}

export interface SupportedMarket {
  pair: TradingPair;
  symbol: string;
  provider_id: string;
  data_mode: DataMode;
  availability: "AVAILABLE" | "UNAVAILABLE";
  payment_methods: PaymentMethod[];
  freshness: DataFreshness;
  note: string | null;
  error: { code: string; message: string; retryable: boolean } | null;
}

export type CheckStatus = "ok" | "failed" | "not_configured" | "degraded" | "unknown";

export interface DependencyCheck {
  name: string;
  mandatory: boolean;
  status: CheckStatus;
  detail: string | null;
  latency_ms: number | null;
}

export interface ReadinessReport {
  status: "ready" | "not_ready";
  checks: DependencyCheck[];
  timestamp: string;
}

/* --- Phase 02: market-data ingestion --------------------------------------------------- */

export type TradeDirection = "USER_BUYS_ASSET" | "USER_SELLS_ASSET";
export type CycleOutcome = "SUCCESS" | "PARTIAL" | "FAILED";
export type SnapshotStatus = "OK" | "FAILED";
export type AlertType = "PROVIDER_UNAVAILABLE" | "PROVIDER_RATE_LIMITED" | "DATA_STALE";
export type AlertSeverity = "WARNING" | "CRITICAL";

export interface AlertView {
  alert_type: AlertType;
  severity: AlertSeverity;
  message: string;
  opened_at: string;
  resolved_at: string | null;
  provider_id: string;
}

export interface RetentionView {
  advertisement_days: number;
  market_summary_days: number;
  health_check_days: number;
  alert_days: number;
}

export interface IngestionStatus {
  enabled: boolean;
  running: boolean;
  provider_id: string;
  data_mode: DataMode;
  pair: TradingPair;
  payment_method_ids: string[];
  queries: number;
  interval_seconds: number;
  request_spacing_seconds: number;
  ads_per_query: number;
  flush_interval_seconds: number;
  stale_after_seconds: number;
  storage_configured: boolean;
  running_since: string | null;
  cycles_completed: number;
  last_cycle_started_at: string | null;
  last_cycle_finished_at: string | null;
  last_cycle_outcome: CycleOutcome | null;
  last_cycle_rate_limited: boolean;
  consecutive_failed_cycles: number;
  backoff_level: number;
  next_cycle_at: string | null;
  buffered_snapshots: number;
  dropped_snapshots: number;
  last_flush_at: string | null;
  last_flush_failed: boolean;
  retention: RetentionView;
  last_retention: {
    ran_at: string;
    advertisements: number;
    market_snapshots: number;
    health_checks: number;
    alerts: number;
  } | null;
  freshness_counts: Partial<Record<FreshnessState, number>>;
  active_alerts: AlertView[];
}

/** Decimal fields are strings; never parse them with parseFloat. */
export interface SnapshotSummary {
  ad_count: number;
  best_price: string | null;
  worst_price: string | null;
  total_available_quantity: string;
  merchant_ad_count: number;
}

export interface AdvertisementView {
  rank: number;
  advertisement_id: string;
  price: string;
  available_quantity: string;
  min_limit: string;
  max_limit: string;
  limit_unit: "ASSET" | "FIAT";
  limit_unit_verified: boolean;
  payment_method_ids: string[];
  payment_window_minutes: number | null;
  /** Keyed pseudonym. Advertiser nicknames are never exposed. */
  advertiser_key: string;
  is_merchant: boolean;
  month_order_count: number | null;
  month_completion_ratio: string | null;
  positive_feedback_ratio: string | null;
}

export interface LatestSnapshot {
  key: string;
  pair: TradingPair;
  direction: TradeDirection;
  payment_method_id: string;
  provider_id: string;
  data_mode: DataMode;
  freshness: DataFreshness;
  truncated_by_provider: boolean;
  summary: SnapshotSummary | null;
  advertisements: AdvertisementView[];
  last_attempt_at: string | null;
  last_attempt_status: SnapshotStatus | null;
  last_error_code: string | null;
}
