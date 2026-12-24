import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import axe from "axe-core";
import { describe, expect, it } from "vitest";

import { PaperTradingView } from "@/features/paper-trading/paper-trading-view";
import { createApiClient } from "@/lib/api/client";
import type {
  ApiEnvelope,
  CycleListView,
  ExecutionAssumptions,
  PaperStatusView,
  RunDetailView,
  RunSummaryView,
  SimulatedCycle,
  Strategy,
} from "@/types/api";

import { charts } from "./mocks/lightweight-charts";
import { stubFetch } from "./fixtures";

type Routes = Record<string, { status?: number; body: unknown }>;

const META = { request_id: "req-test-1234", generated_at: "2026-12-24T10:00:00Z", data_mode: "LIVE" };

function envelope<T>(data: T): ApiEnvelope<T> {
  return { data, meta: META } as ApiEnvelope<T>;
}

const ASSUMPTIONS: ExecutionAssumptions = {
  detection_latency_seconds: 30,
  buy_completion_seconds: 600,
  cycle_minutes_when_unknown: 60,
  max_hold_seconds: 3600,
  cancel_probability: "0.05",
  timeout_probability: "0.02",
  partial_fill_probability: "0.1",
  transfer_failure_probability: "0.02",
  refund_delay_seconds: 1800,
  partial_fill_min_ratio: "0.5",
  transfer_failure_delay_seconds: 3600,
  transfer_failure_cost: "0",
  cost_stress_ratio: "0",
};

const STRATEGY: Strategy = {
  key: "mtn-same-rail-example",
  description: "Example",
  asset: "USDT",
  fiat: "UGX",
  provider_id: "binance",
  buy_rails: ["MTNMobileMoney"],
  sell_rails: ["MTNMobileMoney"],
  min_net_profit: "2000",
  min_net_return_ratio: "0.002",
  min_counterparty_score: "0.8",
  capital_limit: "2000000",
  max_open_cycles: 2,
  max_trade_capital: "1000000",
  cooldown_seconds: 300,
};

function run(overrides: Partial<RunSummaryView> = {}): RunSummaryView {
  return {
    id: "run-1",
    kind: "BACKTEST",
    status: "COMPLETED",
    end_reason: null,
    result_mode: "PAPER",
    source_data_mode: "LIVE",
    strategy_key: "mtn-same-rail-example",
    strategy_version: 1,
    strategy_sha256: "a".repeat(64),
    fiat: "UGX",
    seed: 1,
    window_start: "2026-12-23T00:00:00Z",
    window_end: "2026-12-24T00:00:00Z",
    started_at: "2026-12-24T09:00:00Z",
    finished_at: "2026-12-24T09:01:00Z",
    trades: 3,
    filled: 2,
    net_profit: "40500",
    return_on_capital: "0.02025",
    inputs_sha256: "b".repeat(64),
    results_sha256: "c".repeat(64),
    ...overrides,
  };
}

function cycle(overrides: Partial<SimulatedCycle> = {}): SimulatedCycle {
  return {
    result_mode: "PAPER",
    sequence: 1,
    opportunity_key: "k1",
    outcome: "COMPLETED",
    miss_reason: null,
    detected_at: "2026-12-23T08:00:00Z",
    decided_at: "2026-12-23T08:10:30Z",
    locked_at: "2026-12-23T08:00:30Z",
    released_at: "2026-12-23T09:00:30Z",
    capital_locked: "1000000",
    buy_rail: "MTNMobileMoney",
    sell_rail: "MTNMobileMoney",
    buy_advertisement_id: "b1",
    sell_advertisement_id: "s1",
    buy_price: "3700",
    sell_price: "3760",
    detected_quantity: "270",
    quantity: "270",
    partial_fill: false,
    transfer_failed: false,
    fiat_paid: "999000",
    fiat_received: "1015200",
    capital_required: "999000",
    projected_net: "20250",
    lines: [],
    friction: [],
    net_profit: "20250",
    cost_profile_sha256: "d".repeat(64),
    ...overrides,
  };
}

function detail(overrides: Partial<RunDetailView> = {}): RunDetailView {
  return {
    summary: run(),
    strategy: STRATEGY,
    assumptions: ASSUMPTIONS,
    assumptions_sha256: "e".repeat(64),
    stale_after_seconds: 120,
    snapshots: 1440,
    ticks: 720,
    cost_fingerprints: ["d".repeat(64)],
    metrics: {
      result_mode: "PAPER",
      window_start: "2026-12-23T00:00:00Z",
      window_end: "2026-12-24T00:00:00Z",
      capital_limit: "2000000",
      trades: 3,
      outcomes: { COMPLETED: 2, MISSED: 1 },
      miss_reasons: { AD_GONE: 1 },
      filled: 2,
      partial_fills: 0,
      transfer_failures: 0,
      profitable: 2,
      abandoned: 0,
      hit_rate: "1",
      gross_profit: "50000",
      total_costs: "8000",
      total_buffers: "1500",
      total_friction: "0",
      net_profit: "40500",
      return_on_capital: "0.02025",
      average_net: "20250",
      best_net: "20250",
      worst_net: "20250",
      max_drawdown: "0",
      max_drawdown_ratio: "0",
      capital_utilisation: "0.0416666",
      stranded_quantity: "0",
      cost_breakdown: [
        { kind: "CHARGE", code: "MTN_SEND", amount: "8000" },
        { kind: "ASSUMPTION", code: "BUFFER", amount: "1500" },
      ],
    },
    metrics_final: true,
    sensitivity: [
      {
        name: "frictionless",
        description: "No latency and no failures.",
        assumptions_sha256: "f".repeat(64),
        filled: 3,
        net_profit: "60750",
        hit_rate: "1",
        return_on_capital: "0.030375",
        max_drawdown: "0",
        results_sha256: "1".repeat(64),
      },
      {
        name: "cost_stress_2",
        description: "Every cost doubled.",
        assumptions_sha256: "2".repeat(64),
        filled: 2,
        net_profit: "-3000",
        hit_rate: "0",
        return_on_capital: "-0.0015",
        max_drawdown: "3000",
        results_sha256: "3".repeat(64),
      },
    ],
    equity: [
      { at: "2026-12-23T08:10:30Z", cumulative_net: "20250" },
      { at: "2026-12-23T12:10:30Z", cumulative_net: "40500" },
    ],
    equity_truncated: false,
    limitations: ["Fills are simulated from assumptions, not observed."],
    ...overrides,
  };
}

function cycles(list: SimulatedCycle[], total = list.length): CycleListView {
  return { result_mode: "PAPER", run_id: "run-1", total, cycles: list };
}

function paper(overrides: Partial<PaperStatusView> = {}): PaperStatusView {
  return {
    result_mode: "PAPER",
    enabled: false,
    active: false,
    problem: null,
    run_id: null,
    strategy_key: null,
    strategy_version: null,
    started_at: null,
    last_tick_at: null,
    ticks: 0,
    detected: 0,
    open_cycles: 0,
    capital_locked: "0",
    capital_limit: null,
    trades_total: 0,
    net_total: "0",
    pending_writes: 0,
    last_flush_failed: false,
    dropped_trades: 0,
    assumptions: null,
    source_data_mode: "LIVE",
    ...overrides,
  };
}

function routes(overrides: Routes = {}): Routes {
  return {
    "/simulation/paper": { body: envelope(paper()) },
    "/simulation/runs?kind=all": { body: envelope([run()]) },
    "/simulation/runs?kind=PAPER": {
      body: envelope([run({ id: "run-2", kind: "PAPER", status: "RUNNING", finished_at: null })]),
    },
    "/simulation/runs/run-1": { body: envelope(detail()) },
    "/simulation/runs/run-1/cycles?limit=200": {
      body: envelope(
        cycles([
          cycle(),
          cycle({
            sequence: 2,
            outcome: "MISSED",
            miss_reason: "AD_GONE",
            quantity: null,
            fiat_paid: null,
            projected_net: null,
            net_profit: "0",
          }),
          cycle({
            sequence: 3,
            transfer_failed: true,
            friction: [{ code: "TRANSFER_FAILURE", amount: "500" }],
            net_profit: "19750",
          }),
        ]),
      ),
    },
    ...overrides,
  };
}

function renderView(r: Routes = routes(), calls: string[] = []) {
  const stub = stubFetch(r);
  const fetchImpl = ((input: RequestInfo | URL, init?: RequestInit) => {
    calls.push(String(input));
    return stub(input, init);
  }) as typeof fetch;
  return render(<PaperTradingView client={createApiClient("http://localhost:8000/api/v1", fetchImpl)} />);
}

function panel(name: string): HTMLElement {
  const section = screen.getByRole("heading", { name }).closest("section");
  if (!section) throw new Error(`no panel ${name}`);
  return section;
}

describe("Paper trading", () => {
  it("labels everything as paper and says no order is placed", async () => {
    renderView();
    expect(screen.getByRole("heading", { level: 1, name: "Paper trading" })).toBeInTheDocument();
    expect(screen.getAllByText("Paper").length).toBeGreaterThan(0);
    expect(screen.getByText(/No order is placed/)).toBeInTheDocument();
    expect(await screen.findByText("The paper runner is off")).toBeInTheDocument();
  });

  it("lists runs and shows the newest run with its metrics", async () => {
    renderView();
    const table = await screen.findByRole("table", { name: "Simulation runs, newest first" });
    expect(within(table).getByText("mtn-same-rail-example v1")).toBeInTheDocument();
    expect(within(table).getByText("2 / 3")).toBeInTheDocument();
    expect(within(table).getByRole("button", { pressed: true })).toBeInTheDocument();

    await screen.findByRole("heading", { name: "Backtest · mtn-same-rail-example v1" });
    const summary = panel("Backtest · mtn-same-rail-example v1");
    expect(within(summary).getByText("40,500 UGX")).toBeInTheDocument();
    expect(within(summary).getByText("2.03 %")).toBeInTheDocument();
    expect(within(summary).getByText("Missed: Ad gone 1")).toBeInTheDocument();
  });

  it("shows the cost breakdown, assumptions, sensitivity and limitations", async () => {
    renderView();
    await screen.findByRole("heading", { name: "Where the money went" });
    expect(within(panel("Where the money went")).getByText("MTN_SEND")).toBeInTheDocument();
    const assumptions = panel("Execution assumptions");
    expect(within(assumptions).getByText("30 s")).toBeInTheDocument();
    expect(within(assumptions).getByText("10 min")).toBeInTheDocument();
    expect(within(assumptions).getByText("5.0 %")).toBeInTheDocument();
    const sensitivity = within(panel("Sensitivity")).getByRole("table");
    expect(within(sensitivity).getByText("-3,000")).toHaveClass("text-negative");
    expect(screen.getByText("Fills are simulated from assumptions, not observed.")).toBeInTheDocument();
  });

  it("draws the equity curve and lists the cycles", async () => {
    renderView();
    const cycleTable = await screen.findByRole("table", { name: "Simulated cycles, in order" });
    expect(within(cycleTable).getAllByRole("row")).toHaveLength(4);
    expect(within(cycleTable).getByText("Ad gone")).toBeInTheDocument();
    expect(within(cycleTable).getByText("transfer failed")).toBeInTheDocument();
    expect(within(cycleTable).getByTitle("Transfer failure")).toHaveTextContent("500");
    await waitFor(() => expect(charts.length).toBeGreaterThan(0));
    expect(screen.getByText(/ending at 40,500 UGX/)).toBeInTheDocument();
  });

  it("filters runs by kind and loads the picked run", async () => {
    const calls: string[] = [];
    renderView(
      routes({
        "/simulation/runs/run-2": {
          body: envelope(
            detail({
              summary: run({ id: "run-2", kind: "PAPER", status: "RUNNING", finished_at: null }),
              metrics_final: false,
              sensitivity: null,
            }),
          ),
        },
        "/simulation/runs/run-2/cycles?limit=200": { body: envelope(cycles([], 0)) },
      }),
      calls,
    );
    await screen.findByRole("table", { name: "Simulation runs, newest first" });
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "PAPER" } });
    await screen.findByRole("heading", { name: "Paper · mtn-same-rail-example v1" });
    expect(calls.some((url) => url.endsWith("/simulation/runs?kind=PAPER"))).toBe(true);
    expect(screen.getByText(/figures so far/)).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Sensitivity" })).not.toBeInTheDocument();
    expect(screen.getByText("No cycles")).toBeInTheDocument();
  });

  it("shows the paper runner when it is on, and why it is not running", async () => {
    renderView(
      routes({
        "/simulation/paper": {
          body: envelope(
            paper({
              enabled: true,
              active: false,
              problem: "STRATEGY_NOT_FOUND",
              strategy_key: "mtn-same-rail-example",
              strategy_version: 1,
            }),
          ),
        },
      }),
    );
    expect(await screen.findByRole("heading", { name: "Paper runner" })).toBeInTheDocument();
    expect(screen.getByText("Not running: Strategy not found.")).toBeInTheDocument();
  });

  it("explains an empty run list", async () => {
    renderView(routes({ "/simulation/runs?kind=all": { body: envelope([]) } }));
    expect(await screen.findByText("No runs yet")).toBeInTheDocument();
  });

  it("shows an error when runs cannot be read", async () => {
    renderView(
      routes({
        "/simulation/runs?kind=all": {
          status: 503,
          body: { error: { code: "DATABASE_UNAVAILABLE", message: "No database." } },
        },
      }),
    );
    expect(await screen.findByText("Unable to load data")).toBeInTheDocument();
  });

  it("has no accessibility violations (axe, structure only)", async () => {
    const { container } = render(
      <main>
        <PaperTradingView
          client={createApiClient("http://localhost:8000/api/v1", stubFetch(routes()))}
        />
      </main>,
    );
    await screen.findByRole("table", { name: "Simulated cycles, in order" });
    const result = await axe.run(container, {
      rules: { "color-contrast": { enabled: false } },
      resultTypes: ["violations"],
    });
    expect(result.violations.map((v) => v.id)).toEqual([]);
  });
});
