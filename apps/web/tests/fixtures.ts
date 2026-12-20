import type {
  ApiEnvelope,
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
      phase: "PHASE_01",
      environment: "development",
      data_mode: "MOCK",
      active_provider: "mock",
      timezone: "Africa/Kampala",
      default_pair: { asset: "USDT", fiat: "UGX" },
      authentication: "not_implemented",
      docs_enabled: true,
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
