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
  status: "reserved_inactive" | "active" | "disabled";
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

// --- Phase 03: arbitrage and profitability engine ------------------------------------------
// Decimal values are strings (never parsed through a binary float).

export type OpportunityState = "DETECTED" | "ACTIVE" | "EXPIRED" | "INVALIDATED";
export type OpportunityKind = "SAME_RAIL" | "CROSS_RAIL";
export type Profitability = "NET_PROFITABLE" | "GROSS_ONLY" | "NOT_PROFITABLE";
export type EndReason = "DATA_STALE" | "AD_GONE" | "NO_LONGER_QUALIFIES" | "ENGINE_RESTARTED";
export type MerchantGrade = "A" | "B" | "C" | "D";
export type SizeBound =
  | "BUY_AD_QUANTITY"
  | "SELL_AD_QUANTITY"
  | "BUY_AD_LIMIT"
  | "SELL_AD_LIMIT"
  | "SEND_RAIL_LIMIT"
  | "RECEIVE_RAIL_LIMIT"
  | "CAPITAL_CEILING";
export type EvaluationWarning =
  | "LIMIT_UNIT_UNVERIFIED"
  | "NO_CAPITAL_CEILING"
  | "SEND_RAIL_LIMIT_UNKNOWN"
  | "RECEIVE_RAIL_LIMIT_UNKNOWN"
  | "LOW_HISTORY_COUNTERPARTY"
  | "TIME_UNKNOWN";

export interface MerchantScore {
  score: string;
  grade: MerchantGrade;
  incomplete: boolean;
  low_history: boolean;
}

export interface LegView {
  direction: TradeDirection;
  payment_method_id: string;
  observed_at: string;
  advertisement: AdvertisementView;
  counterparty: MerchantScore;
}

export interface Blocker {
  code: string;
  subject: string;
  message: string;
}

export interface TariffRef {
  key: string;
  version: number;
  content_sha256: string;
}

export interface ProfitGate {
  status: "PASSED" | "BLOCKED";
  checked_on: string | null;
  blockers: Blocker[];
  tariffs: TariffRef[];
}

export interface ProjectionLine {
  kind: "CHARGE" | "TAX" | "ROUNDING" | "ASSUMPTION";
  code: string;
  description: string;
  rail: string | null;
  /** Effect on the result, in fiat. */
  amount: string;
  /** What is charged, in its own currency (exchange fees are taken in the asset). */
  charged: string | null;
  charged_currency: string | null;
  tariff: TariffRef | null;
}

export interface NetProjection {
  basis: "PROJECTED";
  lines: ProjectionLine[];
  asset_received: string;
  asset_sold: string;
  fiat_paid: string;
  fiat_received: string;
  cash_withdrawn: string;
  balance_retained: string;
  total_costs: string;
  total_buffers: string;
  net_profit: string;
  net_return_ratio: string;
  capital_required: string;
}

export interface OpportunityView {
  id: string;
  state: OpportunityState;
  freshness: DataFreshness;
  detected_at: string;
  activated_at: string | null;
  last_evaluated_at: string;
  ended_at: string | null;
  end_reason: EndReason | null;
  evaluations: number;
  kind: OpportunityKind;
  profitability: Profitability;
  provider_id: string;
  data_mode: DataMode;
  pair: TradingPair;
  buy: LegView;
  sell: LegView;
  quantity: string;
  fiat_paid: string;
  fiat_received: string;
  gross_profit: string;
  gross_spread_ratio: string;
  pnl_basis: "PROJECTED" | "REALIZED";
  gate: ProfitGate;
  /** Null whenever the gate is BLOCKED: a net figure never travels without a passed gate. */
  projection: NetProjection | null;
  capital_required: string;
  limits_verified: boolean;
  size_bound_by: SizeBound[];
  worst_case_minutes: number | null;
  warnings: EvaluationWarning[];
  cost_profile_version: string | null;
  disclaimer: string;
}

export interface Thresholds {
  min_net_profit: string;
  min_net_return_ratio: string;
  min_counterparty_score: string;
}

export interface OpportunityEngineStatus {
  enabled: boolean;
  provider_id: string;
  data_mode: DataMode;
  costs: {
    ready_rail_pairs: number;
    total_rail_pairs: number;
    settlement_profile_version: number | null;
  };
  thresholds: Thresholds;
  max_per_rail_pair: number;
  retention_days: number;
  evaluations: number;
  last_evaluated_at: string | null;
  fresh_slices: number;
  total_slices: number;
  open_opportunities: number;
  active_opportunities: number;
  detected_total: number;
  ended_total: number;
  pending_writes: number;
  last_flush_at: string | null;
  last_flush_failed: boolean;
  disclaimer: string;
}

export interface MerchantSummaryView {
  advertiser_key: string;
  is_merchant: boolean;
  month_order_count: number | null;
  month_completion_ratio: string | null;
  positive_feedback_ratio: string | null;
  score: MerchantScore;
  listings: number;
  directions: TradeDirection[];
  payment_method_ids: string[];
}

export interface MerchantDetailView {
  advertiser_key: string;
  is_merchant: boolean;
  month_order_count: number | null;
  month_completion_ratio: string | null;
  positive_feedback_ratio: string | null;
  score: MerchantScore;
  ad_observations: number;
  snapshots: number;
  days_observed: number;
  first_seen_at: string;
  last_seen_at: string;
  directions: TradeDirection[];
  payment_method_ids: string[];
  history_window_days: number;
}

// --- Phase 03A: verified cost profiles ------------------------------------------------------

export type VerificationStatus =
  | "PENDING_VERIFICATION"
  | "VERIFIED"
  | "REJECTED"
  | "NOT_YET_EFFECTIVE"
  | "EXPIRED"
  | "REVERIFY";
export type P2PRole = "TAKER" | "MAKER";

export interface TariffBracket {
  min_amount: string;
  max_amount: string | null;
  fixed: string;
  ratio: string;
  minimum: string | null;
  maximum: string | null;
}

export interface TariffSource {
  /** `https://…`, or `operator:…` when no public page exists. */
  url: string;
  title: string;
  retrieved_at: string;
  published_on: string | null;
  sha256: string | null;
  excerpt: string;
}

export interface CostReview {
  decision: "VERIFIED" | "REJECTED";
  reviewer: string;
  reviewed_at: string;
  content_sha256: string;
  note: string;
  effective_from: string | null;
  reverify_by: string | null;
  evidence_sha256: string | null;
}

export interface TariffVersionView {
  version: number;
  status: VerificationStatus;
  content_sha256: string;
  created_at: string;
  description: string;
  amount_currency: string;
  fee_currency: string;
  deduction: "ADDED_TO_DEBIT" | "DEDUCTED_FROM_AMOUNT" | null;
  tax_inclusive: boolean | null;
  /** Empty: the charge is unknown. Never read as zero. */
  brackets: TariffBracket[];
  zero_evidence: string | null;
  published_effective_from: string | null;
  published_effective_to: string | null;
  source: TariffSource;
  open_questions: string[];
  verification_gaps: string[];
  reviews: CostReview[];
}

export interface TariffView {
  key: string;
  provider: string;
  service: string;
  payment_method_id: string | null;
  usable: boolean;
  problem: Blocker | null;
  applied_version: number | null;
  latest: TariffVersionView;
  versions: number;
}

export interface TariffDetail extends TariffView {
  history: TariffVersionView[];
}

export interface RouteStep {
  action: "PAY_SELLER" | "RECEIVE_PAYMENT" | "MOVE_FUNDS" | "CASH_WITHDRAWAL";
  rail: string;
  to_rail: string | null;
  tariffs: string[];
  minutes: number | null;
}

export interface SettlementRoute {
  buy_rail: string;
  sell_rail: string;
  outcome: "WALLET_RETAINED" | "RETURNED_TO_BUY_RAIL" | "MOVED_ELSEWHERE" | "CASH_WITHDRAWN";
  steps: RouteStep[];
}

export interface SettlementProfileView {
  version: number;
  status: VerificationStatus;
  content_sha256: string;
  created_at: string;
  profile: {
    key: string;
    description: string;
    asset: string;
    fiat: string;
    p2p: Record<"buy_taker" | "sell_taker" | "buy_maker" | "sell_maker", string | null>;
    routes: SettlementRoute[];
    capital_ceiling: string;
    max_ad_share: string;
    min_counterparty_orders: number;
    accept_unverified_ad_limits: boolean;
    buffers: { slippage_ratio: string; risk_ratio: string; fixed: string };
  };
  reviews: CostReview[];
}

export interface RailPairReadiness {
  buy_rail: string;
  sell_rail: string;
  ready: boolean;
  blockers: Blocker[];
}

export interface CostProfileOverview {
  pair: TradingPair;
  checked_on: string;
  storage_configured: boolean;
  tariffs: TariffView[];
  settlement_profile: SettlementProfileView | null;
  profile_problem: Blocker | null;
  readiness: RailPairReadiness[];
}

export interface SimulatedCharge {
  where: string;
  tariff_key: string | null;
  tariff_version: number | null;
  verified: boolean;
  basis: string;
  basis_currency: string;
  /** Null: unknown. */
  charge: string | null;
  charge_currency: string | null;
}

export interface CostSimulationInput {
  buy_rail: string;
  sell_rail: string;
  quantity: string;
  buy_price: string;
  sell_price: string;
  buy_role: P2PRole;
  sell_role: P2PRole;
}

/** Costs only. The API never simulates a profit. */
export interface CostSimulationView extends CostSimulationInput {
  pair: TradingPair;
  fiat_paid: string;
  route: {
    outcome: SettlementRoute["outcome"] | null;
    charges: SimulatedCharge[];
    total_costs: string | null;
    total_buffers: string | null;
    blockers: Blocker[];
  };
  tariffs: SimulatedCharge[];
}

// --- Phase 04: aggregated history and analytics ---------------------------------------------
// Every spread here is gross (best sell minus best buy, before any charge).

export type HistoryBucket = "5m" | "1h" | "1d";

export interface SeriesBucket {
  payment_method_id: string;
  direction: TradeDirection;
  start: string;
  /** Successful and failed polling attempts in the bucket. */
  samples: number;
  failed: number;
  /** Successful attempts that found a price (an empty book succeeds without one). */
  priced: number;
  best_min: string | null;
  best_max: string | null;
  best_avg: string | null;
  liquidity_avg: string | null;
}

export interface SpreadBucket {
  start: string;
  buy: SeriesBucket | null;
  sell: SeriesBucket | null;
  /** Null unless both sides have a price in this bucket. Never interpolated. */
  spread: string | null;
  spread_ratio: string | null;
}

export interface AggregateHistory {
  pair: TradingPair;
  provider_id: string;
  data_mode: DataMode;
  bucket: HistoryBucket;
  hours: number;
  buy_method: string;
  sell_method: string;
  latest_bucket: string | null;
  buckets: SpreadBucket[];
}

export interface RailStats {
  payment_method_id: string;
  direction: TradeDirection;
  samples: number;
  failed: number;
  uptime_ratio: string | null;
  best_avg: string | null;
  liquidity_avg: string | null;
}

export interface DailySpread {
  day: string;
  hours: number;
  spread_min: string;
  spread_avg: string;
  spread_max: string;
  positive_hours: number;
}

export interface HourlySpread {
  hour: number;
  days: number;
  spread_avg: string;
}

export interface PairStats {
  buy_method: string;
  sell_method: string;
  hours: number;
  positive_hours: number;
  spread_avg: string | null;
  spread_max: string | null;
  daily: DailySpread[];
  by_hour: HourlySpread[];
}

export interface DailyUptime {
  day: string;
  samples: number;
  failed: number;
  uptime_ratio: string | null;
  alerts_opened: number;
}

export interface AnalyticsSummary {
  pair: TradingPair;
  provider_id: string;
  data_mode: DataMode;
  days: number;
  timezone: string;
  /** When the report was computed. */
  generated_at: string;
  /** Age of the data behind it: the newest successful observation. */
  freshness: DataFreshness;
  rails: RailStats[];
  pairs: PairStats[];
  uptime: DailyUptime[];
}

// --- Phase 05: alert delivery ------------------------------------------------------------

export type NotificationKind =
  | "OPPORTUNITY_NEW"
  | "OPPORTUNITY_ENDED"
  | "PROVIDER_ALERT_OPENED"
  | "PROVIDER_ALERT_RESOLVED"
  | "DAILY_DIGEST"
  | "TEST";

export type DeliveryStatus = "SENT" | "SUPPRESSED" | "FAILED";

export interface AlertRulesView {
  opportunity_alerts: boolean;
  provider_alerts: boolean;
  trigger_state: "DETECTED" | "ACTIVE";
  requires_verified_net_profit: boolean;
  min_net_return_ratio: string;
  min_net_profit: string;
  min_size: string;
  min_merchant_score: string;
  rails: string[];
  /** Local time "HH:MM:SS" in `timezone`, or null. */
  quiet_hours_start: string | null;
  quiet_hours_end: string | null;
  timezone: string;
}

export interface DeliveryLimitsView {
  min_interval_seconds: number;
  max_per_minute: number;
  max_per_hour: number;
  max_attempts: number;
  opportunity_max_age_seconds: number;
}

export interface NotificationStatus {
  enabled: boolean;
  channel: string;
  /** Whether a bot token and chat id are set. Their values are never sent to the browser. */
  credentials_configured: boolean;
  rules: AlertRulesView;
  limits: DeliveryLimitsView;
  digest_enabled: boolean;
  digest_hour: number;
  quiet_now: boolean;
  queue_depth: number;
  sent_last_hour: number;
  sent_total: number;
  suppressed_total: number;
  failed_total: number;
  last_sent_at: string | null;
  last_failure_code: string | null;
  last_failure_at: string | null;
  pending_writes: number;
  last_flush_failed: boolean;
  retention_days: number;
  generated_at: string;
}

export interface DeliveryView {
  kind: NotificationKind;
  status: DeliveryStatus;
  /** Suppression reason or delivery error code. */
  reason: string | null;
  subject: string;
  title: string;
  channel: string;
  data_mode: DataMode | null;
  attempts: number;
  http_status: number | null;
  decided_at: string;
  sent_at: string | null;
}

/* ---------- Phase 06: paper trading and backtests (simulated, always PAPER) ---------- */

export type ResultMode = "PAPER";
export type RunKind = "BACKTEST" | "PAPER";
export type RunStatus = "RUNNING" | "COMPLETED" | "STOPPED" | "FAILED";
export type RunListKind = "all" | RunKind;
export type SimulatedOutcome =
  | "COMPLETED"
  | "MISSED"
  | "CANCELLED"
  | "TIMED_OUT"
  | "STRANDED"
  | "ABANDONED";
export type MissReason =
  | "DATA_GAP"
  | "AD_GONE"
  | "NO_LONGER_QUALIFIES"
  | "CAPITAL"
  | "PARTIAL_UNSELLABLE";
export type FrictionCode =
  | "TIMEOUT_SENDING_CHARGE"
  | "TRANSFER_FAILURE"
  | "COST_STRESS"
  | "STRANDED_WRITE_DOWN";

export interface Strategy {
  key: string;
  description: string;
  asset: string;
  fiat: string;
  provider_id: string;
  /** Empty: every rail. */
  buy_rails: string[];
  sell_rails: string[];
  min_net_profit: string;
  min_net_return_ratio: string;
  min_counterparty_score: string;
  capital_limit: string;
  max_open_cycles: number;
  max_trade_capital: string | null;
  cooldown_seconds: number;
}

export interface ExecutionAssumptions {
  detection_latency_seconds: number;
  buy_completion_seconds: number;
  cycle_minutes_when_unknown: number;
  max_hold_seconds: number;
  cancel_probability: string;
  timeout_probability: string;
  partial_fill_probability: string;
  transfer_failure_probability: string;
  refund_delay_seconds: number;
  partial_fill_min_ratio: string;
  transfer_failure_delay_seconds: number;
  transfer_failure_cost: string;
  cost_stress_ratio: string;
}

export interface StrategyView {
  key: string;
  version: number;
  content_sha256: string;
  created_at: string;
  created_by: string;
  strategy: Strategy;
}

export interface RunSummaryView {
  id: string;
  kind: RunKind;
  status: RunStatus;
  end_reason: string | null;
  result_mode: ResultMode;
  source_data_mode: DataMode;
  strategy_key: string;
  strategy_version: number;
  strategy_sha256: string;
  fiat: string;
  seed: number;
  window_start: string;
  window_end: string | null;
  started_at: string;
  finished_at: string | null;
  trades: number;
  filled: number;
  net_profit: string | null;
  return_on_capital: string | null;
  inputs_sha256: string | null;
  results_sha256: string | null;
}

export interface CostBreakdownLine {
  /** CHARGE, TAX, ROUNDING or ASSUMPTION (the gate's lines), or FRICTION (the assumptions'). */
  kind: string;
  code: string;
  amount: string;
}

export interface SimulationMetrics {
  result_mode: ResultMode;
  window_start: string;
  window_end: string;
  capital_limit: string;
  trades: number;
  outcomes: Record<string, number>;
  miss_reasons: Record<string, number>;
  filled: number;
  partial_fills: number;
  transfer_failures: number;
  profitable: number;
  abandoned: number;
  hit_rate: string | null;
  gross_profit: string;
  total_costs: string;
  total_buffers: string;
  total_friction: string;
  net_profit: string;
  return_on_capital: string;
  average_net: string | null;
  best_net: string | null;
  worst_net: string | null;
  max_drawdown: string;
  max_drawdown_ratio: string;
  capital_utilisation: string | null;
  stranded_quantity: string;
  cost_breakdown: CostBreakdownLine[];
}

export interface ScenarioResult {
  name: string;
  description: string;
  assumptions_sha256: string;
  filled: number;
  net_profit: string;
  hit_rate: string | null;
  return_on_capital: string;
  max_drawdown: string;
  results_sha256: string;
}

export interface EquityPoint {
  at: string;
  cumulative_net: string;
}

export interface RunDetailView {
  summary: RunSummaryView;
  strategy: Strategy;
  assumptions: ExecutionAssumptions;
  assumptions_sha256: string;
  stale_after_seconds: number;
  snapshots: number;
  ticks: number;
  cost_fingerprints: string[];
  /** Stored for finished runs; computed from the cycles so far for a running one. */
  metrics: SimulationMetrics;
  metrics_final: boolean;
  sensitivity: ScenarioResult[] | null;
  equity: EquityPoint[];
  equity_truncated: boolean;
  limitations: string[];
}

export interface FrictionLine {
  code: FrictionCode;
  amount: string;
}

export interface SimulatedCycle {
  result_mode: ResultMode;
  sequence: number;
  opportunity_key: string;
  outcome: SimulatedOutcome;
  miss_reason: MissReason | null;
  detected_at: string;
  decided_at: string;
  locked_at: string | null;
  released_at: string | null;
  capital_locked: string;
  buy_rail: string;
  sell_rail: string;
  buy_advertisement_id: string;
  sell_advertisement_id: string;
  buy_price: string | null;
  sell_price: string | null;
  detected_quantity: string;
  quantity: string | null;
  partial_fill: boolean;
  transfer_failed: boolean;
  fiat_paid: string | null;
  fiat_received: string | null;
  capital_required: string | null;
  projected_net: string | null;
  lines: ProjectionLine[];
  friction: FrictionLine[];
  net_profit: string | null;
  cost_profile_sha256: string | null;
}

export interface CycleListView {
  result_mode: ResultMode;
  run_id: string;
  total: number;
  cycles: SimulatedCycle[];
}

export interface PaperStatusView {
  result_mode: ResultMode;
  enabled: boolean;
  active: boolean;
  /** Why an enabled runner is not running, e.g. STRATEGY_NOT_FOUND. */
  problem: string | null;
  run_id: string | null;
  strategy_key: string | null;
  strategy_version: number | null;
  started_at: string | null;
  last_tick_at: string | null;
  ticks: number;
  detected: number;
  open_cycles: number;
  capital_locked: string;
  capital_limit: string | null;
  trades_total: number;
  net_total: string;
  pending_writes: number;
  last_flush_failed: boolean;
  dropped_trades: number;
  assumptions: ExecutionAssumptions | null;
  source_data_mode: DataMode;
}

// --- Phase 07: ledger, reconciliation and portfolio (the operator's real books) ----------

/** Real books: never simulated (PAPER) and never market data. */
export type BooksMode = "REAL";
export type AccountType = "ASSET" | "LIABILITY" | "EQUITY" | "INCOME" | "EXPENSE";
export type AccountRole = "GENERAL" | "EXCHANGE" | "EXCHANGE_FEE" | "CLEARING" | "CONVERSION";
export type EntrySource =
  | "MANUAL"
  | "OPENING"
  | "BINANCE_ORDER"
  | "STATEMENT_LINE"
  | "RECLASSIFICATION"
  | "REVERSAL";
export type CycleState = "CLOSED" | "OPEN";
export type SourceKind = "BINANCE_ORDER" | "STATEMENT_LINE";
export type ReconciliationExceptionKind =
  | "ORDER_WITHOUT_STATEMENT_LINE"
  | "STATEMENT_LINE_WITHOUT_ORDER"
  | "UNMAPPED_PAYMENT_METHOD"
  | "ORDER_NOT_POSTED";
export type ValuationState = "VALUED" | "UNKNOWN";

export interface AccountView {
  code: string;
  name: string;
  type: AccountType;
  currency: string;
  role: AccountRole;
  rails: string[];
  balance: string;
  net: string;
  postings: number;
}

export interface PostingView {
  account: string;
  currency: string;
  amount: string;
}

export interface EntryView {
  id: string;
  key: string;
  occurred_at: string;
  recorded_at: string;
  source: EntrySource;
  description: string;
  reverses: string | null;
  reversed_by: string | null;
  cycle: string | null;
  created_by: string;
  postings: PostingView[];
}

export interface EntryListView {
  books: BooksMode;
  total: number;
  entries: EntryView[];
}

export interface CurrencyTotal {
  currency: string;
  total: string;
  balanced: boolean;
}

export interface TrialBalanceView {
  books: BooksMode;
  balanced: boolean;
  currencies: CurrencyTotal[];
  accounts: AccountView[];
}

export interface AmountView {
  currency: string;
  amount: string;
}

export interface CycleView {
  key: string;
  description: string;
  created_at: string;
  state: CycleState;
  entries: number;
  realised: AmountView[];
  residual: AmountView[];
  costs: AmountView[];
}

export interface RecordView {
  id: string;
  kind: SourceKind;
  occurred_at: string;
  has_time: boolean;
  account: string | null;
  currency: string;
  amount: string;
  side: "BUY" | "SELL" | null;
  status: string | null;
  payment_method: string | null;
  not_posted_reason: string | null;
  entry_key: string | null;
  warnings: string[];
  has_personal_data: boolean;
}

export interface ReconciliationRules {
  window_minutes: number;
  timezone: string;
}

export interface ReconciliationView {
  books: BooksMode;
  rules: ReconciliationRules;
  orders: number;
  lines: number;
  matched: number;
  open: number;
  explained: number;
  unrecorded_matches: number;
  clearing: AmountView[];
  matches: { order: RecordView; line: RecordView; delta_seconds: number; matched_at: string }[];
  open_items: { record: RecordView; kind: ReconciliationExceptionKind; detail: string | null }[];
  explanations: {
    record: RecordView;
    note: string;
    reclass_entry_key: string | null;
    explained_at: string;
    explained_by: string;
  }[];
}

export interface BidQuote {
  asset: string;
  fiat: string;
  price: string;
  payment_method: string;
  observed_at: string;
  data_mode: DataMode;
  visible_quantity: string;
  rails_considered: number;
}

export interface HoldingView {
  account: string;
  name: string;
  currency: string;
  balance: string;
  value: string | null;
  value_state: ValuationState;
  share: string | null;
}

export interface ValuationView {
  asset: string;
  fiat: string;
  quantity: string;
  state: ValuationState;
  value: string | null;
  quote: BidQuote | null;
  exceeds_visible_depth: boolean;
  reason: string | null;
}

export interface PortfolioView {
  books: BooksMode;
  as_of: string;
  fiat: string;
  valuation_policy: string;
  holdings: HoldingView[];
  valuations: ValuationView[];
  capital: string | null;
  capital_complete: boolean;
  clearing: AmountView[];
  realised: AmountView[];
  closed_cycles: number;
  open_cycles: number;
  costs: AmountView[];
  valuation_data_mode: DataMode | null;
  limitations: string[];
}

// --- AI market intelligence (Phase 08) -------------------------------------------------

export type AIOutputKind = "COMMENTARY" | "ANSWER";
export type AIOutputStatus = "VERIFIED" | "NOT_IN_DATA" | "REJECTED" | "FAILED";
export type FactTopic = "WINDOW" | "PRICE" | "LIQUIDITY" | "SPREAD" | "UPTIME" | "OPPORTUNITY" | "ANOMALY";
export type AnomalyKind =
  | "PRICE_OUTLIER"
  | "SPREAD_OUTLIER"
  | "LIQUIDITY_DROP"
  | "PROVIDER_INSTABILITY"
  | "MERCHANT_SHARE_SHIFT";
export type AnomalySeverity = "MEDIUM" | "HIGH";

export interface AIStatusView {
  label: string;
  enabled: boolean;
  storage_configured: boolean;
  provider: "ollama" | "openai";
  model: string | null;
  local: boolean;
  destination: string;
  data_sharing: string;
  requests_today: number | null;
  tokens_today: number | null;
  max_requests_per_day: number;
  max_tokens_per_day: number;
  max_output_tokens: number;
  timeout_seconds: number;
  window_hours: number;
  commentary_interval_hours: number;
  last_error: string | null;
  anomaly_detection_enabled: boolean;
  anomaly_threshold: string;
  anomaly_baseline_days: number;
  last_detected_hour: string | null;
  prompt_versions: string[];
}

export interface SourceRef {
  ref: string;
  kind: string;
  id: string;
}

export interface FactView {
  id: string;
  topic: FactTopic;
  label: string;
  value: string;
  unit: string | null;
  sources: SourceRef[];
}

export interface AIVerificationView {
  status: string;
  reasons: string[];
  invented_numbers: string[];
  miscited_numbers: string[];
  unknown_citations: string[];
}

export interface AIOutputView {
  label: string;
  id: string;
  kind: AIOutputKind;
  status: AIOutputStatus;
  created_at: string;
  provider: string;
  model: string;
  local: boolean;
  prompt_version: string;
  question: string | null;
  text: string | null;
  data_mode: DataMode;
  window_start: string;
  window_end: string;
  facts: FactView[];
  cited_fact_ids: string[];
  verification: AIVerificationView | null;
  error_code: string | null;
  input_tokens: number | null;
  output_tokens: number | null;
  latency_ms: number | null;
  model_called: boolean;
  fact_sheet_sha256: string;
}

export interface AnomalyView {
  id: string;
  kind: AnomalyKind;
  severity: AnomalySeverity;
  series: string;
  payment_method_id: string | null;
  direction: TradeDirection | null;
  buy_method: string | null;
  sell_method: string | null;
  bucket_start: string;
  value: string;
  baseline_median: string;
  baseline_mad: string;
  score: string;
  threshold: string;
  baseline_points: number;
  provider_id: string;
  data_mode: DataMode;
  pair: string;
  detected_at: string;
}
