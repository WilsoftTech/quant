import { apiOrigin, publicConfig } from "@/lib/config";
import type {
  AggregateHistory,
  AIOutputKind,
  AIOutputView,
  AIStatusView,
  AnomalyView,
  AlertView,
  AnalyticsSummary,
  ApiEnvelope,
  ApiErrorBody,
  CostProfileOverview,
  CostSimulationInput,
  CostSimulationView,
  CycleListView,
  CycleView,
  EntryListView,
  DeliveryStatus,
  DeliveryView,
  HistoryBucket,
  IngestionStatus,
  LatestSnapshot,
  MerchantDetailView,
  MerchantSummaryView,
  NotificationStatus,
  OpportunityEngineStatus,
  OpportunityView,
  PaperStatusView,
  PortfolioView,
  ProviderHealth,
  ProviderSummary,
  ReadinessReport,
  ReconciliationView,
  RunDetailView,
  RunListKind,
  RunSummaryView,
  StrategyView,
  SupportedMarket,
  SystemInfo,
  TariffDetail,
  TrialBalanceView,
} from "@/types/api";

export type ApiErrorKind = "network" | "timeout" | "http" | "invalid_response";

/** A failed API call. `kind` distinguishes "backend unreachable" from "backend said no". */
export class ApiError extends Error {
  constructor(
    readonly kind: ApiErrorKind,
    message: string,
    readonly status?: number,
    readonly code?: string,
    readonly requestId?: string | null,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export interface RequestOptions {
  signal?: AbortSignal;
  timeoutMs?: number;
  /** Status codes whose JSON body is a valid result (e.g. 503 from /ready). */
  acceptStatuses?: number[];
  fetchImpl?: typeof fetch;
}

const DEFAULT_TIMEOUT_MS = 10_000;

function isErrorBody(value: unknown): value is ApiErrorBody {
  return (
    typeof value === "object" &&
    value !== null &&
    "error" in value &&
    typeof (value as ApiErrorBody).error?.code === "string"
  );
}

export async function requestJson<T>(url: string, options: RequestOptions = {}): Promise<T> {
  const fetchImpl = options.fetchImpl ?? fetch;
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort("timeout"), options.timeoutMs ?? DEFAULT_TIMEOUT_MS);
  const onAbort = () => controller.abort(options.signal?.reason);
  options.signal?.addEventListener("abort", onAbort, { once: true });

  let response: Response;
  try {
    response = await fetchImpl(url, {
      method: "GET",
      headers: { Accept: "application/json" },
      signal: controller.signal,
      cache: "no-store",
      credentials: "omit",
    });
  } catch (error) {
    if (controller.signal.aborted && controller.signal.reason === "timeout") {
      throw new ApiError("timeout", "The API did not respond in time.");
    }
    if (options.signal?.aborted) throw error;
    throw new ApiError("network", "The API is unreachable.");
  } finally {
    clearTimeout(timeout);
    options.signal?.removeEventListener("abort", onAbort);
  }

  let body: unknown;
  try {
    body = await response.json();
  } catch {
    throw new ApiError("invalid_response", "The API returned a non-JSON response.", response.status);
  }

  if (response.ok || options.acceptStatuses?.includes(response.status)) {
    return body as T;
  }
  if (isErrorBody(body)) {
    throw new ApiError(
      "http",
      body.error.message,
      response.status,
      body.error.code,
      body.error.request_id,
    );
  }
  throw new ApiError("http", `Request failed with status ${response.status}.`, response.status);
}

export function createApiClient(baseUrl: string = publicConfig.apiBaseUrl, fetchImpl?: typeof fetch) {
  const origin = apiOrigin(baseUrl);
  const get = <T>(path: string, options: RequestOptions = {}) =>
    requestJson<T>(`${baseUrl}${path}`, { fetchImpl, ...options });

  return {
    readiness: (options: RequestOptions = {}) =>
      requestJson<ReadinessReport>(`${origin}/ready`, {
        fetchImpl,
        acceptStatuses: [503],
        ...options,
      }),
    systemInfo: (options?: RequestOptions) => get<ApiEnvelope<SystemInfo>>("/system/info", options),
    providers: (options?: RequestOptions) => get<ApiEnvelope<ProviderSummary[]>>("/providers", options),
    providerHealth: (providerId: string, options?: RequestOptions) =>
      get<ApiEnvelope<ProviderHealth>>(
        `/providers/${encodeURIComponent(providerId)}/health`,
        options,
      ),
    supportedMarkets: (options?: RequestOptions) =>
      get<ApiEnvelope<SupportedMarket[]>>("/markets/supported", options),
    ingestionStatus: (options?: RequestOptions) =>
      get<ApiEnvelope<IngestionStatus>>("/ingestion/status", options),
    latestSnapshots: (options?: RequestOptions) =>
      get<ApiEnvelope<LatestSnapshot[]>>("/markets/snapshots/latest", options),
    alerts: (state: "active" | "all" = "active", options?: RequestOptions) =>
      get<ApiEnvelope<AlertView[]>>(`/alerts?state=${state}`, options),
    notificationStatus: (options?: RequestOptions) =>
      get<ApiEnvelope<NotificationStatus>>("/notifications/status", options),
    deliveries: (status: DeliveryStatus | "ALL" = "ALL", options?: RequestOptions) =>
      get<ApiEnvelope<DeliveryView[]>>(
        status === "ALL" ? "/notifications/deliveries" : `/notifications/deliveries?status=${status}`,
        options,
      ),
    opportunities: (state: "active" | "all" = "active", options?: RequestOptions) =>
      get<ApiEnvelope<OpportunityView[]>>(`/opportunities?state=${state}`, options),
    opportunity: (id: string, options?: RequestOptions) =>
      get<ApiEnvelope<OpportunityView>>(`/opportunities/${encodeURIComponent(id)}`, options),
    opportunityEngine: (options?: RequestOptions) =>
      get<ApiEnvelope<OpportunityEngineStatus>>("/opportunities/engine", options),
    costProfiles: (options?: RequestOptions) =>
      get<ApiEnvelope<CostProfileOverview>>("/cost-profiles", options),
    tariff: (key: string, options?: RequestOptions) =>
      get<ApiEnvelope<TariffDetail>>(`/cost-profiles/tariffs/${encodeURIComponent(key)}`, options),
    costSimulation: (input: CostSimulationInput, options?: RequestOptions) =>
      get<ApiEnvelope<CostSimulationView>>(
        `/cost-profiles/simulation?${new URLSearchParams({ ...input })}`,
        options,
      ),
    aggregateHistory: (
      query: { buyMethod: string; sellMethod: string; bucket: HistoryBucket; hours: number },
      options?: RequestOptions,
    ) =>
      get<ApiEnvelope<AggregateHistory>>(
        `/markets/history/aggregate?${new URLSearchParams({
          buy_method: query.buyMethod,
          sell_method: query.sellMethod,
          bucket: query.bucket,
          hours: String(query.hours),
        })}`,
        options,
      ),
    analyticsSummary: (days: number, options?: RequestOptions) =>
      get<ApiEnvelope<AnalyticsSummary>>(`/analytics/summary?days=${days}`, options),
    merchants: (options?: RequestOptions) =>
      get<ApiEnvelope<MerchantSummaryView[]>>("/merchants", options),
    merchant: (advertiserKey: string, options?: RequestOptions) =>
      get<ApiEnvelope<MerchantDetailView>>(`/merchants/${encodeURIComponent(advertiserKey)}`, options),
    simulationPaper: (options?: RequestOptions) =>
      get<ApiEnvelope<PaperStatusView>>("/simulation/paper", options),
    simulationStrategies: (options?: RequestOptions) =>
      get<ApiEnvelope<StrategyView[]>>("/simulation/strategies", options),
    simulationRuns: (kind: RunListKind = "all", options?: RequestOptions) =>
      get<ApiEnvelope<RunSummaryView[]>>(`/simulation/runs?kind=${kind}`, options),
    simulationRun: (id: string, options?: RequestOptions) =>
      get<ApiEnvelope<RunDetailView>>(`/simulation/runs/${encodeURIComponent(id)}`, options),
    trialBalance: (options?: RequestOptions) =>
      get<ApiEnvelope<TrialBalanceView>>("/ledger/trial-balance", options),
    ledgerEntries: (account: string | null = null, limit = 100, options?: RequestOptions) =>
      get<ApiEnvelope<EntryListView>>(
        `/ledger/entries?${new URLSearchParams({ limit: String(limit), ...(account ? { account } : {}) })}`,
        options,
      ),
    ledgerCycles: (options?: RequestOptions) => get<ApiEnvelope<CycleView[]>>("/ledger/cycles", options),
    reconciliation: (options?: RequestOptions) =>
      get<ApiEnvelope<ReconciliationView>>("/reconciliation", options),
    portfolio: (options?: RequestOptions) => get<ApiEnvelope<PortfolioView>>("/portfolio", options),
    aiStatus: (options?: RequestOptions) => get<ApiEnvelope<AIStatusView>>("/ai/status", options),
    aiOutputs: (kind: AIOutputKind | null = null, limit = 20, options?: RequestOptions) =>
      get<ApiEnvelope<AIOutputView[]>>(
        `/ai/outputs?${new URLSearchParams({ limit: String(limit), ...(kind ? { kind } : {}) })}`,
        options,
      ),
    aiAnomalies: (hours = 72, options?: RequestOptions) =>
      get<ApiEnvelope<AnomalyView[]>>(`/ai/anomalies?hours=${hours}`, options),
    simulationCycles: (id: string, limit = 200, options?: RequestOptions) =>
      get<ApiEnvelope<CycleListView>>(
        `/simulation/runs/${encodeURIComponent(id)}/cycles?limit=${limit}`,
        options,
      ),
  };
}

export type ApiClient = ReturnType<typeof createApiClient>;

export const apiClient = createApiClient();
