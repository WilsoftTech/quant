"use client";

import { Settings } from "lucide-react";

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
                Reserved integrations
              </h3>
              <ul className="flex flex-wrap gap-2">
                {system.data.info.integrations.map((integration) => (
                  <li key={integration.name}>
                    <Badge title={`Planned for ${integration.planned_phase}`}>
                      {humanize(integration.name)} · {integration.planned_phase.replace("_", " ")}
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
