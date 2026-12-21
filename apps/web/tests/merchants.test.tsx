import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { MerchantsView } from "@/features/merchants/merchants-view";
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

  it("shows an empty state before the first cycle", async () => {
    renderMerchants({
      "/ingestion/status": { body: ingestionStatus() },
      "/merchants": { body: list() },
    });
    expect(await screen.findByText("No counterparties yet")).toBeInTheDocument();
  });
});
