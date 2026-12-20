import type {
  AdvertisementView,
  ApiEnvelope,
  IngestionStatus,
  LatestSnapshot,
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
      integrations: [{ name: "telegram_alerts", status: "reserved_inactive", planned_phase: "PHASE_05" }],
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
