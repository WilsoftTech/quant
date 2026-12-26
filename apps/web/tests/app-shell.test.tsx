import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";

import { AppShell, SIDEBAR_STORAGE_KEY } from "@/components/shell/app-shell";
import { NAV_ITEMS } from "@/components/shell/nav-items";
import { SystemStatusProvider } from "@/features/system/system-status";
import { createApiClient } from "@/lib/api/client";

import { providerHealth, stubFetch, systemInfo } from "./fixtures";

vi.mock("next/navigation", () => ({ usePathname: () => "/" }));
vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

function renderShell(fetchImpl = stubFetch({
  "/system/info": { body: systemInfo() },
  "/providers/mock/health": { body: providerHealth() },
})) {
  const client = createApiClient("http://localhost:8000/api/v1", fetchImpl);
  return render(
    <SystemStatusProvider client={client}>
      <AppShell>
        <p>page content</p>
      </AppShell>
    </SystemStatusProvider>,
  );
}

describe("AppShell", () => {
  it("renders every navigation entry and marks planned sections", () => {
    renderShell();
    const nav = screen.getAllByRole("navigation", { name: "Main navigation" })[0];
    for (const item of NAV_ITEMS) {
      expect(within(nav).getByRole("link", { name: new RegExp(item.label) })).toHaveAttribute("href", item.href);
    }
    expect(within(nav).queryAllByText("Planned")).toHaveLength(
      NAV_ITEMS.filter((item) => item.availability === "planned").length,
    );
    expect(within(nav).getByRole("link", { name: /Overview/ })).toHaveAttribute("aria-current", "page");
  });

  it("collapses the desktop sidebar and persists the preference", async () => {
    const user = userEvent.setup();
    renderShell();
    const toggle = screen.getByRole("button", { name: "Collapse sidebar" });
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    await user.click(toggle);
    expect(screen.getByRole("button", { name: "Expand sidebar" })).toHaveAttribute("aria-expanded", "false");
    expect(window.localStorage.getItem(SIDEBAR_STORAGE_KEY)).toBe("1");
  });

  it("opens and closes the mobile navigation drawer with the keyboard", async () => {
    const user = userEvent.setup();
    renderShell();
    const open = screen.getByRole("button", { name: "Open navigation menu" });
    await user.click(open);
    const dialog = await screen.findByRole("dialog", { name: "Navigation" });
    expect(dialog).toHaveAttribute("aria-modal", "true");
    expect(within(dialog).getByRole("link", { name: /Settings/ })).toBeInTheDocument();
    await user.keyboard("{Escape}");
    await vi.waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("labels mock mode as simulation data and shows provider status", async () => {
    renderShell();
    expect(await screen.findByText("Simulation data")).toBeInTheDocument();
    expect(screen.getByText(/mock · healthy/)).toBeInTheDocument();
    expect(screen.getAllByText("development")[0]).toBeInTheDocument();
  });

  it("labels live mode without the simulation warning", async () => {
    renderShell(
      stubFetch({
        "/system/info": { body: systemInfo({ data_mode: "LIVE", active_provider: "binance" }) },
        "/providers/binance/health": {
          body: providerHealth({ provider_id: "binance", data_mode: "LIVE", status: "UNAVAILABLE" }),
        },
      }),
    );
    expect(await screen.findByText("Live data")).toBeInTheDocument();
    expect(screen.getByText(/binance · unavailable/)).toBeInTheDocument();
    expect(screen.queryByText("Simulation data")).not.toBeInTheDocument();
  });

  it("shows when the backend is unreachable", async () => {
    renderShell(stubFetch({}));
    expect(await screen.findByText("Backend unreachable")).toBeInTheDocument();
  });

  it("provides a skip link to the main content", () => {
    renderShell();
    expect(screen.getByRole("link", { name: "Skip to content" })).toHaveAttribute("href", "#main-content");
    expect(screen.getByRole("main")).toHaveAttribute("id", "main-content");
  });
});
