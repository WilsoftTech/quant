/**
 * Automated accessibility checks (axe-core) on the Phase 04 views with data loaded.
 *
 * jsdom has no layout or canvas, so colour contrast and scrolling are checked in a real browser
 * instead (see the Phase 04 report); everything structural (names, roles, labels, landmarks within
 * the view, table headers, ARIA) is checked here.
 */
import { fireEvent, render, screen } from "@testing-library/react";
import axe from "axe-core";
import type { ReactElement } from "react";
import { describe, expect, it } from "vitest";

import { AnalyticsView } from "@/features/analytics/analytics-view";
import { MarketsView } from "@/features/markets/markets-view";
import { OpportunitiesView } from "@/features/opportunities/opportunities-view";
import { createApiClient } from "@/lib/api/client";

import {
  aggregateHistory,
  aggregateQuery,
  analyticsSummary,
  ingestionStatus,
  latestSnapshots,
  markets,
  opportunities,
  opportunity,
  opportunityEngine,
  snapshot,
  stubFetch,
} from "./fixtures";

const client = createApiClient(
  "http://localhost:8000/api/v1",
  stubFetch({
    "/markets/supported": { body: markets("LIVE") },
    "/ingestion/status": { body: ingestionStatus() },
    "/markets/snapshots/latest": {
      body: latestSnapshots(snapshot("USER_BUYS_ASSET"), snapshot("USER_SELLS_ASSET")),
    },
    [aggregateQuery()]: { body: aggregateHistory() },
    "/merchants": { body: { data: [], meta: {} } },
    "/analytics/summary?days=7": { body: analyticsSummary() },
    "/opportunities/engine": { body: opportunityEngine() },
    "/opportunities?state=active": { body: opportunities(opportunity()) },
  }),
);

async function violations(ui: ReactElement, ready: () => Promise<unknown>, act?: () => void) {
  const { container } = render(<main>{ui}</main>);
  await ready();
  act?.();
  const result = await axe.run(container, {
    rules: { "color-contrast": { enabled: false } },
    resultTypes: ["violations"],
  });
  return result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`);
}

describe("accessibility (axe)", () => {
  it("Markets with charts, filters and tables has no violations", async () => {
    expect(
      await violations(
        <MarketsView client={client} />,
        () => screen.findByRole("figure", { name: /Average best buy and sell price/ }),
        () => fireEvent.click(screen.getByRole("button", { name: "Show data table" })),
      ),
    ).toEqual([]);
  });

  it("Opportunities with the detail drawer open has no violations", async () => {
    expect(
      await violations(
        <OpportunitiesView client={client} />,
        () => screen.findByRole("button", { name: "Open details and cost breakdown" }),
        () => fireEvent.click(screen.getByRole("button", { name: "Open details and cost breakdown" })),
      ),
    ).toEqual([]);
  });

  it("Analytics has no violations", async () => {
    expect(
      await violations(<AnalyticsView client={client} />, () =>
        screen.findByRole("table", { name: /per rail and side/ }),
      ),
    ).toEqual([]);
  });
});

// jsdom cannot scroll, so axe's scrollable-region rule never fires here; a real browser found
// these (Phase 04 report). Pin the fixes structurally instead.
describe("structure axe cannot see under jsdom", () => {
  it("every scrolling table wrapper is a named, keyboard-focusable region", async () => {
    const { container } = render(
      <main>
        <MarketsView client={client} />
        <AnalyticsView client={client} />
      </main>,
    );
    await screen.findByRole("figure", { name: /Average best buy and sell price/ });
    await screen.findByRole("table", { name: /per rail and side/ });
    fireEvent.click(screen.getByRole("button", { name: "Show data table" }));

    const scrollers = [...container.querySelectorAll<HTMLElement>(".overflow-x-auto, .overflow-auto")];
    expect(scrollers.length).toBeGreaterThanOrEqual(5);
    for (const element of scrollers) {
      expect(element.tabIndex).toBe(0);
      expect(element.getAttribute("role")).toBe("region");
      expect(element.getAttribute("aria-label")).toBeTruthy();
    }
  });

  it("charts are named figures, never an image role (the library puts a link inside)", async () => {
    const { container } = render(<MarketsView client={client} />);
    await screen.findByRole("figure", { name: /Average best buy and sell price/ });
    expect(container.querySelector('[role="img"]')).toBeNull();
  });
});
