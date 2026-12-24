"use client";

import { ChevronRight, ReceiptText, Settings } from "lucide-react";
import Link from "next/link";

import { Badge } from "@/components/ui/badge";
import { Panel, Stat } from "@/components/ui/panel";
import { ErrorState, LoadingState } from "@/components/ui/states";
import { useSystemStatus } from "@/features/system/system-status";
import { publicConfig } from "@/lib/config";
import { humanize } from "@/lib/format";

export function SettingsView() {
  const system = useSystemStatus();
  return (
    <div className="mx-auto max-w-4xl space-y-6">
      <header className="flex flex-wrap items-center gap-3">
        <Settings aria-hidden className="size-6 text-fg-subtle" />
        <h1 className="font-display text-2xl font-semibold tracking-tight">Settings</h1>
        <Badge>Read-only</Badge>
      </header>
      <p className="text-sm text-fg-muted">
        Configuration is managed through environment variables on the server. Secrets are never
        sent to the browser, so they cannot be displayed or edited here.
      </p>

      <Link
        href="/settings/cost-profiles"
        className="flex items-center gap-4 rounded-lg border border-border bg-bg-elevated p-4 transition-colors hover:border-border-strong hover:bg-surface"
      >
        <ReceiptText aria-hidden className="size-5 shrink-0 text-accent" />
        <span className="min-w-0 flex-1">
          <span className="block font-display text-sm font-semibold text-fg">Cost profiles</span>
          <span className="block text-xs text-fg-muted">
            Tariffs with their evidence and review status, your settlement routes, and a cost
            simulator. Net profit stays blocked until these are verified.
          </span>
        </span>
        <ChevronRight aria-hidden className="size-4 shrink-0 text-fg-subtle" />
      </Link>

      <Panel title="Frontend" description="Public build-time configuration">
        <dl className="grid gap-4 sm:grid-cols-3">
          <Stat label="API base URL" value={publicConfig.apiBaseUrl} />
          <Stat label="Default asset" value={publicConfig.defaultAsset} />
          <Stat label="Default fiat" value={publicConfig.defaultFiat} />
        </dl>
      </Panel>

      <Panel title="Backend" description="Reported by GET /api/v1/system/info">
        {system.status === "loading" && <LoadingState rows={4} />}
        {system.status === "error" && !system.data && (
          <ErrorState error={system.error} onRetry={() => void system.refresh()} />
        )}
        {system.data && (
          <div className="space-y-6">
            <dl className="grid gap-4 sm:grid-cols-3">
              <Stat label="Environment" value={system.data.info.environment} />
              <Stat label="Data mode" value={system.data.info.data_mode} />
              <Stat label="Active provider" value={system.data.info.active_provider} />
              <Stat label="Authentication" value={humanize(system.data.info.authentication)} />
              <Stat label="API docs" value={system.data.info.docs_enabled ? "Enabled" : "Disabled"} />
              <Stat label="Phase" value={system.data.info.phase} />
            </dl>
            <div>
              <h3 className="mb-2 text-[11px] font-medium uppercase tracking-wider text-fg-subtle">
                Integrations
              </h3>
              <ul className="flex flex-wrap gap-2">
                {system.data.info.integrations.map((integration) => (
                  <li key={integration.name}>
                    <Badge
                      tone={integration.status === "active" ? "positive" : "neutral"}
                      title={
                        integration.status !== "reserved_inactive"
                          ? `Delivered in ${integration.planned_phase}`
                          : integration.planned_phase.startsWith("PHASE_")
                            ? `Planned for ${integration.planned_phase}`
                            : "Not scheduled in any phase yet"
                      }
                    >
                      {humanize(integration.name)} ·{" "}
                      {integration.status !== "reserved_inactive"
                        ? humanize(integration.status)
                        : integration.planned_phase.startsWith("PHASE_")
                          ? integration.planned_phase.replace("_", " ")
                          : humanize(integration.planned_phase)}
                    </Badge>
                  </li>
                ))}
              </ul>
            </div>
          </div>
        )}
      </Panel>
    </div>
  );
}
