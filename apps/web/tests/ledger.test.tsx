import { fireEvent, render, screen, within } from "@testing-library/react";
import axe from "axe-core";
import { describe, expect, it } from "vitest";

import { PortfolioView } from "@/features/portfolio/portfolio-view";
import { TransactionsView } from "@/features/transactions/transactions-view";
import { createApiClient } from "@/lib/api/client";
import type {
  ApiEnvelope,
  CycleView,
  EntryListView,
  PortfolioView as Portfolio,
  ReconciliationView,
  RecordView,
  TrialBalanceView,
} from "@/types/api";

import { stubFetch } from "./fixtures";

type Routes = Record<string, { status?: number; body: unknown }>;
const BASE = "http://localhost:8000/api/v1";

function envelope<T>(data: T, mode: "LIVE" | "MOCK" | null = null): ApiEnvelope<T> {
  return {
    data,
    meta: { request_id: "req-ledger-1", generated_at: "2026-12-25T10:00:00Z", data_mode: mode },
  } as ApiEnvelope<T>;
}

function portfolio(overrides: Partial<Portfolio> = {}): Portfolio {
  return {
    books: "REAL",
    as_of: "2026-12-25T10:00:00Z",
    fiat: "UGX",
    valuation_policy: "Conservative bid: the lowest of the per-rail best prices (ADR 0019).",
    holdings: [
      { account: "assets:mtn:ugx", name: "MTN MoMo wallet", currency: "UGX", balance: "500000", value: "500000", value_state: "VALUED", share: "0.5688282138" },
      { account: "assets:binance:usdt", name: "Binance funding wallet (USDT)", currency: "USDT", balance: "100", value: "379000", value_state: "VALUED", share: "0.4311717862" },
    ],
    valuations: [
      {
        asset: "USDT",
        fiat: "UGX",
        quantity: "100",
        state: "VALUED",
        value: "379000",
        quote: {
          asset: "USDT",
          fiat: "UGX",
          price: "3790",
          payment_method: "airtelmoney",
          observed_at: "2026-12-25T09:59:00Z",
          data_mode: "LIVE",
          visible_quantity: "80",
          rails_considered: 3,
        },
        exceeds_visible_depth: true,
        reason: null,
      },
    ],
    capital: "879000",
    capital_complete: true,
    clearing: [{ currency: "UGX", amount: "-50000" }],
    realised: [{ currency: "UGX", amount: "3616" }],
    closed_cycles: 1,
    open_cycles: 0,
    costs: [{ currency: "USDT", amount: "0.1" }],
    valuation_data_mode: "LIVE",
    limitations: ["Unrealised profit is not computed."],
    ...overrides,
  };
}

function record(overrides: Partial<RecordView> = {}): RecordView {
  return {
    id: "8f2b6f1e-0000-4000-8000-000000000001",
    kind: "STATEMENT_LINE",
    occurred_at: "2026-12-20T12:00:00Z",
    has_time: true,
    account: "assets:mtn:ugx",
    currency: "UGX",
    amount: "50000",
    side: null,
    status: null,
    payment_method: null,
    not_posted_reason: null,
    entry_key: "statement:mtn-momo:abc",
    warnings: [],
    has_personal_data: true,
    ...overrides,
  };
}

const TRIAL: TrialBalanceView = {
  books: "REAL",
  balanced: true,
  currencies: [
    { currency: "UGX", total: "0", balanced: true },
    { currency: "USDT", total: "0", balanced: true },
  ],
  accounts: [
    { code: "assets:mtn:ugx", name: "MTN MoMo wallet", type: "ASSET", currency: "UGX", role: "GENERAL", rails: ["MTNMobileMoney"], balance: "500000", net: "500000", postings: 3 },
    { code: "clearing:p2p:ugx", name: "P2P clearing", type: "ASSET", currency: "UGX", role: "CLEARING", rails: [], balance: "-50000", net: "-50000", postings: 2 },
  ],
};

const RECONCILIATION: ReconciliationView = {
  books: "REAL",
  rules: { window_minutes: 120, timezone: "Africa/Kampala" },
  orders: 2,
  lines: 3,
  matched: 2,
  open: 1,
  explained: 0,
  unrecorded_matches: 0,
  clearing: [{ currency: "UGX", amount: "-50000" }],
  matches: [],
  open_items: [{ record: record(), kind: "STATEMENT_LINE_WITHOUT_ORDER", detail: null }],
  explanations: [],
};

const CYCLES: CycleView[] = [
  {
    key: "2026-12-20-a",
    description: "MTN buy, Airtel sell",
    created_at: "2026-12-21T08:00:00Z",
    state: "CLOSED",
    entries: 2,
    realised: [{ currency: "UGX", amount: "3616" }],
    residual: [{ currency: "USDT", amount: "0" }],
    costs: [{ currency: "USDT", amount: "0.1" }],
  },
];

function entries(account: string | null): EntryListView {
  return {
    books: "REAL",
    total: 6,
    entries: [
      {
        id: "e-1",
        key: account ? "opening:2026-12-01" : "binance:order:1001",
        occurred_at: "2026-12-20T09:00:00Z",
        recorded_at: "2026-12-21T09:00:00Z",
        source: account ? "OPENING" : "BINANCE_ORDER",
        description: account ? "Opening balances" : "Binance P2P BUY 100 USDT for 380000 UGX via MTNMobileMoney",
        reverses: null,
        reversed_by: null,
        cycle: account ? null : "2026-12-20-a",
        created_by: "Test Operator",
        postings: [
          { account: "assets:binance:usdt", currency: "USDT", amount: "100" },
          { account: "clearing:p2p:ugx", currency: "UGX", amount: "-380000" },
        ],
      },
    ],
  };
}

function routes(overrides: Routes = {}): Routes {
  return {
    "/portfolio": { body: envelope(portfolio(), "LIVE") },
    "/ledger/trial-balance": { body: envelope(TRIAL) },
    "/reconciliation": { body: envelope(RECONCILIATION) },
    "/ledger/cycles": { body: envelope(CYCLES) },
    "/ledger/entries?limit=100": { body: envelope(entries(null)) },
    "/ledger/entries?limit=100&account=assets%3Amtn%3Augx": { body: envelope(entries("assets:mtn:ugx")) },
    ...overrides,
  };
}

const client = (r: Routes = routes()) => createApiClient(BASE, stubFetch(r));

describe("PortfolioView", () => {
  it("shows real balances, capital and the conservative valuation with its source", async () => {
    render(<PortfolioView client={client()} />);
    expect(await screen.findByText("879,000")).toBeInTheDocument();
    expect(screen.getByText("Real books")).toBeInTheDocument();
    const holdings = screen.getByRole("table", { name: "Holdings per account" });
    expect(within(holdings).getByText("MTN MoMo wallet")).toBeInTheDocument();
    expect(within(holdings).getByText("56.9 %")).toBeInTheDocument();
    expect(screen.getByText("airtelmoney, lowest of 3 rail(s)")).toBeInTheDocument();
    expect(screen.getByText("Exceeds visible depth")).toBeInTheDocument();
    expect(screen.getByText("3,616 UGX")).toBeInTheDocument();
    expect(screen.getByText("-50,000 UGX")).toBeInTheDocument();
    expect(screen.getByText("Unrealised profit is not computed.")).toBeInTheDocument();
  });

  it("never claims a capital figure without a fresh price", async () => {
    const unknown = portfolio({
      capital: null,
      capital_complete: false,
      holdings: portfolio().holdings.map((h) =>
        h.currency === "USDT" ? { ...h, value: null, value_state: "UNKNOWN", share: null } : { ...h, share: null },
      ),
      valuations: [
        { asset: "USDT", fiat: "UGX", quantity: "100", state: "UNKNOWN", value: null, quote: null, exceeds_visible_depth: false, reason: "no fresh snapshot of advertisers buying the asset" },
      ],
      valuation_data_mode: null,
    });
    render(<PortfolioView client={client(routes({ "/portfolio": { body: envelope(unknown) } }))} />);
    expect(await screen.findByText("Incomplete")).toBeInTheDocument();
    expect(screen.getByText("Not valued")).toBeInTheDocument();
    expect(screen.getByText(/no fresh snapshot/)).toBeInTheDocument();
    expect(screen.queryByText("879,000")).not.toBeInTheDocument();
  });

  it("shows the error when the ledger is not configured", async () => {
    render(
      <PortfolioView
        client={client(
          routes({
            "/portfolio": {
              status: 503,
              body: { error: { code: "SERVICE_UNAVAILABLE", message: "Ledger storage is not configured.", request_id: "r", details: null } },
            },
          }),
        )}
      />,
    );
    expect(await screen.findByText("Unable to load data")).toBeInTheDocument();
    expect(screen.getByText("Ledger storage is not configured.")).toBeInTheDocument();
  });

  it("has no accessibility violations (axe, structure only)", async () => {
    const { container } = render(
      <main>
        <PortfolioView client={client()} />
      </main>,
    );
    await screen.findByRole("table", { name: "Holdings per account" });
    const result = await axe.run(container, { rules: { "color-contrast": { enabled: false } }, resultTypes: ["violations"] });
    expect(result.violations.map((v) => v.id)).toEqual([]);
  });
});

describe("TransactionsView", () => {
  it("shows the trial balance, open exceptions, cycles and the journal", async () => {
    render(<TransactionsView client={client()} />);
    expect((await screen.findAllByText("Balanced")).length).toBeGreaterThan(0);
    const open = await screen.findByRole("table", { name: "Open reconciliation exceptions" });
    expect(within(open).getByText("Statement line without order")).toBeInTheDocument();
    expect(within(open).getByText("50,000 UGX")).toBeInTheDocument();
    const cycles = await screen.findByRole("table", { name: "Trade cycles" });
    expect(within(cycles).getByText("3,616 UGX")).toBeInTheDocument();
    const journal = await screen.findByRole("table", { name: "Journal entries and their postings" });
    expect(within(journal).getByText(/Binance P2P BUY 100 USDT/)).toBeInTheDocument();
    expect(within(journal).getByText("-380,000 UGX")).toBeInTheDocument();
    expect(screen.getByText(/never shown here/)).toBeInTheDocument();
  });

  it("filters the journal by account", async () => {
    render(<TransactionsView client={client()} />);
    await screen.findByText(/Binance P2P BUY 100 USDT/);
    fireEvent.change(screen.getByLabelText("Account"), { target: { value: "assets:mtn:ugx" } });
    expect(await screen.findByText("Opening balances")).toBeInTheDocument();
    expect(screen.queryByText(/Binance P2P BUY 100 USDT/)).not.toBeInTheDocument();
  });

  it("flags an unbalanced ledger and matches waiting to be stored", async () => {
    const off: TrialBalanceView = { ...TRIAL, balanced: false, currencies: [{ currency: "UGX", total: "1", balanced: false }] };
    render(
      <TransactionsView
        client={client(
          routes({
            "/ledger/trial-balance": { body: envelope(off) },
            "/reconciliation": { body: envelope({ ...RECONCILIATION, unrecorded_matches: 2, open_items: [], open: 0 }) },
          }),
        )}
      />,
    );
    expect(await screen.findByText("Not balanced")).toBeInTheDocument();
    expect(await screen.findByText(/2 match\(es\) found but not stored yet/)).toBeInTheDocument();
    expect(screen.getByText("No open exceptions")).toBeInTheDocument();
  });

  it("has no accessibility violations (axe, structure only)", async () => {
    const { container } = render(
      <main>
        <TransactionsView client={client()} />
      </main>,
    );
    await screen.findByRole("table", { name: "Journal entries and their postings" });
    const result = await axe.run(container, { rules: { "color-contrast": { enabled: false } }, resultTypes: ["violations"] });
    expect(result.violations.map((v) => v.id)).toEqual([]);
  });
});
