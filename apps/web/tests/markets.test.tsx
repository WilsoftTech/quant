import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { MarketsView } from "@/features/markets/markets-view";
import { createApiClient } from "@/lib/api/client";
import { HIDDEN_SEGMENT } from "@/lib/charts/adapter";

import {
  advertisement,
  aggregateHistory,
  aggregateQuery,
  ingestionStatus,
  latestSnapshots,
  markets,
  merchantSummary,
  snapshot,
  spreadBucket,
  stubFetch,
} from "./fixtures";
import { charts } from "./mocks/lightweight-charts";

type Routes = Record<string, { status?: number; body: unknown }>;

function renderMarkets(routes: Routes) {
  const client = createApiClient(
    "http://localhost:8000/api/v1",
    stubFetch({ "/markets/supported": { body: markets("LIVE") }, ...routes }),
  );
  return render(<MarketsView client={client} />);
}

describe("Markets: advertisement feed", () => {
  it("explains how to enable ingestion when it is off", async () => {
    renderMarkets({
      "/ingestion/status": { body: ingestionStatus({ enabled: false, running: false, queries: 6 }) },
      "/markets/snapshots/latest": { body: latestSnapshots() },
    });
    expect(await screen.findByText("Ingestion is off")).toBeInTheDocument();
    expect(screen.getByText(/INGESTION_ENABLED=true/)).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Advertisement feed" })).not.toBeInTheDocument();
  });

  it("renders live slices with prices, freshness and labelled data mode", async () => {
    renderMarkets({
      "/ingestion/status": { body: ingestionStatus() },
      "/markets/snapshots/latest": {
        body: latestSnapshots(snapshot("USER_BUYS_ASSET"), snapshot("USER_SELLS_ASSET")),
      },
    });
    const buy = await screen.findByRole("article", { name: "Buy USDT via MTNMobileMoney" });
    const sell = screen.getByRole("article", { name: "Sell USDT via MTNMobileMoney" });

    expect(within(buy).getAllByText("4,313.00").length).toBeGreaterThan(0);
    expect(within(sell).getAllByText("4,342.00").length).toBeGreaterThan(0);
    expect(within(buy).getByText("Fresh")).toBeInTheDocument();
    expect(within(buy).getByText("Live data")).toBeInTheDocument();
    expect(within(buy).getAllByText("97.8 %").length).toBeGreaterThan(0);
    expect(within(buy).getByText("7+")).toBeInTheDocument();
    expect(screen.getByText("No active alerts.")).toBeInTheDocument();
    expect(screen.queryByRole("note")).not.toBeInTheDocument();
  });

  it("collapses long ad lists and expands on request", async () => {
    renderMarkets({
      "/ingestion/status": { body: ingestionStatus() },
      "/markets/snapshots/latest": { body: latestSnapshots(snapshot("USER_BUYS_ASSET")) },
    });
    const buy = await screen.findByRole("article", { name: "Buy USDT via MTNMobileMoney" });
    expect(within(buy).getAllByRole("row")).toHaveLength(1 + 5);
    fireEvent.click(within(buy).getByRole("button", { name: "Show all 7" }));
    expect(within(buy).getAllByRole("row")).toHaveLength(1 + 7);
  });

  it("flags stale data, failed attempts and active alerts", async () => {
    renderMarkets({
      "/ingestion/status": {
        body: ingestionStatus({
          last_cycle_outcome: "FAILED",
          consecutive_failed_cycles: 3,
          backoff_level: 3,
          active_alerts: [
            {
              alert_type: "PROVIDER_UNAVAILABLE",
              severity: "CRITICAL",
              message: "No market data in 3 consecutive ingestion cycles.",
              opened_at: "2026-12-20T10:05:00Z",
              resolved_at: null,
              provider_id: "binance",
            },
          ],
        }),
      },
      "/markets/snapshots/latest": {
        body: latestSnapshots(
          snapshot("USER_BUYS_ASSET", {
            freshness: { state: "STALE", observed_at: "2026-12-20T10:00:00Z", max_age_seconds: 180 },
            last_attempt_status: "FAILED",
            last_error_code: "PROVIDER_UNAVAILABLE",
          }),
        ),
      },
    });
    const buy = await screen.findByRole("article", { name: "Buy USDT via MTNMobileMoney" });
    expect(within(buy).getByText("Stale")).toBeInTheDocument();
    expect(within(buy).getByText(/Last attempt failed/)).toHaveTextContent("showing the previous result");
    const alerts = screen.getByRole("list", { name: "Active alerts" });
    expect(alerts).toHaveTextContent("No market data in 3 consecutive ingestion cycles.");
    expect(alerts).toHaveTextContent("CRITICAL");
    expect(screen.getByText("Last cycle failed")).toBeInTheDocument();
  });

  it("labels simulation data", async () => {
    renderMarkets({
      "/ingestion/status": { body: ingestionStatus({ data_mode: "MOCK", provider_id: "mock" }) },
      "/markets/snapshots/latest": {
        body: latestSnapshots(
          snapshot("USER_BUYS_ASSET", {
            data_mode: "MOCK",
            freshness: { state: "MOCK", observed_at: "2026-12-20T10:00:00Z", max_age_seconds: null },
          }),
        ),
      },
    });
    expect(await screen.findByRole("note")).toHaveTextContent(/Simulation mode/);
    const buy = screen.getByRole("article", { name: "Buy USDT via MTNMobileMoney" });
    expect(within(buy).getByText("Simulated")).toBeInTheDocument();
    expect(within(buy).getByText("Simulation data")).toBeInTheDocument();
  });

  it("shows an error state when the API is unreachable", async () => {
    const client = createApiClient("http://localhost:8000/api/v1", stubFetch({}));
    render(<MarketsView client={client} />);
    const alerts = await screen.findAllByRole("alert");
    expect(alerts[0]).toHaveTextContent(/could not be reached/);
  });
});

describe("Markets: ad filters and sorting", () => {
  const feed = (ads = snapshot("USER_BUYS_ASSET").advertisements) => ({
    "/ingestion/status": { body: ingestionStatus() },
    "/markets/snapshots/latest": { body: latestSnapshots(snapshot("USER_BUYS_ASSET", { advertisements: ads })) },
  });

  it("filters merchants and a minimum size, and says how many ads are hidden", async () => {
    renderMarkets(feed());
    const buy = await screen.findByRole("article", { name: "Buy USDT via MTNMobileMoney" });
    fireEvent.click(screen.getByLabelText("Merchants only"));
    expect(within(buy).getAllByRole("row")).toHaveLength(1 + 1);
    expect(within(buy).getByText("6 hidden by filters")).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("Merchants only"));
    fireEvent.change(screen.getByLabelText("Minimum available"), { target: { value: "156.55" } });
    expect(within(buy).getByText("No advertisement matches the filters.")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Minimum available"), { target: { value: "1e5" } });
    expect(screen.getByText(/Enter the minimum as a plain number/)).toHaveAttribute("role", "alert");
    expect(within(buy).getAllByRole("row")).toHaveLength(1 + 5); // an invalid minimum is ignored
  });

  it("sorts by size and completion with exact decimal comparison", async () => {
    const ads = [
      { ...advertisement(1, "4313.00"), available_quantity: "9.999999999999999999", month_completion_ratio: "0.95" },
      { ...advertisement(2, "4314.00"), available_quantity: "10", month_completion_ratio: "0.99" },
      { ...advertisement(3, "4315.00"), available_quantity: "2", month_completion_ratio: null },
    ];
    renderMarkets(feed(ads));
    const buy = await screen.findByRole("article", { name: "Buy USDT via MTNMobileMoney" });
    const ranks = () => within(buy).getAllByRole("row").slice(1).map((row) => (row as HTMLTableRowElement).cells[0].textContent);
    expect(ranks()).toEqual(["1", "2", "3"]);
    fireEvent.change(screen.getByLabelText("Sort by"), { target: { value: "available" } });
    expect(ranks()).toEqual(["2", "1", "3"]);
    fireEvent.change(screen.getByLabelText("Sort by"), { target: { value: "completion" } });
    expect(ranks()).toEqual(["2", "1", "3"]); // unknown completion sorts last
  });

  it("shows the merchant grade when scores are stored", async () => {
    renderMarkets({ ...feed(), "/merchants": { body: { data: [merchantSummary()], meta: {} } } });
    const buy = await screen.findByRole("article", { name: "Buy USDT via MTNMobileMoney" });
    expect((await within(buy).findAllByText("A")).length).toBeGreaterThan(0);
  });
});

describe("Markets: history charts", () => {
  it("plots buy, sell, spread and liquidity with gaps and a TradingView attribution", async () => {
    renderMarkets({
      "/ingestion/status": { body: ingestionStatus() },
      "/markets/snapshots/latest": { body: latestSnapshots() },
      [aggregateQuery()]: { body: aggregateHistory() },
    });
    expect(await screen.findByRole("figure", { name: /Average best buy and sell price, MTN Mobile Money/ })).toBeInTheDocument();
    // Charts are created after the library's async import, which can land after the figure renders.
    await waitFor(() => expect(charts).toHaveLength(3));
    expect(charts.every((c) => (c.options.layout as { attributionLogo: boolean }).attributionLogo)).toBe(true);
    const [prices, spread, liquidity] = charts;
    const sell = prices.series.find((s) => s.options.lineStyle === 2);
    expect(sell?.data).toHaveLength(3);
    expect(sell?.data[1]).not.toHaveProperty("value"); // the missing sell price is a gap
    // ...and no line bridges it: the segment leaving 10:00 is hidden.
    expect((sell?.data[0] as { color?: string }).color).toBe(HIDDEN_SEGMENT);
    expect(spread.series[0].kind).toBe("Histogram");
    expect(spread.series[0].data.map((p) => (p as { color?: string }).color)).toEqual(["#22c55e", undefined, "#f46c6c"]);
    expect(liquidity.series).toHaveLength(2);
    expect(screen.getByText(/gross spread/)).toHaveTextContent("-10.00 UGX");
    expect(screen.getByRole("link", { name: /TradingView Lightweight Charts/ })).toHaveAttribute("href", "https://www.tradingview.com/");
  });

  it("offers the same data as a table and changes range on request", async () => {
    const spy: string[] = [];
    const stub = stubFetch({
      "/markets/supported": { body: markets("LIVE") },
      "/ingestion/status": { body: ingestionStatus() },
      "/markets/snapshots/latest": { body: latestSnapshots() },
      [aggregateQuery()]: { body: aggregateHistory() },
      [aggregateQuery("1h", 168)]: { body: aggregateHistory({ bucket: "1h", hours: 168, buckets: [] }) },
    });
    const client = createApiClient("http://localhost:8000/api/v1", ((input: RequestInfo | URL, init?: RequestInit) => {
      spy.push(String(input));
      return stub(input, init);
    }) as typeof fetch);
    render(<MarketsView client={client} />);
    fireEvent.click(await screen.findByRole("button", { name: "Show data table" }));
    const table = screen.getByRole("table", { name: "Bucketed history, newest first" });
    expect(within(table).getAllByRole("row")).toHaveLength(1 + 3);
    expect(within(table).getByText("29.00")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "7 d" }));
    expect(screen.getByRole("button", { name: "7 d" })).toHaveAttribute("aria-pressed", "true");
    expect(await screen.findByText("No history for this range")).toBeInTheDocument();
    expect(spy.some((url) => url.includes("bucket=1h&hours=168"))).toBe(true);
  });

  it("marks history whose newest bucket is old as stale", async () => {
    const old = aggregateHistory({ buckets: [spreadBucket("2020-01-01T00:00:00Z", "4313", "4342", "29")] });
    renderMarkets({
      "/ingestion/status": { body: ingestionStatus() },
      "/markets/snapshots/latest": { body: latestSnapshots() },
      [aggregateQuery()]: { body: old },
    });
    expect(await screen.findByText(/Stale: polling has not stored data recently/)).toBeInTheDocument();
  });

  it("keeps omitted intervals on the time axis", async () => {
    renderMarkets({
      "/ingestion/status": { body: ingestionStatus() },
      "/markets/snapshots/latest": { body: latestSnapshots() },
      [aggregateQuery()]: {
        body: aggregateHistory({
          buckets: [
            spreadBucket("2026-12-20T10:00:00Z", "4313", "4342", "29"),
            spreadBucket("2026-12-20T10:15:00Z", "4313", "4342", "29"), // 10:05 and 10:10 not stored
          ],
        }),
      },
    });
    await screen.findByRole("figure", { name: /Average best buy and sell price/ });
    const [prices, spread] = charts;
    expect(prices.series[0].data).toHaveLength(4);
    expect(spread.series[0].data).toHaveLength(4);
  });

  it("shows the last spread with its own time when the newest bucket has none", async () => {
    renderMarkets({
      "/ingestion/status": { body: ingestionStatus() },
      "/markets/snapshots/latest": { body: latestSnapshots() },
      [aggregateQuery()]: {
        body: aggregateHistory({
          buckets: [
            spreadBucket("2026-12-20T10:00:00Z", "4313", "4342", "29"),
            spreadBucket("2026-12-20T10:05:00Z", "4320", null, null),
          ],
        }),
      },
    });
    const line = await screen.findByText(/last gross spread/);
    expect(line).toHaveTextContent("29.00 UGX");
    expect(line).toHaveTextContent(/at 20 Dec 2026, 13:00/); // 10:00 UTC in EAT
  });

  it("turns retained history stale as time passes, without a new response", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      vi.setSystemTime(new Date("2026-12-20T10:12:00Z")); // newest bucket 10:10: fresh
      renderMarkets({
        "/ingestion/status": { body: ingestionStatus() },
        "/markets/snapshots/latest": { body: latestSnapshots() },
        [aggregateQuery()]: { body: aggregateHistory() },
      });
      await screen.findByRole("figure", { name: /Average best buy and sell price/ });
      await act(async () => {
        vi.advanceTimersByTime(1_000);
      });
      expect(screen.queryByText(/Stale: polling/)).not.toBeInTheDocument();
      await act(async () => {
        vi.setSystemTime(new Date("2026-12-20T10:40:00Z"));
        vi.advanceTimersByTime(30_000);
      });
      expect(screen.getByText(/Stale: polling has not stored data recently/)).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it("explains a missing database instead of drawing empty charts", async () => {
    renderMarkets({
      "/ingestion/status": { body: ingestionStatus() },
      "/markets/snapshots/latest": { body: latestSnapshots() },
      [aggregateQuery()]: {
        status: 503,
        body: { error: { code: "SERVICE_UNAVAILABLE", message: "Snapshot storage is not configured (DATABASE_URL is not set).", request_id: "r" } },
      },
    });
    expect(await screen.findByText(/Snapshot storage is not configured/)).toBeInTheDocument();
    expect(charts).toHaveLength(0);
  });
});

describe("Markets: links to a slice", () => {
  it("scrolls to the linked slice once it has rendered, and only once", async () => {
    const original = Element.prototype.scrollIntoView;
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll; // jsdom has no layout
    window.history.replaceState(null, "", "/markets#slice-MTNMobileMoney");
    try {
      const view = renderMarkets({
        "/ingestion/status": { body: ingestionStatus() },
        "/markets/snapshots/latest": {
          body: latestSnapshots(snapshot("USER_BUYS_ASSET"), snapshot("USER_SELLS_ASSET")),
        },
      });
      await waitFor(() => expect(scroll).toHaveBeenCalledTimes(1));
      expect(scroll.mock.contexts[0]).toHaveAttribute("id", "slice-MTNMobileMoney");
      view.rerender(<MarketsView client={createApiClient("http://localhost:8000/api/v1", stubFetch({}))} />);
      expect(scroll).toHaveBeenCalledTimes(1);
    } finally {
      Element.prototype.scrollIntoView = original;
      window.history.replaceState(null, "", "/");
    }
  });
});
