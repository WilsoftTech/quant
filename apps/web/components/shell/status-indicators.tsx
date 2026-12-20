"use client";

import { Badge, DataModeBadge, type Tone } from "@/components/ui/badge";
import { useSystemStatus } from "@/features/system/system-status";
import type { HealthStatus } from "@/types/api";

const HEALTH_TONE: Record<HealthStatus, Tone> = {
  HEALTHY: "positive",
  DEGRADED: "warning",
  UNAVAILABLE: "negative",
  DISABLED: "neutral",
  UNKNOWN: "neutral",
};

export function EnvironmentBadge() {
  const status = useSystemStatus();
  if (!status.data) {
    return status.status === "error" ? <Badge tone="negative">API offline</Badge> : null;
  }
  const env = status.data.info.environment;
  return (
    <Badge tone={env === "production" ? "info" : "neutral"} title="Backend environment">
      {env}
    </Badge>
  );
}

export function ProviderStatusBadge() {
  const status = useSystemStatus();
  if (status.status === "loading") {
    return (
      <Badge tone="neutral" dot>
        Checking…
      </Badge>
    );
  }
  if (!status.data) {
    return (
      <Badge tone="negative" dot title={status.error?.message}>
        Backend unreachable
      </Badge>
    );
  }
  const { info, providerHealth } = status.data;
  return (
    <div className="flex items-center gap-2">
      <DataModeBadge mode={info.data_mode} />
      <Badge
        tone={HEALTH_TONE[providerHealth.status]}
        dot
        title={providerHealth.message ?? `Provider ${info.active_provider}`}
      >
        <span className="sr-only">Provider </span>
        {info.active_provider} · {providerHealth.status.toLowerCase()}
      </Badge>
    </div>
  );
}
