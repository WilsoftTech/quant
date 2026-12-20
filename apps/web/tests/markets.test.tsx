import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { MarketsView } from "@/features/markets/markets-view";
import { createApiClient } from "@/lib/api/client";

import { ingestionStatus, latestSnapshots, markets, snapshot, stubFetch } from "./fixtures";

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
