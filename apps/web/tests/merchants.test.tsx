import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { MerchantsView, merchantFromHash } from "@/features/merchants/merchants-view";
import { createApiClient } from "@/lib/api/client";
import type { ApiEnvelope, MerchantSummaryView } from "@/types/api";

import { ingestionStatus, merchantDetail, merchantSummary, stubFetch } from "./fixtures";

type Routes = Record<string, { status?: number; body: unknown }>;

function renderMerchants(routes: Routes) {
  const client = createApiClient("http://localhost:8000/api/v1", stubFetch(routes));
  return render(<MerchantsView client={client} />);
}

function list(...items: MerchantSummaryView[]): ApiEnvelope<MerchantSummaryView[]> {
  return {
    data: items,
    meta: { request_id: "req-test-1234", generated_at: "2026-12-20T10:00:00Z", data_mode: "LIVE" },
  };
}

describe("Merchants", () => {
  it("explains how to enable ingestion when it is off", async () => {
    renderMerchants({
      "/ingestion/status": { body: ingestionStatus({ enabled: false, running: false }) },
      "/merchants": { body: list() },
    });
    expect(await screen.findByText("Ingestion is off")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("lists pseudonymous counterparties with grades and loads history on selection", async () => {
    const weak = merchantSummary({
      advertiser_key: "fedcba9876543210fedcba9876543210",
      is_merchant: false,
      month_order_count: 4,
      month_completion_ratio: "0.5",
      positive_feedback_ratio: "1",
      score: { score: "0.5580", grade: "D", incomplete: false, low_history: true },
      listings: 1,
      directions: ["USER_SELLS_ASSET"],
    });
    renderMerchants({
      "/ingestion/status": { body: ingestionStatus() },
      "/merchants": { body: list(merchantSummary(), weak) },
      "/merchants/0123456789abcdef0123456789abcdef": { body: merchantDetail() },
    });

    const table = await screen.findByRole("table", { name: "Counterparties with reliability scores" });
    const rows = within(table).getAllByRole("row");
    expect(rows).toHaveLength(1 + 2);
    expect(within(rows[1]).getByText("A")).toBeInTheDocument();
    expect(within(rows[1]).getByText("Merchant")).toBeInTheDocument();
    expect(within(rows[1]).getByText("97.8 %")).toBeInTheDocument();
    expect(within(rows[2]).getByText("D")).toBeInTheDocument();
    expect(within(rows[2]).getByText("low history")).toBeInTheDocument();
    expect(screen.getByText("Select a counterparty to see its stored history.")).toBeInTheDocument();

    const pick = within(rows[1]).getByRole("button", { name: "01234567" });
    fireEvent.click(pick);
    expect(pick).toHaveAttribute("aria-pressed", "true");
    expect(await screen.findByText("0123456789abcdef0123456789abcdef")).toBeInTheDocument();
    expect(screen.getByText("140")).toBeInTheDocument();
    expect(screen.getByText("of 7")).toBeInTheDocument();
  });

  it("keeps the table but says so when a refresh fails, and recovers", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const routes: Routes = {
        "/ingestion/status": { body: ingestionStatus() },
        "/merchants": { body: list(merchantSummary()) },
      };
      renderMerchants(routes);
      await screen.findByRole("table");
      const good = routes["/merchants"];
      routes["/merchants"] = { status: 503, body: {} };
      await act(() => vi.advanceTimersByTimeAsync(30_000));
      expect(await screen.findByText(/refresh failed, showing previous result/)).toBeInTheDocument();
      expect(screen.getByRole("table")).toBeInTheDocument();
      routes["/merchants"] = good;
      await act(() => vi.advanceTimersByTimeAsync(30_000));
      await waitFor(() => expect(screen.queryByText(/refresh failed/)).not.toBeInTheDocument());
    } finally {
      vi.useRealTimers();
    }
  });

  it("lets the operator retry a history that is not stored yet", async () => {
    const path = "/merchants/0123456789abcdef0123456789abcdef";
    const routes: Routes = {
      "/ingestion/status": { body: ingestionStatus() },
      "/merchants": { body: list(merchantSummary()) },
      [path]: {
        status: 404,
        body: { error: { code: "NOT_FOUND", message: "No stored observations", request_id: "r", details: null } },
      },
    };
    renderMerchants(routes);
    fireEvent.click(await screen.findByRole("button", { name: "01234567" }));
    const retry = await screen.findByRole("button", { name: /retry|try again/i });
    routes[path] = { body: merchantDetail() };
    fireEvent.click(retry);
    expect(await screen.findByText("of 7")).toBeInTheDocument();
  });

  it("shows an empty state before the first cycle", async () => {
    renderMerchants({
      "/ingestion/status": { body: ingestionStatus() },
      "/merchants": { body: list() },
    });
    expect(await screen.findByText("No counterparties yet")).toBeInTheDocument();
  });

  it("opens the counterparty named in the URL hash and keeps the hash in step", async () => {
    const key = "0123456789abcdef0123456789abcdef";
    window.history.replaceState(null, "", `/merchants#${key}`);
    renderMerchants({
      "/ingestion/status": { body: ingestionStatus() },
      "/merchants": { body: list(merchantSummary()) },
      [`/merchants/${key}`]: { body: merchantDetail() },
    });
    expect(await screen.findByText("Days observed")).toBeInTheDocument();
    expect(merchantFromHash("#not-a-key")).toBeNull();
    expect(merchantFromHash(`#${key}`)).toBe(key);
    window.history.replaceState(null, "", "/");
  });

  it("follows the hash when it changes without a reload", async () => {
    const first = "0123456789abcdef0123456789abcdef";
    const second = "fedcba9876543210fedcba9876543210";
    window.history.replaceState(null, "", `/merchants#${first}`);
    try {
      renderMerchants({
        "/ingestion/status": { body: ingestionStatus() },
        "/merchants": { body: list(merchantSummary()) },
        [`/merchants/${first}`]: { body: merchantDetail() },
        [`/merchants/${second}`]: { body: merchantDetail({ advertiser_key: second }) },
      });
      expect(await screen.findByText(first)).toBeInTheDocument();

      act(() => {
        window.history.replaceState(null, "", `/merchants#${second}`);
        window.dispatchEvent(new HashChangeEvent("hashchange"));
      });
      expect(await screen.findByText(second)).toBeInTheDocument();
      expect(screen.queryByText(first)).not.toBeInTheDocument();

      act(() => {
        window.history.replaceState(null, "", "/merchants#not-a-key");
        window.dispatchEvent(new PopStateEvent("popstate"));
      });
      expect(await screen.findByText("Select a counterparty to see its stored history.")).toBeInTheDocument();
    } finally {
      window.history.replaceState(null, "", "/");
    }
  });
});
