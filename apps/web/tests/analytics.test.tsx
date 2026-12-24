import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { AnalyticsView } from "@/features/analytics/analytics-view";
import { createApiClient } from "@/lib/api/client";

import { analyticsSummary, stubFetch } from "./fixtures";
import { charts } from "./mocks/lightweight-charts";

type Routes = Record<string, { status?: number; body: unknown }>;

function renderAnalytics(routes: Routes) {
  const client = createApiClient("http://localhost:8000/api/v1", stubFetch(routes));
  return render(<AnalyticsView client={client} />);
}

describe("Analytics", () => {
  it("compares rails, ranks hours and says the spread is gross", async () => {
    renderAnalytics({ "/analytics/summary?days=7": { body: analyticsSummary() } });
    const rails = await screen.findByRole("table", { name: /per rail and side/ });
    expect(within(rails).getByText("4,313.50")).toBeInTheDocument();
    expect(within(rails).getByText("98.0 %")).toBeInTheDocument();
    expect(within(rails).getByText("(20 failed)")).toBeInTheDocument();
    expect(screen.getByText(/gross/, { selector: "strong" })).toBeInTheDocument();

    expect(screen.getByText("26.75")).toBeInTheDocument();
    expect(screen.getByText("30 of 48")).toBeInTheDocument();
    expect(screen.getByText("09:00, 14:00")).toBeInTheDocument(); // best first
    const hours = screen.getByRole("table", { name: "By hour of day (EAT)" });
    expect(within(hours).getByText("-3.50")).toHaveClass("text-negative");
    const days = screen.getByRole("table", { name: "By day" });
    expect(within(days).getAllByRole("row")[1]).toHaveTextContent(/Sun,? 20 Dec/);
    expect(charts).toHaveLength(1);
    expect(charts[0].series.map((s) => s.data.length)).toEqual([2, 2, 2]);

    const uptime = screen.getByRole("table", { name: /Polling attempts/ });
    expect(within(uptime).getAllByRole("row")).toHaveLength(1 + 2);
  });

  it("shows how old the data is, apart from when the report was generated", async () => {
    renderAnalytics({
      "/analytics/summary?days=7": {
        body: analyticsSummary({
          freshness: { state: "STALE", observed_at: "2026-12-18T07:00:00Z", max_age_seconds: 234 },
        }),
      },
    });
    expect(await screen.findByText(/No successful observation since 18 Dec 2026, 10:00/)).toBeInTheDocument();
    expect(screen.getByText(/Latest observation 18 Dec 2026, 10:00/)).toHaveTextContent(/generated 20 Dec 2026/);
  });

  it("changes the window on request", async () => {
    renderAnalytics({
      "/analytics/summary?days=7": { body: analyticsSummary() },
      "/analytics/summary?days=30": { body: analyticsSummary({ days: 30, rails: [], pairs: [], uptime: [] }) },
    });
    await screen.findByRole("table", { name: /per rail and side/ });
    fireEvent.click(screen.getByRole("button", { name: "30 d" }));
    expect(await screen.findByText("No stored history in this window")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "30 d" })).toHaveAttribute("aria-pressed", "true");
  });

  it("labels simulation data and explains a missing database", async () => {
    const { unmount } = renderAnalytics({
      "/analytics/summary?days=7": { body: analyticsSummary({ data_mode: "MOCK" }) },
    });
    expect(await screen.findByText(/Simulation mode/)).toBeInTheDocument();
    unmount();
    renderAnalytics({
      "/analytics/summary?days=7": {
        status: 503,
        body: { error: { code: "SERVICE_UNAVAILABLE", message: "Snapshot storage is not configured (DATABASE_URL is not set).", request_id: "r" } },
      },
    });
    expect(await screen.findByText(/Snapshot storage is not configured/)).toBeInTheDocument();
  });

  it("does not show an error from another window while the selected one loads", async () => {
    let release: (() => void) | undefined;
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    const stub = stubFetch({
      "/analytics/summary?days=7": {
        status: 503,
        body: { error: { code: "SERVICE_UNAVAILABLE", message: "Snapshot storage is unavailable.", request_id: "r" } },
      },
      "/analytics/summary?days=30": { body: analyticsSummary({ days: 30 }) },
    });
    const client = createApiClient("http://localhost:8000/api/v1", (async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).endsWith("days=30")) await pending;
      return stub(input, init);
    }) as typeof fetch);
    render(<AnalyticsView client={client} />);
    expect(await screen.findByText(/Snapshot storage is unavailable/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "30 d" }));
    expect(screen.queryByText(/Snapshot storage is unavailable/)).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Loading analytics");
    release?.();
    await waitFor(() => expect(screen.queryByRole("status")).not.toBeInTheDocument());
  });
});
