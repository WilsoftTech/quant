import { fireEvent, render, screen, within } from "@testing-library/react";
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
    expect(screen.queryByRole("region", { name: "Active opportunities" })).not.toBeInTheDocument();
    expect(screen.getByText(/never places orders/)).toBeInTheDocument();
  });

  it("shows the normal empty state when nothing qualifies", async () => {
    renderBoard({
      "/opportunities/engine": { body: opportunityEngine({ active_opportunities: 0 }) },
      "/opportunities?state=active": { body: opportunities() },
    });
    expect(await screen.findByText("No opportunity right now")).toBeInTheDocument();
    expect(screen.getByText("Every cost for the polled rails is known.")).toBeInTheDocument();
  });

  it("renders a net-profitable cycle and its exact cost breakdown", async () => {
    renderBoard({
      "/opportunities/engine": { body: opportunityEngine() },
      "/opportunities?state=active": { body: opportunities(opportunity()) },
    });
    const card = await screen.findByRole("article", { name: CARD });
    expect(within(card).getByText("Net profitable")).toBeInTheDocument();
    expect(within(card).getByText("Live data")).toBeInTheDocument();
    expect(within(card).getByText("432,800.00")).toBeInTheDocument();
    expect(within(card).getByText("2,900.00")).toBeInTheDocument();
    expect(within(card).getByText("900.00")).toBeInTheDocument();
    expect(within(card).getByText("0.20 %")).toBeInTheDocument();
    expect(within(card).getByText("Limit unit unverified")).toBeInTheDocument();

    const toggle = within(card).getByRole("button", { name: "Show cost breakdown" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    const table = within(card).getByRole("table");
    expect(within(table).getByText("431,300.00")).toBeInTheDocument();
    expect(within(table).getByText("434,200.00")).toBeInTheDocument();
    expect(within(table).getByText("− 1,500.00")).toBeInTheDocument();
    expect(within(table).getByText("− 500.00")).toBeInTheDocument();
  });

  it("never claims a net profit when a cost is unknown", async () => {
    const grossOnly = opportunity({
      profitability: "GROSS_ONLY",
      costs: [
        { code: "RAIL_SEND_FEE", description: "Send fee on MTNMobileMoney", rail: "MTNMobileMoney", amount: null },
      ],
      total_costs: null,
      net_profit: null,
      net_return_ratio: null,
      unknown_costs: ["rails.MTNMobileMoney.send_fee"],
      cost_profile_version: null,
    });
    renderBoard({
      "/opportunities/engine": { body: opportunityEngine({ cost_profile: null }) },
      "/opportunities?state=active": { body: opportunities(grossOnly) },
    });
    const card = await screen.findByRole("article", { name: CARD });
    expect(within(card).getByText("Gross only")).toBeInTheDocument();
    expect(within(card).getByText("unknown")).toBeInTheDocument();
    expect(within(card).getByText("1 costs unknown")).toBeInTheDocument();
    expect(screen.getByText("No cost profile configured")).toBeInTheDocument();

    fireEvent.click(within(card).getByRole("button", { name: "Show cost breakdown" }));
    expect(within(card).getByText("UNKNOWN")).toBeInTheDocument();
    expect(within(card).getByText("not computed: costs unknown")).toBeInTheDocument();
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
