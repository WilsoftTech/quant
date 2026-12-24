import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import axe from "axe-core";
import { describe, expect, it } from "vitest";

import { AlertsView } from "@/features/alerts/alerts-view";
import { createApiClient } from "@/lib/api/client";
import type { AlertView, ApiEnvelope, DeliveryView, NotificationStatus } from "@/types/api";

import { stubFetch } from "./fixtures";

type Routes = Record<string, { status?: number; body: unknown }>;

const META = { request_id: "req-test-1234", generated_at: "2026-12-24T10:00:00Z", data_mode: null };

function envelope<T>(data: T): ApiEnvelope<T> {
  return { data, meta: META } as ApiEnvelope<T>;
}

function status(overrides: Partial<NotificationStatus> = {}): ApiEnvelope<NotificationStatus> {
  return envelope({
    enabled: true,
    channel: "telegram",
    credentials_configured: true,
    rules: {
      opportunity_alerts: true,
      provider_alerts: true,
      trigger_state: "ACTIVE",
      requires_verified_net_profit: true,
      min_net_return_ratio: "0.005",
      min_net_profit: "5000",
      min_size: "0",
      min_merchant_score: "0.7",
      rails: ["MTNMobileMoney", "airtelmoney"],
      quiet_hours_start: "22:00:00",
      quiet_hours_end: "06:30:00",
      timezone: "Africa/Kampala",
    },
    limits: {
      min_interval_seconds: 3,
      max_per_minute: 20,
      max_per_hour: 20,
      max_attempts: 3,
      opportunity_max_age_seconds: 300,
    },
    digest_enabled: true,
    digest_hour: 8,
    quiet_now: false,
    queue_depth: 0,
    sent_last_hour: 2,
    sent_total: 2,
    suppressed_total: 5,
    failed_total: 1,
    last_sent_at: "2026-12-24T09:58:00Z",
    last_failure_code: "TELEGRAM_UNAVAILABLE",
    last_failure_at: "2026-12-24T09:30:00Z",
    pending_writes: 0,
    last_flush_failed: false,
    retention_days: 90,
    generated_at: "2026-12-24T10:00:00Z",
    ...overrides,
  });
}

function delivery(overrides: Partial<DeliveryView> = {}): DeliveryView {
  return {
    kind: "OPPORTUNITY_NEW",
    status: "SENT",
    reason: null,
    subject: "00000000-0000-4000-8000-000000000001",
    title: "USDT/UGX MTNMobileMoney → MTNMobileMoney",
    channel: "telegram",
    data_mode: "LIVE",
    attempts: 1,
    http_status: null,
    decided_at: "2026-12-24T09:58:00Z",
    sent_at: "2026-12-24T09:58:00Z",
    ...overrides,
  };
}

const DELIVERIES = [
  delivery(),
  delivery({
    status: "SUPPRESSED",
    reason: "NOT_NET_PROFITABLE",
    subject: "00000000-0000-4000-8000-000000000002",
    sent_at: null,
    attempts: 0,
    decided_at: "2026-12-24T09:50:00Z",
  }),
  delivery({
    kind: "PROVIDER_ALERT_OPENED",
    status: "FAILED",
    reason: "TELEGRAM_UNAVAILABLE",
    subject: "binance:PROVIDER_UNAVAILABLE",
    title: "PROVIDER_UNAVAILABLE opened",
    attempts: 3,
    http_status: 502,
    sent_at: null,
    decided_at: "2026-12-24T09:30:00Z",
  }),
];

const PROVIDER_ALERTS: AlertView[] = [
  {
    alert_type: "PROVIDER_UNAVAILABLE",
    severity: "CRITICAL",
    message: "Provider failing.",
    opened_at: "2026-12-24T09:30:00Z",
    resolved_at: "2026-12-24T09:40:00Z",
    provider_id: "binance",
  },
];

function renderAlerts(routes: Routes, calls: string[] = []) {
  const stub = stubFetch(routes);
  const fetchImpl = ((input: RequestInfo | URL, init?: RequestInit) => {
    calls.push(String(input));
    return stub(input, init);
  }) as typeof fetch;
  return render(<AlertsView client={createApiClient("http://localhost:8000/api/v1", fetchImpl)} />);
}

function routes(overrides: Routes = {}): Routes {
  return {
    "/notifications/status": { body: status() },
    "/notifications/deliveries": { body: envelope(DELIVERIES) },
    "/alerts?state=all": { body: envelope(PROVIDER_ALERTS) },
    ...overrides,
  };
}

function panel(name: string): HTMLElement {
  const section = screen.getByRole("heading", { name }).closest("section");
  if (!section) throw new Error(`no panel ${name}`);
  return section;
}

describe("Alerts", () => {
  it("shows the rules in effect and the delivery counters", async () => {
    renderAlerts(routes());
    expect(await screen.findByText("Telegram on")).toBeInTheDocument();
    const rules = panel("Rules in effect");
    expect(within(rules).getByText("0.50 %")).toBeInTheDocument();
    expect(within(rules).getByText("5,000 UGX")).toBeInTheDocument();
    expect(within(rules).getByText("MTNMobileMoney, airtelmoney")).toBeInTheDocument();
    expect(within(rules).getByText("22:00 to 06:30")).toBeInTheDocument();
    expect(within(rules).getByText(/costs are verified can be announced/)).toBeInTheDocument();
    const delivery = panel("Delivery");
    expect(within(delivery).getByText("2 / 20")).toBeInTheDocument();
    expect(within(delivery).getByText("08:00")).toBeInTheDocument();
  });

  it("lists every decision with its outcome and reason", async () => {
    renderAlerts(routes());
    const table = await screen.findByRole("table", { name: "Alert decisions, newest first" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(3);
    expect(within(rows[0]).getByText("Sent")).toBeInTheDocument();
    expect(within(rows[1]).getByText("Suppressed")).toBeInTheDocument();
    expect(within(rows[1]).getByText(/not net profitable/i)).toBeInTheDocument();
    expect(within(rows[2]).getByText("Failed")).toBeInTheDocument();
    expect(within(rows[2]).getByText(/HTTP 502/)).toBeInTheDocument();
    expect(within(rows[2]).getByText("3")).toBeInTheDocument();
  });

  it("filters decisions through the API", async () => {
    const calls: string[] = [];
    renderAlerts(
      routes({
        "/notifications/deliveries?status=FAILED": { body: envelope([DELIVERIES[2]]) },
      }),
      calls,
    );
    await screen.findByRole("table", { name: "Alert decisions, newest first" });
    fireEvent.change(screen.getByLabelText("Show"), { target: { value: "FAILED" } });
    await waitFor(() =>
      expect(calls.some((url) => url.endsWith("/notifications/deliveries?status=FAILED"))).toBe(true),
    );
    await waitFor(() =>
      expect(
        within(screen.getByRole("table", { name: "Alert decisions, newest first" })).getAllByRole("row"),
      ).toHaveLength(2),
    );
  });

  it("explains how to switch alerts on", async () => {
    renderAlerts(
      routes({
        "/notifications/status": { body: status({ enabled: false, credentials_configured: false }) },
        "/notifications/deliveries": { body: envelope([]) },
      }),
    );
    expect(await screen.findByText("Telegram alerts are off")).toBeInTheDocument();
    expect(screen.getByText(/No token or chat id is configured/)).toBeInTheDocument();
    expect(screen.getByText("No decisions yet")).toBeInTheDocument();
  });

  it("shows provider alerts, and keeps the page when they cannot be read", async () => {
    const { unmount } = renderAlerts(routes());
    expect(await screen.findByText(/→ resolved/)).toBeInTheDocument();
    unmount();

    renderAlerts(
      routes({
        "/alerts?state=all": {
          status: 503,
          body: { error: { code: "STORAGE_UNAVAILABLE", message: "No database", request_id: "r", details: {} } },
        },
      }),
    );
    expect(await screen.findByText(/Provider alerts could not be loaded/)).toBeInTheDocument();
    expect(screen.getByRole("table", { name: "Alert decisions, newest first" })).toBeInTheDocument();
  });

  it("labels simulated decisions", async () => {
    renderAlerts(
      routes({
        "/notifications/deliveries": { body: envelope([delivery({ data_mode: "MOCK" })]) },
      }),
    );
    expect(await screen.findByText("Sim")).toBeInTheDocument();
  });

  it("has no accessibility violations (axe, structure only)", async () => {
    const { container } = render(
      <main>
        <AlertsView
          client={createApiClient("http://localhost:8000/api/v1", stubFetch(routes()))}
        />
      </main>,
    );
    await screen.findByRole("table", { name: "Alert decisions, newest first" });
    const result = await axe.run(container, {
      rules: { "color-contrast": { enabled: false } },
      resultTypes: ["violations"],
    });
    expect(result.violations.map((v) => v.id)).toEqual([]);
  });
});
