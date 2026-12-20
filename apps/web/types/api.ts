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
