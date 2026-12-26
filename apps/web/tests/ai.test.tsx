import { render, screen, within } from "@testing-library/react";
import axe from "axe-core";
import { describe, expect, it } from "vitest";

import { AiView } from "@/features/ai/ai-view";
import { createApiClient } from "@/lib/api/client";
import type { AIOutputView, AIStatusView, AnomalyView, ApiEnvelope } from "@/types/api";

import { stubFetch } from "./fixtures";

type Routes = Record<string, { status?: number; body: unknown }>;
const BASE = "http://localhost:8000/api/v1";

function envelope<T>(data: T, mode: "LIVE" | "MOCK" | null = null): ApiEnvelope<T> {
  return {
    data,
    meta: { request_id: "req-ai-1", generated_at: "2026-12-26T09:00:00Z", data_mode: mode },
  } as ApiEnvelope<T>;
}

function status(overrides: Partial<AIStatusView> = {}): AIStatusView {
  return {
    label: "AI-generated from stored facts. Not financial advice.",
    enabled: true,
    storage_configured: true,
    provider: "ollama",
    model: "qwen2.5:7b",
    local: true,
    destination: "localhost:11434",
    data_sharing: "Local: prompts go to an Ollama server on this host or network only.",
    requests_today: 3,
    tokens_today: 2400,
    max_requests_per_day: 50,
    max_tokens_per_day: 200000,
    max_output_tokens: 1200,
    timeout_seconds: 60,
    window_hours: 24,
    commentary_interval_hours: 6,
    last_error: null,
    anomaly_detection_enabled: true,
    anomaly_threshold: "3.5",
    anomaly_baseline_days: 7,
    last_detected_hour: "2026-12-26T08:00:00Z",
    prompt_versions: ["commentary-v1", "answer-v1"],
    ...overrides,
  };
}

function output(overrides: Partial<AIOutputView> = {}): AIOutputView {
  return {
    label: "AI-generated from stored facts. Not financial advice.",
    id: "9b1f0000-0000-4000-8000-000000000001",
    kind: "COMMENTARY",
    status: "VERIFIED",
    created_at: "2026-12-26T08:05:00Z",
    provider: "ollama",
    model: "qwen2.5:7b",
    local: true,
    prompt_version: "commentary-v1",
    question: null,
    text: "The gross spread from MTN to Airtel averaged 19.45 UGX before costs [F11].",
    data_mode: "LIVE",
    window_start: "2026-12-25T08:05:00Z",
    window_end: "2026-12-26T08:05:00Z",
    facts: [
      {
        id: "F11",
        topic: "SPREAD",
        label: "Average hourly gross spread, buying on MTNMobileMoney and selling on airtelmoney",
        value: "19.45",
        unit: "UGX per USDT",
        sources: [{ ref: "analytics:binance:24h:MTNMobileMoney>airtelmoney", kind: "analytics", id: "binance:24h:MTNMobileMoney>airtelmoney" }],
      },
    ],
    cited_fact_ids: ["F11"],
    verification: { status: "VERIFIED", reasons: [], invented_numbers: [], miscited_numbers: [], unknown_citations: [] },
    error_code: null,
    input_tokens: 900,
    output_tokens: 60,
    latency_ms: 2100,
    model_called: true,
    fact_sheet_sha256: "a".repeat(64),
    ...overrides,
  };
}

const anomaly: AnomalyView = {
  id: "7a0d0000-0000-4000-8000-000000000002",
  kind: "LIQUIDITY_DROP",
  severity: "HIGH",
  series: "airtelmoney:USER_SELLS_ASSET",
  payment_method_id: "airtelmoney",
  direction: "USER_SELLS_ASSET",
  buy_method: null,
  sell_method: null,
  bucket_start: "2026-12-26T07:00:00Z",
  value: "2410.00000000",
  baseline_median: "8050.00000000",
  baseline_mad: "120.00000000",
  score: "-31.6981",
  threshold: "3.5",
  baseline_points: 168,
  provider_id: "binance",
  data_mode: "LIVE",
  pair: "USDT/UGX",
  detected_at: "2026-12-26T08:02:00Z",
};

function routes(overrides: Routes = {}): Routes {
  return {
    "/ai/status": { body: envelope(status()) },
    "/ai/outputs?limit=5&kind=COMMENTARY": { body: envelope([output()]) },
    "/ai/outputs?limit=10&kind=ANSWER": {
      body: envelope([
        output({
          id: "9b1f0000-0000-4000-8000-000000000003",
          kind: "ANSWER",
          status: "NOT_IN_DATA",
          question: "What will the price be tomorrow?",
          text: "Not in the data: the stored facts do not answer this question.",
          facts: [],
          cited_fact_ids: [],
        }),
      ]),
    },
    "/ai/anomalies?hours=72": { body: envelope([anomaly], "LIVE") },
    ...overrides,
  };
}

const client = (r: Routes = routes()) => createApiClient(BASE, stubFetch(r));

describe("AI view", () => {
  it("labels every model output and shows the facts it cites", async () => {
    render(<AiView client={client()} />);
    const commentary = await screen.findByText(/averaged 19.45 UGX before costs/);
    const card = commentary.closest("article");
    expect(card).not.toBeNull();
    expect(within(card as HTMLElement).getByText("AI-generated")).toBeInTheDocument();
    expect(within(card as HTMLElement).getByText(/analytics:binance:24h/)).toBeInTheDocument();
    expect(screen.getByText(/Not financial advice/i, { selector: "p" })).toBeInTheDocument();
  });

  it("shows unanswerable questions as not in the data", async () => {
    render(<AiView client={client()} />);
    expect(await screen.findByText("Q: What will the price be tomorrow?")).toBeInTheDocument();
    expect(screen.getByText("Not in the data", { selector: "span" })).toBeInTheDocument();
  });

  it("lists statistical anomalies apart from AI output", async () => {
    render(<AiView client={client()} />);
    expect(await screen.findByText("Liquidity drop")).toBeInTheDocument();
    expect(screen.getByText("airtelmoney · sell")).toBeInTheDocument();
    expect(screen.getByText("Statistical · no AI")).toBeInTheDocument();
    expect(screen.getByText("-31.7")).toBeInTheDocument();
  });

  it("makes a cloud provider visible", async () => {
    const cloud = routes({
      "/ai/status": {
        body: envelope(status({ provider: "openai", model: "gpt-6-luna", local: false, destination: "api.openai.com" })),
      },
    });
    render(<AiView client={client(cloud)} />);
    expect(await screen.findByText(/Cloud · api.openai.com/)).toBeInTheDocument();
  });

  it("says how to start when AI is off and storage is missing", async () => {
    const off = routes({
      "/ai/status": { body: envelope(status({ enabled: false, storage_configured: false, requests_today: null })) },
      "/ai/outputs?limit=5&kind=COMMENTARY": { status: 503, body: { error: { code: "SERVICE_UNAVAILABLE", message: "AI storage is not configured (DATABASE_URL is not set).", request_id: "r", details: null } } },
      "/ai/outputs?limit=10&kind=ANSWER": { body: envelope([]) },
      "/ai/anomalies?hours=72": { body: envelope([], "MOCK") },
    });
    render(<AiView client={client(off)} />);
    expect(await screen.findByText("AI off")).toBeInTheDocument();
    expect(await screen.findByText("No questions yet")).toBeInTheDocument();
    expect(await screen.findByText("No anomalies")).toBeInTheDocument();
  });

  it("has no accessibility violations", async () => {
    const { container } = render(<AiView client={client()} />);
    await screen.findByText(/averaged 19.45 UGX/);
    await screen.findByText("Liquidity drop");
    const results = await axe.run(container);
    expect(results.violations).toEqual([]);
  });
});
