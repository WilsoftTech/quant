import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { OpportunitiesView } from "@/features/opportunities/opportunities-view";
import { createApiClient } from "@/lib/api/client";

import { opportunities, opportunity, opportunityEngine, stubFetch } from "./fixtures";

type Routes = Record<string, { status?: number; body: unknown }>;

function renderBoard(routes: Routes) {
  const client = createApiClient("http://localhost:8000/api/v1", stubFetch(routes));
  return render(<OpportunitiesView client={client} />);
}

const CARD = "Buy USDT via MTNMobileMoney, sell via MTNMobileMoney";

describe("Opportunities board", () => {
  it("explains that the engine is idle while ingestion is off", async () => {
    renderBoard({
      "/opportunities/engine": { body: opportunityEngine({ enabled: false }) },
      "/opportunities?state=active": { body: opportunities() },
    });
    expect(await screen.findAllByText("Engine idle")).toHaveLength(2);
    expect(screen.getByText(/INGESTION_ENABLED=true/)).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: /Active opportunities/ })).not.toBeInTheDocument();
    expect(screen.getByText(/never places orders/)).toBeInTheDocument();
  });

  it("keeps stored history available while the engine is idle", async () => {
    renderBoard({
      "/opportunities/engine": { body: opportunityEngine({ enabled: false }) },
      "/opportunities?state=active": { body: opportunities() },
      "/opportunities?state=all": { body: opportunities(opportunity({ state: "EXPIRED" })) },
    });
    expect(await screen.findByText(/Nothing is active while the engine is idle/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Recent (stored)" }));
    expect(await screen.findByRole("region", { name: "Recent opportunities" })).toBeInTheDocument();
  });

  it("shows an error with a retry when the selected view fails, never the other view", async () => {
    renderBoard({
      "/opportunities/engine": { body: opportunityEngine() },
      "/opportunities?state=active": { body: opportunities(opportunity()) },
      "/opportunities?state=all": {
        status: 503,
        body: { error: { code: "SERVICE_UNAVAILABLE", message: "Opportunity storage is unavailable.", request_id: "r" } },
      },
    });
    expect(await screen.findByRole("region", { name: "Active opportunities" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Recent (stored)" }));
    expect(await screen.findByText(/Opportunity storage is unavailable/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Retry/ })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Active opportunities" })).not.toBeInTheDocument();
    expect(screen.queryByText(/showing previous result/)).not.toBeInTheDocument();
  });

  it("shows the normal empty state when nothing qualifies", async () => {
    renderBoard({
      "/opportunities/engine": { body: opportunityEngine({ active_opportunities: 0 }) },
      "/opportunities?state=active": { body: opportunities() },
    });
    expect(await screen.findByText("No opportunity right now")).toBeInTheDocument();
    expect(screen.getByText("Costs verified for 1 of 1 rail pairs")).toBeInTheDocument();
  });

  it("renders a net-profitable cycle and its exact cost breakdown", async () => {
    renderBoard({
      "/opportunities/engine": { body: opportunityEngine() },
      "/opportunities?state=active": { body: opportunities(opportunity()) },
    });
    const card = await screen.findByRole("article", { name: CARD });
    expect(within(card).getByText("Projected net profit")).toBeInTheDocument();
    expect(within(card).getByText("Live data")).toBeInTheDocument();
    expect(within(card).getByText("432,800.00")).toBeInTheDocument();
    expect(within(card).getByText("2,900.00")).toBeInTheDocument();
    expect(within(card).getByText("900.00")).toBeInTheDocument();
    expect(within(card).getByText("0.20 %")).toBeInTheDocument();
    expect(within(card).getByText("Limit unit unverified")).toBeInTheDocument();

    const open = within(card).getByRole("button", { name: "Open details and cost breakdown" });
    fireEvent.click(open);
    const dialog = within(card).getByRole("dialog", { name: CARD.replace("USDT ", "") });
    expect(dialog).toHaveFocus();
    const table = within(dialog).getByRole("table");
    expect(within(table).getByText("431,300.00")).toBeInTheDocument();
    expect(within(table).getByText("434,200.00")).toBeInTheDocument();
    expect(within(table).getByText("− 1,500.00")).toBeInTheDocument();
    expect(within(table).getByText("0.1 USDT")).toBeInTheDocument(); // charged in the asset
    expect(within(table).getByText("Safety buffer: Fixed allowance per cycle")).toBeInTheDocument();
    expect(within(card).getByText(/not a\s+realized gain/)).toBeInTheDocument();
  });

  const blocked = {
    status: "BLOCKED" as const,
    checked_on: "2026-12-20",
    blockers: [
      { code: "TARIFF_UNVERIFIED", subject: "mtn-send", message: "Tariff mtn-send is waiting for verification." },
    ],
    tariffs: [],
  };

  it("withholds the net figure and says why when the gate is blocked", async () => {
    renderBoard({
      "/opportunities/engine": {
        body: opportunityEngine({
          costs: { ready_rail_pairs: 0, total_rail_pairs: 9, settlement_profile_version: null },
        }),
      },
      "/opportunities?state=active": {
        body: opportunities(opportunity({ profitability: "GROSS_ONLY", gate: blocked, projection: null })),
      },
    });
    const card = await screen.findByRole("article", { name: CARD });
    expect(within(card).getByText("Gross only")).toBeInTheDocument();
    expect(within(card).getByText("withheld")).toBeInTheDocument();
    expect(screen.getByText("No rail pair has complete, verified costs")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Review cost profiles" })).toHaveAttribute(
      "href",
      "/settings/cost-profiles",
    );
    fireEvent.click(within(card).getByRole("button", { name: "Open details: why net is withheld" }));
    expect(within(card).getByText("Tariff mtn-send is waiting for verification.")).toBeInTheDocument();
  });

  it("trusts the gate over a projection that should not be there", async () => {
    renderBoard({
      "/opportunities/engine": { body: opportunityEngine() },
      "/opportunities?state=active": { body: opportunities(opportunity({ gate: blocked })) },
    });
    const card = await screen.findByRole("article", { name: CARD });
    fireEvent.click(within(card).getByRole("button", { name: "Open details: why net is withheld" }));
    expect(within(card).queryByText("900.00")).not.toBeInTheDocument();
    expect(within(card).getAllByText("withheld")).toHaveLength(2);
  });

  it("shows both legs with links to the underlying snapshot and counterparty, and closes on Escape", async () => {
    renderBoard({
      "/opportunities/engine": { body: opportunityEngine() },
      "/opportunities?state=active": { body: opportunities(opportunity()) },
    });
    const card = await screen.findByRole("article", { name: CARD });
    const open = within(card).getByRole("button", { name: "Open details and cost breakdown" });
    open.focus();
    fireEvent.click(open);
    const dialog = within(card).getByRole("dialog");
    const buy = within(dialog).getByRole("region", { name: "Buy leg" });
    expect(within(buy).getByRole("link", { name: "Underlying MTNMobileMoney snapshot" })).toHaveAttribute(
      "href",
      "/markets#slice-MTNMobileMoney",
    );
    expect(within(buy).getByRole("link", { name: /^Seller [0-9a-f]{8} history$/ }).getAttribute("href")).toMatch(
      /^\/merchants#[0-9a-f]{32}$/,
    );
    expect(within(dialog).getByRole("region", { name: "Sell leg" })).toBeInTheDocument();
    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => expect(within(card).queryByRole("dialog")).not.toBeInTheDocument());
    expect(open).toHaveFocus();
  });

  it("counts down to the end of the freshness window, and says when it has passed", async () => {
    const recent = new Date(Date.now() - 30_000).toISOString();
    renderBoard({
      "/opportunities/engine": { body: opportunityEngine() },
      "/opportunities?state=active": {
        body: opportunities(
          opportunity({ id: "fresh", freshness: { state: "LIVE", observed_at: recent, max_age_seconds: 180 } }),
          opportunity({ id: "old", freshness: { state: "STALE", observed_at: "2020-01-01T00:00:00Z", max_age_seconds: 180 } }),
        ),
      },
    });
    expect(await screen.findByText(/^2:(29|30)$/)).toBeInTheDocument();
    expect(screen.getByText(/past its freshness window/)).toBeInTheDocument();
  });

  it("switches to stored history on request", async () => {
    renderBoard({
      "/opportunities/engine": { body: opportunityEngine() },
      "/opportunities?state=active": { body: opportunities() },
      "/opportunities?state=all": {
        body: opportunities(
          opportunity({ state: "EXPIRED", ended_at: "2026-12-20T10:20:00Z", end_reason: "DATA_STALE" }),
        ),
      },
    });
    expect(await screen.findByText("No opportunity right now")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Recent (stored)" }));
    const card = await screen.findByRole("article", { name: CARD });
    expect(within(card).getByText(/ended .*\(data stale\)/)).toBeInTheDocument();
    expect(within(card).queryByText(/freshness window/)).not.toBeInTheDocument();
  });

  it("labels simulation data", async () => {
    renderBoard({
      "/opportunities/engine": { body: opportunityEngine({ data_mode: "MOCK", provider_id: "mock" }) },
      "/opportunities?state=active": {
        body: opportunities(opportunity({ data_mode: "MOCK", provider_id: "mock" })),
      },
    });
    expect(await screen.findByText("Simulation mode.")).toBeInTheDocument();
  });

  it("shows an error with retry when the API is unreachable", async () => {
    renderBoard({});
    expect(await screen.findByRole("button", { name: /retry/i })).toBeInTheDocument();
  });
});
