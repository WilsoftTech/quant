import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { CostProfilesView } from "@/features/cost-profiles/cost-profiles-view";
import { chargeSummary, chargeText, exactPercent, formatDate } from "@/features/cost-profiles/labels";
import { TariffCard } from "@/features/cost-profiles/tariff-card";
import { createApiClient } from "@/lib/api/client";

import { costProfiles, simulation, stubFetch, tariff, tariffDetail, tariffVersion } from "./fixtures";

type Routes = Record<string, { status?: number; body: unknown }>;

function renderView(routes: Routes, spy?: (url: string) => void) {
  const stub = stubFetch(routes);
  const fetchImpl = ((input: RequestInfo | URL, init?: RequestInit) => {
    spy?.(String(input));
    return stub(input, init);
  }) as typeof fetch;
  return render(<CostProfilesView client={createApiClient("http://localhost:8000/api/v1", fetchImpl)} />);
}

const VERIFIED = {
  decision: "VERIFIED" as const,
  reviewer: "Jane Reviewer",
  reviewed_at: "2026-12-19T09:00:00Z",
  content_sha256: "0123456789abcdef".repeat(4),
  note: "Compared with the page.",
  effective_from: "2026-01-01",
  reverify_by: "2027-03-01",
  evidence_sha256: null,
};

async function openTariff(name = "MTN MoMo: send money") {
  const card = await screen.findByRole("article", { name });
  fireEvent.click(within(card).getByRole("button", { expanded: false }));
  return card;
}

describe("labels", () => {
  it("prints ratios and charges exactly, and never shows an unknown as a number", () => {
    expect(exactPercent("0.0050000000")).toBe("0.5 %");
    expect(exactPercent("0.0000000001")).toBe("0.00000001 %");
    expect(exactPercent("1")).toBe("100 %");
    const free = { min_amount: "0", max_amount: null, fixed: "0.00", ratio: "0", minimum: null, maximum: null };
    expect(chargeText(free)).toBe("Free");
    expect(chargeText({ ...free, fixed: "1500", ratio: "0.01", maximum: "5000" })).toBe("1,500 + 1 % (max 5,000)");
    const tax = tariffVersion({ brackets: [{ ...free, ratio: "0.005" }] });
    expect(chargeSummary(tax)).toBe("0.5 %");
    expect(chargeSummary(tariffVersion({ brackets: [{ ...free, fixed: "500" }] }))).toBe("500 UGX");
    expect(chargeSummary(tariffVersion({ brackets: [] }))).toBe("Charge unknown");
    // A minimum alone is a charge, and a zero maximum makes any bracket free.
    expect(chargeText({ ...free, minimum: "100" })).toBe("100");
    expect(chargeSummary(tariffVersion({ brackets: [{ ...free, minimum: "100" }] }))).toBe("100 UGX");
    expect(chargeText({ ...free, minimum: "0" })).toBe("Free");
    expect(chargeText({ ...free, fixed: "1", maximum: "0" })).toBe("Free");
    expect(formatDate("2026-01-01")).toBe("01 Jan 2026");
    expect(formatDate(null)).toBe("not stated");
  });
});

describe("Cost profiles", () => {
  it("says that net profit is blocked and what each rail pair needs", async () => {
    renderView({ "/cost-profiles": { body: costProfiles() } });
    expect(await screen.findByText("Net profit reporting is blocked")).toBeInTheDocument();
    expect(screen.getByText("MTN Mobile Money → MTN Mobile Money")).toBeInTheDocument();
    expect(screen.getByText("No settlement profile.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Settings" })).toHaveAttribute("href", "/settings");
  });

  it("shows brackets, evidence, open questions and the review command of a tariff", async () => {
    renderView({
      "/cost-profiles": { body: costProfiles() },
      "/tariffs/mtn-send": { body: tariffDetail(tariff(), [tariffVersion()]) },
    });
    const card = await openTariff();
    expect(within(card).getByText("Pending verification")).toBeInTheDocument();
    const table = within(card).getByRole("table");
    expect(within(table).getByText("500 – 2,500")).toBeInTheDocument();
    expect(within(table).getByText("2,501 and above")).toBeInTheDocument();
    expect(within(table).getByText("0.5 %")).toBeInTheDocument();
    const source = within(card).getByRole("link", { name: /Example tariffs/ });
    expect(source).toHaveAttribute("href", "https://example.test/tariffs");
    expect(source).toHaveAttribute("rel", "noopener noreferrer");
    expect(within(card).getByText("The page states no effective date.")).toBeInTheDocument();
    const command = within(card).getByLabelText("To verify").textContent;
    expect(command).toContain("verify mtn-send --version 1 --sha256 0123456789ab ");
    expect(command).toContain("--effective-from YYYY-MM-DD");
    expect(await within(card).findByText("Nobody has reviewed this version.")).toBeInTheDocument();
    // Reviews are recorded on the server. Nothing on this page can approve a tariff.
    expect(screen.queryByRole("button", { name: /verify|approve|reject/i })).not.toBeInTheDocument();
  });

  it("does not offer to verify a tariff whose charge is unknown", async () => {
    const unknown = tariff({ brackets: [], verification_gaps: ["the charge itself is unknown (no brackets)"] });
    renderView({
      "/cost-profiles": { body: costProfiles({ tariffs: [unknown] }) },
      "/tariffs/mtn-send": { body: tariffDetail(unknown, [unknown.latest]) },
    });
    const card = await openTariff();
    expect(within(card).getByText("Charge unknown")).toBeInTheDocument();
    expect(within(card).getByText(/never treated as zero/)).toBeInTheDocument();
    expect(within(card).getByText("This version cannot be verified")).toBeInTheDocument();
    expect(within(card).queryByLabelText("To verify")).not.toBeInTheDocument();
    expect(within(card).getByLabelText("To reject or revoke")).toBeInTheDocument();
  });

  it("warns about an expired tariff and keeps its revision history", async () => {
    const expired = tariff(
      { version: 2, status: "EXPIRED", published_effective_to: "2026-12-01", reviews: [VERIFIED] },
      {
        versions: 2,
        problem: { code: "TARIFF_NOT_EFFECTIVE", subject: "mtn-send", message: "Tariff mtn-send has expired." },
      },
    );
    renderView({
      "/cost-profiles": { body: costProfiles({ tariffs: [expired] }) },
      "/tariffs/mtn-send": {
        body: tariffDetail(expired, [expired.latest, tariffVersion({ status: "REJECTED" })]),
      },
    });
    const card = await openTariff();
    expect(within(card).getByText("Expired")).toBeInTheDocument();
    expect(within(card).getByText("Tariff mtn-send has expired.")).toBeInTheDocument();
    expect(within(card).getByText("until 01 Dec 2026")).toBeInTheDocument();
    expect(await within(card).findByText("Version 1")).toBeInTheDocument();
    expect(within(card).getByText(/by Jane Reviewer/)).toBeInTheDocument();
    expect(within(card).getByText("Charges of this version")).toBeInTheDocument();
  });

  it("reloads the revision history when the tariff is reviewed", async () => {
    const routes: Routes = { "/tariffs/mtn-send": { body: tariffDetail(tariff(), [tariffVersion()]) } };
    const client = createApiClient("http://localhost:8000/api/v1", stubFetch(routes));
    const { rerender } = render(<TariffCard tariff={tariff()} client={client} />);
    const card = await openTariff();
    expect(await within(card).findByText("Nobody has reviewed this version.")).toBeInTheDocument();
    const verified = tariff({ status: "VERIFIED", reviews: [VERIFIED] }, { usable: true, applied_version: 1 });
    routes["/tariffs/mtn-send"] = { body: tariffDetail(verified, [verified.latest]) };
    rerender(<TariffCard tariff={verified} client={client} />);
    expect(await within(card).findByText(/by Jane Reviewer/)).toBeInTheDocument();
    expect(within(card).queryByText("Nobody has reviewed this version.")).not.toBeInTheDocument();
  });

  it("distinguishes a missing database from an empty one", async () => {
    const empty = { tariffs: [] };
    const { unmount } = renderView({ "/cost-profiles": { body: costProfiles(empty) } });
    expect(await screen.findByText("No tariff imported yet")).toBeInTheDocument();
    unmount();
    renderView({ "/cost-profiles": { body: costProfiles({ ...empty, storage_configured: false }) } });
    expect(await screen.findByText("No database configured")).toBeInTheDocument();
  });

  it("shows an error with retry when tariffs cannot be read", async () => {
    renderView({
      "/cost-profiles": {
        status: 503,
        body: { error: { code: "SERVICE_UNAVAILABLE", message: "Tariff storage is unavailable.", request_id: "r-1" } },
      },
    });
    expect(await screen.findByText("Tariff storage is unavailable.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });
});

describe("Cost simulator", () => {
  const fill = (label: string, value: string) =>
    fireEvent.change(screen.getByLabelText(label), { target: { value } });

  it("rejects invalid amounts without calling the API", async () => {
    const spy = vi.fn();
    renderView({ "/cost-profiles": { body: costProfiles() } }, spy);
    await screen.findByText("Cost simulator");
    fill("Quantity (USDT)", "1e5");
    fill("Buy price (UGX)", "3700");
    fill("Sell price (UGX)", "0");
    fireEvent.click(screen.getByRole("button", { name: "Show costs" }));
    expect(screen.getByRole("alert")).toHaveTextContent("positive numbers");
    expect(spy.mock.calls.flat().filter((url) => url.includes("simulation"))).toEqual([]);
  });

  it("shows charges and what is missing, but no total and no profit", async () => {
    const query =
      "/simulation?buy_rail=MTNMobileMoney&sell_rail=MTNMobileMoney&quantity=200&buy_price=3700&sell_price=3760&buy_role=MAKER&sell_role=TAKER";
    renderView({ "/cost-profiles": { body: costProfiles() }, [query]: { body: simulation() } });
    await screen.findByText("Cost simulator");
    fill("Buy order as", "MAKER");
    fill("Quantity (USDT)", "200");
    fill("Buy price (UGX)", "3700");
    fill("Sell price (UGX)", "3760");
    fireEvent.click(screen.getByRole("button", { name: "Show costs" }));
    const table = await screen.findByRole("table", { name: "Steps of this route" });
    expect(within(table).getByText("4,200 UGX")).toBeInTheDocument();
    expect(within(table).getByText("unknown")).toBeInTheDocument();
    expect(screen.getByText("incomplete")).toBeInTheDocument();
    expect(screen.getByText("Tariff mtn-send is unverified.")).toBeInTheDocument();
    expect(screen.queryByText(/net profit \(/i)).not.toBeInTheDocument();
  });

  it("clears a result once an input changes", async () => {
    const query =
      "/simulation?buy_rail=MTNMobileMoney&sell_rail=MTNMobileMoney&quantity=200&buy_price=3700&sell_price=3760&buy_role=TAKER&sell_role=TAKER";
    renderView({ "/cost-profiles": { body: costProfiles() }, [query]: { body: simulation() } });
    await screen.findByText("Cost simulator");
    fill("Quantity (USDT)", "200");
    fill("Buy price (UGX)", "3700");
    fill("Sell price (UGX)", "3760");
    fireEvent.click(screen.getByRole("button", { name: "Show costs" }));
    await screen.findByRole("table", { name: "Steps of this route" });
    fill("Quantity (USDT)", "100");
    expect(screen.queryByRole("table", { name: "Steps of this route" })).not.toBeInTheDocument();
  });

  it("ignores a response to inputs edited while it was pending", async () => {
    const query =
      "/simulation?buy_rail=MTNMobileMoney&sell_rail=MTNMobileMoney&quantity=200&buy_price=3700&sell_price=3760&buy_role=TAKER&sell_role=TAKER";
    renderView({ "/cost-profiles": { body: costProfiles() }, [query]: { body: simulation() } });
    await screen.findByText("Cost simulator");
    fill("Quantity (USDT)", "200");
    fill("Buy price (UGX)", "3700");
    fill("Sell price (UGX)", "3760");
    fireEvent.click(screen.getByRole("button", { name: "Show costs" }));
    fill("Quantity (USDT)", "100"); // before the response arrives
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(screen.queryByRole("table", { name: "Steps of this route" })).not.toBeInTheDocument();
  });
});
