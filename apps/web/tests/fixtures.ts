import type {
  AggregateHistory,
  AnalyticsSummary,
  SeriesBucket,
  SpreadBucket,
  CostProfileOverview,
  CostSimulationView,
  TariffDetail,
  TariffVersionView,
  TariffView,
  AdvertisementView,
  ApiEnvelope,
  IngestionStatus,
  LatestSnapshot,
  MerchantDetailView,
  MerchantSummaryView,
  OpportunityEngineStatus,
  OpportunityView,
  ProjectionLine,
  ProviderHealth,
  ProviderSummary,
  ReadinessReport,
  SupportedMarket,
  SystemInfo,
} from "@/types/api";

const meta = (dataMode: "LIVE" | "MOCK" | null = null) => ({
  request_id: "req-test-1234",
  generated_at: "2026-12-20T10:00:00Z",
  data_mode: dataMode,
});

export function systemInfo(overrides: Partial<SystemInfo> = {}): ApiEnvelope<SystemInfo> {
  return {
    data: {
      name: "Wilsoft Quant",
      version: "0.1.0",
      phase: "PHASE_02",
      environment: "development",
      data_mode: "MOCK",
      active_provider: "mock",
      timezone: "Africa/Kampala",
      default_pair: { asset: "USDT", fiat: "UGX" },
      authentication: "not_implemented",
      docs_enabled: true,
      ingestion_enabled: false,
      safety: {
        read_only: true,
        live_trading_enabled: false,
        withdrawals_enabled: false,
        payment_automation_enabled: false,
        financial_mutation_endpoints: 0,
      },
      integrations: [
        { name: "telegram_alerts", status: "disabled", planned_phase: "PHASE_05" },
        { name: "ai_intelligence", status: "reserved_inactive", planned_phase: "PHASE_08" },
      ],
      ...overrides,
    },
    meta: meta(),
  };
}

export function providerHealth(overrides: Partial<ProviderHealth> = {}): ApiEnvelope<ProviderHealth> {
  return {
    data: {
      provider_id: "mock",
      status: "HEALTHY",
      data_mode: "MOCK",
      checked_at: "2026-12-20T10:00:00Z",
      latency_ms: 0,
      error_code: null,
      message: null,
      cached: false,
      ...overrides,
    },
    meta: meta(overrides.data_mode ?? "MOCK"),
  };
}

export const readiness: ReadinessReport = {
  status: "ready",
  timestamp: "2026-12-20T10:00:00Z",
  checks: [
    { name: "configuration", mandatory: true, status: "ok", detail: null, latency_ms: null },
    { name: "database", mandatory: false, status: "not_configured", detail: null, latency_ms: null },
  ],
};

export const providers: ApiEnvelope<ProviderSummary[]> = {
  data: [
    {
      id: "mock",
      display_name: "Simulation (mock data)",
      data_mode: "MOCK",
      enabled: true,
      active: true,
      capabilities: [
        { capability: "ADVERTISEMENT_SEARCH", status: "SIMULATED", implemented: true, notes: null, verified_on: null },
      ],
    },
    {
      id: "binance",
      display_name: "Binance P2P",
      data_mode: "LIVE",
      enabled: false,
      active: false,
      capabilities: [
        {
          capability: "ADVERTISEMENT_SEARCH",
          status: "VERIFIED_LIVE",
          implemented: true,
          notes: null,
          verified_on: "2026-12-20",
        },
      ],
    },
  ],
  meta: meta(),
};

export function markets(mode: "LIVE" | "MOCK" = "MOCK"): ApiEnvelope<SupportedMarket[]> {
  return {
    data: [
      {
        pair: { asset: "USDT", fiat: "UGX" },
        symbol: "USDT/UGX",
        provider_id: mode === "MOCK" ? "mock" : "binance",
        data_mode: mode,
        availability: "AVAILABLE",
        payment_methods: [{ identifier: "MTNMobileMoney", name: "MTN Mobile Money (simulated)" }],
        freshness: { state: mode, observed_at: "2026-12-20T10:00:00Z", max_age_seconds: null },
        note: mode === "MOCK" ? "Simulation data. Not real market information." : null,
        error: null,
      },
    ],
    meta: meta(mode),
  };
}

export function ingestionStatus(overrides: Partial<IngestionStatus> = {}): ApiEnvelope<IngestionStatus> {
  const data: IngestionStatus = {
    enabled: true,
    running: true,
    provider_id: "binance",
    data_mode: "LIVE",
    pair: { asset: "USDT", fiat: "UGX" },
    payment_method_ids: ["MTNMobileMoney"],
    queries: 2,
    interval_seconds: 60,
    request_spacing_seconds: 2,
    ads_per_query: 20,
    flush_interval_seconds: 0,
    stale_after_seconds: 180,
    storage_configured: true,
    running_since: "2026-12-20T10:00:00Z",
    cycles_completed: 12,
    last_cycle_started_at: "2026-12-20T10:11:00Z",
    last_cycle_finished_at: "2026-12-20T10:11:03Z",
    last_cycle_outcome: "SUCCESS",
    last_cycle_rate_limited: false,
    consecutive_failed_cycles: 0,
    backoff_level: 0,
    next_cycle_at: "2026-12-20T10:12:03Z",
    buffered_snapshots: 0,
    dropped_snapshots: 0,
    last_flush_at: "2026-12-20T10:11:03Z",
    last_flush_failed: false,
    retention: { advertisement_days: 7, market_summary_days: 90, health_check_days: 30, alert_days: 90 },
    last_retention: null,
    freshness_counts: { LIVE: 2, STALE: 0, MOCK: 0, UNAVAILABLE: 0 },
    active_alerts: [],
    ...overrides,
  };
  return { data, meta: meta(data.data_mode) };
}

export function advertisement(rank: number, price: string): AdvertisementView {
  return {
    rank,
    advertisement_id: `AD-${rank}`,
    price,
    available_quantity: "156.540000000000000000",
    min_limit: "4.63",
    max_limit: "2086.71",
    limit_unit: "ASSET",
    limit_unit_verified: false,
    payment_method_ids: ["MTNMobileMoney"],
    payment_window_minutes: 15,
    advertiser_key: "0123456789abcdef0123456789abcdef",
    is_merchant: rank === 1,
    month_order_count: 698,
    month_completion_ratio: "0.978",
    positive_feedback_ratio: "0.99782844",
  };
}

export function snapshot(
  direction: LatestSnapshot["direction"],
  overrides: Partial<LatestSnapshot> = {},
): LatestSnapshot {
  const buying = direction === "USER_BUYS_ASSET";
  const prices = buying
    ? ["4313.00", "4314.85", "4315.00", "4316.10", "4317.00", "4318.00", "4320.50"]
    : ["4342.00", "4340.00", "4338.50", "4330.00", "4329.00", "4328.00", "4327.00"];
  return {
    key: `USDT/UGX:${direction}:MTNMobileMoney`,
    pair: { asset: "USDT", fiat: "UGX" },
    direction,
    payment_method_id: "MTNMobileMoney",
    provider_id: "binance",
    data_mode: "LIVE",
    freshness: { state: "LIVE", observed_at: "2026-12-20T10:11:02Z", max_age_seconds: 180 },
    truncated_by_provider: true,
    summary: {
      ad_count: prices.length,
      best_price: prices[0],
      worst_price: prices[prices.length - 1],
      total_available_quantity: "1095.78",
      merchant_ad_count: 1,
    },
    advertisements: prices.map((price, index) => advertisement(index + 1, price)),
    last_attempt_at: "2026-12-20T10:11:02Z",
    last_attempt_status: "OK",
    last_error_code: null,
    ...overrides,
  };
}

export function latestSnapshots(...items: LatestSnapshot[]): ApiEnvelope<LatestSnapshot[]> {
  return { data: items, meta: meta(items[0]?.data_mode ?? "LIVE") };
}

/** A fetch stub routing by URL suffix. Unknown URLs fail like an unreachable server. */
export function stubFetch(routes: Record<string, { status?: number; body: unknown }>): typeof fetch {
  return (async (input: RequestInfo | URL) => {
    const url = String(input);
    const match = Object.keys(routes).find((suffix) => url.endsWith(suffix));
    if (!match) throw new TypeError("Failed to fetch");
    const { status = 200, body } = routes[match];
    return new Response(JSON.stringify(body), {
      status,
      headers: { "Content-Type": "application/json" },
    });
  }) as typeof fetch;
}

export function opportunityEngine(
  overrides: Partial<OpportunityEngineStatus> = {},
): ApiEnvelope<OpportunityEngineStatus> {
  const data: OpportunityEngineStatus = {
    enabled: true,
    provider_id: "binance",
    data_mode: "LIVE",
    costs: { ready_rail_pairs: 1, total_rail_pairs: 1, settlement_profile_version: 3 },
    thresholds: { min_net_profit: "0", min_net_return_ratio: "0", min_counterparty_score: "0" },
    max_per_rail_pair: 5,
    retention_days: 90,
    evaluations: 12,
    last_evaluated_at: "2026-12-20T10:11:03Z",
    fresh_slices: 2,
    total_slices: 2,
    open_opportunities: 1,
    active_opportunities: 1,
    detected_total: 3,
    ended_total: 2,
    pending_writes: 0,
    last_flush_at: "2026-12-20T10:11:03Z",
    last_flush_failed: false,
    disclaimer: "Indicative analysis of public advertisements, not financial advice.",
    ...overrides,
  };
  return { data, meta: meta(data.data_mode) };
}

function line(
  code: string,
  description: string,
  amount: string,
  overrides: Partial<ProjectionLine> = {},
): ProjectionLine {
  return {
    kind: "CHARGE",
    code,
    description,
    rail: null,
    amount,
    charged: amount,
    charged_currency: "UGX",
    tariff: null,
    ...overrides,
  };
}

/** A hand-checked same-rail cycle: 100 USDT bought at 4,313 and sold at 4,342. */
export function opportunity(overrides: Partial<OpportunityView> = {}): OpportunityView {
  const score = { score: "0.9840", grade: "A" as const, incomplete: false, low_history: false };
  return {
    id: "6f1c2a8e-4b1d-4c55-9a0e-6d2f1b3c4d5e",
    state: "ACTIVE",
    freshness: { state: "LIVE", observed_at: "2026-12-20T10:11:02Z", max_age_seconds: 180 },
    detected_at: "2026-12-20T10:10:02Z",
    activated_at: "2026-12-20T10:11:03Z",
    last_evaluated_at: "2026-12-20T10:11:03Z",
    ended_at: null,
    end_reason: null,
    evaluations: 2,
    kind: "SAME_RAIL",
    profitability: "NET_PROFITABLE",
    provider_id: "binance",
    data_mode: "LIVE",
    pair: { asset: "USDT", fiat: "UGX" },
    buy: {
      direction: "USER_BUYS_ASSET",
      payment_method_id: "MTNMobileMoney",
      observed_at: "2026-12-20T10:11:02Z",
      advertisement: advertisement(1, "4313.00"),
      counterparty: score,
    },
    sell: {
      direction: "USER_SELLS_ASSET",
      payment_method_id: "MTNMobileMoney",
      observed_at: "2026-12-20T10:11:02Z",
      advertisement: { ...advertisement(1, "4342.00"), advertisement_id: "AD-SELL-1" },
      counterparty: score,
    },
    quantity: "100.00",
    fiat_paid: "431300.00",
    fiat_received: "434200.00",
    gross_profit: "2900.00",
    gross_spread_ratio: "0.0067238580",
    pnl_basis: "PROJECTED",
    gate: {
      status: "PASSED",
      checked_on: "2026-12-20",
      blockers: [],
      tariffs: [{ key: "mtn-send", version: 2, content_sha256: "ab".repeat(32) }],
    },
    projection: {
      basis: "PROJECTED",
      lines: [
        line("P2P_TAKER", "Taker fee (buy order)", "434.00", { charged: "0.10000000", charged_currency: "USDT" }),
        line("WALLET_SEND", "Send from MTN", "1500.00"),
        line("WALLET_RECEIVE", "Receive on MTN", "0.00"),
        line("BUFFER_FIXED", "Fixed allowance per cycle", "66.00", { kind: "ASSUMPTION", charged: null }),
      ],
      asset_received: "99.90",
      asset_sold: "99.90",
      fiat_paid: "431300.00",
      fiat_received: "433766.00",
      cash_withdrawn: "0",
      balance_retained: "433766.00",
      total_costs: "1934.00",
      total_buffers: "66.00",
      net_profit: "900.00",
      net_return_ratio: "0.0020794824",
      capital_required: "432800.00",
    },
    capital_required: "432800.00",
    limits_verified: false,
    size_bound_by: ["BUY_AD_LIMIT"],
    worst_case_minutes: 45,
    warnings: ["LIMIT_UNIT_UNVERIFIED"],
    cost_profile_version: "test-operator v3",
    disclaimer: "Indicative analysis of public advertisements, not financial advice.",
    ...overrides,
  };
}

export function opportunities(...items: OpportunityView[]): ApiEnvelope<OpportunityView[]> {
  return { data: items, meta: meta(items[0]?.data_mode ?? "LIVE") };
}

export function merchantSummary(overrides: Partial<MerchantSummaryView> = {}): MerchantSummaryView {
  return {
    advertiser_key: "0123456789abcdef0123456789abcdef",
    is_merchant: true,
    month_order_count: 698,
    month_completion_ratio: "0.978",
    positive_feedback_ratio: "0.99782844",
    score: { score: "0.9883", grade: "A", incomplete: false, low_history: false },
    listings: 2,
    directions: ["USER_BUYS_ASSET", "USER_SELLS_ASSET"],
    payment_method_ids: ["MTNMobileMoney"],
    ...overrides,
  };
}

export function merchantDetail(overrides: Partial<MerchantDetailView> = {}): ApiEnvelope<MerchantDetailView> {
  const data: MerchantDetailView = {
    advertiser_key: "0123456789abcdef0123456789abcdef",
    is_merchant: true,
    month_order_count: 698,
    month_completion_ratio: "0.978",
    positive_feedback_ratio: "0.99782844",
    score: { score: "0.9883", grade: "A", incomplete: false, low_history: false },
    ad_observations: 140,
    snapshots: 70,
    days_observed: 3,
    first_seen_at: "2026-12-18T08:00:00Z",
    last_seen_at: "2026-12-20T10:11:02Z",
    directions: ["USER_BUYS_ASSET", "USER_SELLS_ASSET"],
    payment_method_ids: ["MTNMobileMoney"],
    history_window_days: 7,
    ...overrides,
  };
  return { data, meta: meta("LIVE") };
}

// --- Phase 03A: cost profiles (fictitious tariffs) ------------------------------------------

export function tariffVersion(overrides: Partial<TariffVersionView> = {}): TariffVersionView {
  return {
    version: 1,
    status: "PENDING_VERIFICATION",
    content_sha256: "0123456789abcdef".repeat(4),
    created_at: "2026-12-20T09:00:00Z",
    description: "MTN MoMo: send money",
    amount_currency: "UGX",
    fee_currency: "UGX",
    deduction: "ADDED_TO_DEBIT",
    tax_inclusive: null,
    brackets: [
      { min_amount: "500.000000000000000000", max_amount: "2500", fixed: "100", ratio: "0", minimum: null, maximum: null },
      { min_amount: "2501", max_amount: null, fixed: "0.000000000000000000", ratio: "0.0050000000", minimum: null, maximum: null },
    ],
    zero_evidence: null,
    published_effective_from: null,
    published_effective_to: null,
    source: {
      url: "https://example.test/tariffs",
      title: "Example tariffs",
      retrieved_at: "2026-12-20T08:00:00Z",
      published_on: null,
      sha256: "cd".repeat(32),
      excerpt: "The fees are deducted automatically.",
    },
    open_questions: ["The page states no effective date."],
    verification_gaps: [],
    reviews: [],
    ...overrides,
  };
}

export function tariff(latest: Partial<TariffVersionView> = {}, overrides: Partial<TariffView> = {}): TariffView {
  return {
    key: "mtn-send",
    provider: "MTN Uganda",
    service: "WALLET_SEND",
    payment_method_id: "MTNMobileMoney",
    usable: false,
    problem: {
      code: "TARIFF_UNVERIFIED",
      subject: "mtn-send",
      message: "Tariff mtn-send is waiting for verification.",
    },
    applied_version: null,
    latest: tariffVersion(latest),
    versions: 1,
    ...overrides,
  };
}

export function tariffDetail(base: TariffView, history: TariffVersionView[]): ApiEnvelope<TariffDetail> {
  return { data: { ...base, history }, meta: meta() };
}

export function costProfiles(overrides: Partial<CostProfileOverview> = {}): ApiEnvelope<CostProfileOverview> {
  return {
    data: {
      pair: { asset: "USDT", fiat: "UGX" },
      checked_on: "2026-12-20",
      storage_configured: true,
      tariffs: [tariff()],
      settlement_profile: null,
      profile_problem: { code: "PROFILE_MISSING", subject: "settlement profile", message: "No settlement profile." },
      readiness: [
        {
          buy_rail: "MTNMobileMoney",
          sell_rail: "MTNMobileMoney",
          ready: false,
          blockers: [{ code: "PROFILE_MISSING", subject: "settlement profile", message: "No settlement profile." }],
        },
      ],
      ...overrides,
    },
    meta: meta(),
  };
}

export function simulation(overrides: Partial<CostSimulationView> = {}): ApiEnvelope<CostSimulationView> {
  return {
    data: {
      pair: { asset: "USDT", fiat: "UGX" },
      buy_rail: "MTNMobileMoney",
      sell_rail: "MTNMobileMoney",
      buy_role: "TAKER",
      sell_role: "TAKER",
      quantity: "200",
      buy_price: "3700",
      sell_price: "3760",
      fiat_paid: "740000",
      route: {
        outcome: "WALLET_RETAINED",
        charges: [
          {
            where: "paying the seller on MTNMobileMoney",
            tariff_key: "mtn-send",
            tariff_version: 1,
            verified: false,
            basis: "740000",
            basis_currency: "UGX",
            charge: "4200",
            charge_currency: "UGX",
          },
          {
            where: "the P2P buy order (taker)",
            tariff_key: "p2p-buy",
            tariff_version: 1,
            verified: false,
            basis: "200",
            basis_currency: "USDT",
            charge: null,
            charge_currency: "USDT",
          },
        ],
        total_costs: null,
        total_buffers: null,
        blockers: [{ code: "TARIFF_UNVERIFIED", subject: "mtn-send", message: "Tariff mtn-send is unverified." }],
      },
      tariffs: [],
      ...overrides,
    },
    meta: meta(),
  };
}

// --- Phase 04 -------------------------------------------------------------------------------

export function seriesBucket(
  direction: SeriesBucket["direction"],
  start: string,
  best: string | null,
  overrides: Partial<SeriesBucket> = {},
): SeriesBucket {
  return {
    payment_method_id: "MTNMobileMoney",
    direction,
    start,
    samples: 5,
    failed: best === null ? 5 : 0,
    priced: best === null ? 0 : 5,
    best_min: best,
    best_max: best,
    best_avg: best,
    liquidity_avg: best === null ? null : "1095.78000000",
    ...overrides,
  };
}

export function spreadBucket(start: string, buy: string | null, sell: string | null, spread: string | null): SpreadBucket {
  return {
    start,
    buy: seriesBucket("USER_BUYS_ASSET", start, buy),
    sell: seriesBucket("USER_SELLS_ASSET", start, sell),
    spread,
    spread_ratio: spread === null ? null : "0.0067238581",
  };
}

export function aggregateHistory(overrides: Partial<AggregateHistory> = {}): ApiEnvelope<AggregateHistory> {
  const buckets = overrides.buckets ?? [
    spreadBucket("2026-12-20T10:00:00Z", "4313.00000000", "4342.00000000", "29.00000000"),
    spreadBucket("2026-12-20T10:05:00Z", "4320.00000000", null, null),
    spreadBucket("2026-12-20T10:10:00Z", "4350.00000000", "4340.00000000", "-10.00000000"),
  ];
  const data: AggregateHistory = {
    pair: { asset: "USDT", fiat: "UGX" },
    provider_id: "binance",
    data_mode: "LIVE",
    bucket: "5m",
    hours: 24,
    buy_method: "MTNMobileMoney",
    sell_method: "MTNMobileMoney",
    latest_bucket: buckets.at(-1)?.start ?? null,
    buckets,
    ...overrides,
  };
  return { data, meta: meta(data.data_mode) };
}

/** The URL suffix MarketCharts requests for a range (stubFetch routes by suffix). */
export function aggregateQuery(bucket = "5m", hours = 24, buy = "MTNMobileMoney", sell = "MTNMobileMoney") {
  return `/markets/history/aggregate?buy_method=${buy}&sell_method=${sell}&bucket=${bucket}&hours=${hours}`;
}

export function analyticsSummary(overrides: Partial<AnalyticsSummary> = {}): ApiEnvelope<AnalyticsSummary> {
  const data: AnalyticsSummary = {
    pair: { asset: "USDT", fiat: "UGX" },
    provider_id: "binance",
    data_mode: "LIVE",
    days: 7,
    timezone: "Africa/Kampala",
    generated_at: "2026-12-20T10:11:03Z",
    freshness: { state: "LIVE", observed_at: "2026-12-20T10:10:30Z", max_age_seconds: 234 },
    rails: [
      {
        payment_method_id: "MTNMobileMoney",
        direction: "USER_BUYS_ASSET",
        samples: 1000,
        failed: 20,
        uptime_ratio: "0.98",
        best_avg: "4313.50000000",
        liquidity_avg: "1095.78000000",
      },
      {
        payment_method_id: "MTNMobileMoney",
        direction: "USER_SELLS_ASSET",
        samples: 1000,
        failed: 0,
        uptime_ratio: "1",
        best_avg: "4340.25000000",
        liquidity_avg: "980.10000000",
      },
    ],
    pairs: [
      {
        buy_method: "MTNMobileMoney",
        sell_method: "MTNMobileMoney",
        hours: 48,
        positive_hours: 30,
        spread_avg: "26.75000000",
        spread_max: "61.00000000",
        daily: [
          { day: "2026-12-19", hours: 24, spread_min: "-12.00000000", spread_avg: "20.50000000", spread_max: "55.00000000", positive_hours: 14 },
          { day: "2026-12-20", hours: 24, spread_min: "2.00000000", spread_avg: "33.00000000", spread_max: "61.00000000", positive_hours: 16 },
        ],
        by_hour: [
          { hour: 9, days: 2, spread_avg: "41.00000000" },
          { hour: 14, days: 2, spread_avg: "-3.50000000" },
        ],
      },
    ],
    uptime: [
      { day: "2026-12-19", samples: 1000, failed: 20, uptime_ratio: "0.98", alerts_opened: 1 },
      { day: "2026-12-20", samples: 1000, failed: 0, uptime_ratio: "1", alerts_opened: 0 },
    ],
    ...overrides,
  };
  return { data, meta: meta(data.data_mode) };
}
