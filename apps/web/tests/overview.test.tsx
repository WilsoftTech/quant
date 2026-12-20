import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { OverviewView } from "@/features/overview/overview-view";
import { PlannedFeature } from "@/features/planned/planned-feature";
import { SystemStatusProvider } from "@/features/system/system-status";
import { createApiClient } from "@/lib/api/client";

import { markets, providerHealth, providers, readiness, stubFetch, systemInfo } from "./fixtures";

function renderOverview(mode: "LIVE" | "MOCK", extra: Record<string, { status?: number; body: unknown }> = {}) {
  const provider = mode === "MOCK" ? "mock" : "binance";
  const fetchImpl = stubFetch({
    "/system/info": { body: systemInfo({ data_mode: mode, active_provider: provider }) },
    [`/providers/${provider}/health`]: { body: providerHealth({ provider_id: provider, data_mode: mode }) },
    "/ready": { body: readiness },
    "/providers": { body: providers },
    "/markets/supported": { body: markets(mode) },
    ...extra,
  });
  const client = createApiClient("http://localhost:8000/api/v1", fetchImpl);
  return render(
    <SystemStatusProvider client={client}>
      <OverviewView client={client} />
    </SystemStatusProvider>,
  );
}

describe("Overview", () => {
  it("renders backend health, providers and markets", async () => {
    renderOverview("MOCK");
    expect(await screen.findByText("configuration")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Binance P2P" })).toBeInTheDocument();
    expect(screen.getAllByText("USDT/UGX")[0]).toBeInTheDocument();
    expect(screen.getByText("Verified live")).toBeInTheDocument();
  });

  it("shows a simulation banner in mock mode", async () => {
    renderOverview("MOCK");
    expect(await screen.findByRole("note")).toHaveTextContent(/Simulation mode/);
  });

  it("shows no simulation banner in live mode", async () => {
    renderOverview("LIVE");
    expect(await screen.findAllByText("Live data")).not.toHaveLength(0);
    expect(screen.queryByRole("note")).not.toBeInTheDocument();
  });

  it("shows an error state when the backend is unreachable", async () => {
    const client = createApiClient("http://localhost:8000/api/v1", stubFetch({}));
    render(
      <SystemStatusProvider client={client}>
        <OverviewView client={client} />
      </SystemStatusProvider>,
    );
    const alerts = await screen.findAllByRole("alert");
    expect(alerts[0]).toHaveTextContent(/could not be reached/);
  });
});

describe("Planned feature pages", () => {
  it("states the phase and shows no data", () => {
    render(<PlannedFeature href="/opportunities" />);
    expect(screen.getByRole("heading", { name: "Opportunities" })).toBeInTheDocument();
    expect(screen.getByText(/Planned · Phase 03/)).toBeInTheDocument();
    expect(screen.getByText("Not available yet")).toBeInTheDocument();
  });
});
