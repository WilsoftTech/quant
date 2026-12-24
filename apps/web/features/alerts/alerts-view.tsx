"use client";

import { Bell, BellOff } from "lucide-react";
import { useCallback, useState } from "react";

import { Badge, type Tone } from "@/components/ui/badge";
import { Panel, Stat } from "@/components/ui/panel";
import { scrollRegion } from "@/components/ui/scroll-region";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/states";
import { useApiResource } from "@/hooks/use-api-resource";
import { apiClient, type ApiClient } from "@/lib/api/client";
import { formatDateTime, formatDecimal, formatRatioAsPercent, humanize } from "@/lib/format";
import type { AlertView, DeliveryStatus, DeliveryView, NotificationStatus } from "@/types/api";

const REFRESH_MS = 30_000;

type Filter = DeliveryStatus | "ALL";

const FILTERS: { value: Filter; label: string }[] = [
  { value: "ALL", label: "All decisions" },
  { value: "SENT", label: "Sent" },
  { value: "SUPPRESSED", label: "Suppressed" },
  { value: "FAILED", label: "Failed" },
];

export const STATUS_TONE: Record<DeliveryStatus, Tone> = {
  SENT: "positive",
  SUPPRESSED: "neutral",
  FAILED: "negative",
};

interface Data {
  status: NotificationStatus;
  deliveries: DeliveryView[];
  /** Null when provider alerts cannot be read (they are stored, so they need the database). */
  alerts: AlertView[] | null;
}

/** "22:00:00" → "22:00". */
function clock(value: string | null): string {
  return value ? value.slice(0, 5) : "—";
}

export function AlertsView({ client = apiClient }: { client?: ApiClient }) {
  const [filter, setFilter] = useState<Filter>("ALL");
  const loader = useCallback(
    async (signal: AbortSignal): Promise<Data> => {
      const [status, deliveries, alerts] = await Promise.all([
        client.notificationStatus({ signal }),
        client.deliveries(filter, { signal }),
        client.alerts("all", { signal }).catch((error: unknown) => {
          if (signal.aborted) throw error;
          return null;
        }),
      ]);
      return { status: status.data, deliveries: deliveries.data, alerts: alerts?.data ?? null };
    },
    [client, filter],
  );
  const resource = useApiResource(loader, { intervalMs: REFRESH_MS });
  const status = resource.data?.status;

  return (
    <div className="mx-auto max-w-7xl space-y-6">
      <header className="flex flex-wrap items-center gap-3">
        <Bell aria-hidden className="size-6 text-accent" />
        <h1 className="font-display text-2xl font-semibold tracking-tight">Alerts</h1>
        {status && (
          <Badge tone={status.enabled ? "positive" : "neutral"} dot>
            {status.enabled ? "Telegram on" : "Telegram off"}
          </Badge>
        )}
        {status?.quiet_now && <Badge tone="info">Quiet hours</Badge>}
      </header>
      <p className="text-sm text-fg-muted">
        Messages to one Telegram chat, outbound only: nothing in Telegram can trigger an action
        here. An opportunity is announced only when its net profit passed the profitability gate,
        so no opportunity alert goes out until every cost on its route is verified. Provider and
        data-quality alerts go out as they open and resolve.
      </p>

      {resource.status === "loading" && <LoadingState rows={5} />}
      {resource.status === "error" && !resource.data && (
        <ErrorState error={resource.error} onRetry={() => void resource.refresh()} />
      )}

      {status && !status.enabled && (
        <Panel>
          <EmptyState title="Telegram alerts are off" icon={<BellOff aria-hidden className="size-6" />}>
            Set <code className="figure">TELEGRAM_ALERTS_ENABLED=true</code> with{" "}
            <code className="figure">TELEGRAM_BOT_TOKEN</code> and{" "}
            <code className="figure">TELEGRAM_CHAT_ID</code> on the API.{" "}
            {status.credentials_configured
              ? "A token and chat id are already configured."
              : "No token or chat id is configured."}
          </EmptyState>
        </Panel>
      )}

      {resource.data && status && (
        <>
          <div className="grid gap-4 lg:grid-cols-2">
            <RulesPanel status={status} />
            <DeliveryPanel status={status} />
          </div>
          <Panel
            title="Recent decisions"
            description="Every message sent, suppressed (and why) or failed (and why)"
            actions={
              <label className="flex items-center gap-2 text-xs text-fg-muted">
                Show
                <select
                  className="rounded-sm border border-border bg-surface px-2 py-1 text-xs text-fg"
                  value={filter}
                  onChange={(event) => setFilter(event.target.value as Filter)}
                >
                  {FILTERS.map((f) => (
                    <option key={f.value} value={f.value}>
                      {f.label}
                    </option>
                  ))}
                </select>
              </label>
            }
          >
            <DeliveryTable deliveries={resource.data.deliveries} />
          </Panel>
          <Panel title="Provider alerts" description="Opened and resolved, newest first">
            <ProviderAlerts alerts={resource.data.alerts} />
          </Panel>
          <p className="text-right text-[11px] text-fg-subtle">
            Last updated {formatDateTime(resource.updatedAt)}
            {resource.status === "error" && (
              <span className="text-warning"> · refresh failed, showing previous result</span>
            )}
          </p>
        </>
      )}
    </div>
  );
}

function RulesPanel({ status }: { status: NotificationStatus }) {
  const rules = status.rules;
  const quiet =
    rules.quiet_hours_start && rules.quiet_hours_end
      ? `${clock(rules.quiet_hours_start)} to ${clock(rules.quiet_hours_end)}`
      : "None";
  return (
    <Panel title="Rules in effect" description={`Set in the API configuration · ${rules.timezone}`}>
      <dl className="grid grid-cols-2 gap-4 sm:grid-cols-3">
        <Stat label="Opportunities" value={rules.opportunity_alerts ? "On" : "Off"} />
        <Stat label="Provider alerts" value={rules.provider_alerts ? "On" : "Off"} />
        <Stat
          label="Announced when"
          value={humanize(rules.trigger_state)}
          hint={rules.trigger_state === "ACTIVE" ? "Confirmed by a second evaluation" : undefined}
        />
        <Stat label="Min net return" value={formatRatioAsPercent(rules.min_net_return_ratio, 2)} />
        <Stat label="Min net profit" value={`${formatDecimal(rules.min_net_profit)} UGX`} />
        <Stat label="Min size" value={`${formatDecimal(rules.min_size)} UGX`} />
        <Stat label="Min merchant score" value={formatDecimal(rules.min_merchant_score)} />
        <Stat label="Rails" value={rules.rails.length ? rules.rails.join(", ") : "All"} />
        <Stat label="Quiet hours" value={quiet} />
      </dl>
      {rules.requires_verified_net_profit && (
        <p className="mt-4 text-xs text-fg-muted">
          Only net-profitable opportunities whose costs are verified can be announced. Gross-only
          ones are recorded as suppressed (<code className="figure">NOT_NET_PROFITABLE</code>).
        </p>
      )}
    </Panel>
  );
}

function DeliveryPanel({ status }: { status: NotificationStatus }) {
  const limits = status.limits;
  return (
    <Panel
      title="Delivery"
      description={`Since this API process started · audit log kept ${status.retention_days} days`}
    >
      <dl className="grid grid-cols-2 gap-4 sm:grid-cols-3">
        <Stat label="Sent" value={status.sent_total} />
        <Stat label="Suppressed" value={status.suppressed_total} />
        <Stat label="Failed" value={status.failed_total} />
        <Stat
          label="Last hour"
          value={`${status.sent_last_hour} / ${limits.max_per_hour}`}
          hint="Hourly cap; outages and the digest are exempt"
        />
        <Stat label="Queued" value={status.queue_depth} />
        <Stat label="Last sent" value={formatDateTime(status.last_sent_at)} />
        <Stat
          label="Last failure"
          value={status.last_failure_code ? humanize(status.last_failure_code) : "None"}
          hint={status.last_failure_at ? formatDateTime(status.last_failure_at) : undefined}
        />
        <Stat
          label="Spacing"
          value={`${limits.min_interval_seconds} s, ${limits.max_per_minute}/min`}
          hint={`Up to ${limits.max_attempts} attempts on retryable errors`}
        />
        <Stat
          label="Daily digest"
          value={status.digest_enabled ? `${String(status.digest_hour).padStart(2, "0")}:00` : "Off"}
        />
      </dl>
      {status.last_flush_failed && (
        <p role="status" className="mt-4 text-xs text-warning">
          The audit log could not be written; {status.pending_writes} decisions are kept in memory
          and retried.
        </p>
      )}
    </Panel>
  );
}

function DeliveryTable({ deliveries }: { deliveries: DeliveryView[] }) {
  if (deliveries.length === 0) {
    return <EmptyState title="No decisions yet">Nothing has been sent or suppressed.</EmptyState>;
  }
  return (
    <div {...scrollRegion("Alert decisions")}>
      <table className="w-full min-w-[44rem] text-left text-xs">
        <caption className="sr-only">Alert decisions, newest first</caption>
        <thead>
          <tr className="border-b border-border text-[10.5px] uppercase tracking-wider text-fg-subtle">
            <th scope="col" className="py-1.5 pr-2 font-medium">Time</th>
            <th scope="col" className="py-1.5 pr-2 font-medium">Kind</th>
            <th scope="col" className="py-1.5 pr-2 font-medium">Subject</th>
            <th scope="col" className="py-1.5 pr-2 font-medium">Outcome</th>
            <th scope="col" className="py-1.5 pr-2 font-medium">Reason</th>
            <th scope="col" className="py-1.5 pr-2 text-right font-medium">Attempts</th>
          </tr>
        </thead>
        <tbody>
          {deliveries.map((d) => (
            <tr key={`${d.kind}-${d.subject}-${d.decided_at}`} className="border-b border-border/60">
              <td className="figure py-1.5 pr-2 whitespace-nowrap">{formatDateTime(d.decided_at)}</td>
              <td className="py-1.5 pr-2">{humanize(d.kind)}</td>
              <td className="py-1.5 pr-2">
                {d.data_mode === "MOCK" && (
                  <Badge tone="warning" className="mr-1.5">
                    Sim
                  </Badge>
                )}
                {d.title}
              </td>
              <td className="py-1.5 pr-2">
                <Badge tone={STATUS_TONE[d.status]}>{humanize(d.status)}</Badge>
              </td>
              <td className="figure py-1.5 pr-2">
                {d.reason ? humanize(d.reason) : "—"}
                {d.http_status !== null && <span className="text-fg-subtle"> · HTTP {d.http_status}</span>}
              </td>
              <td className="figure py-1.5 pr-2 text-right">{d.attempts}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function ProviderAlerts({ alerts }: { alerts: AlertView[] | null }) {
  if (alerts === null) {
    return (
      <p role="status" className="text-xs text-fg-muted">
        Provider alerts could not be loaded. They are read from the database.
      </p>
    );
  }
  if (alerts.length === 0) {
    return <EmptyState title="No provider alerts">No outage, rate limit or stale data recorded.</EmptyState>;
  }
  return (
    <ul className="space-y-2">
      {alerts.map((a) => (
        <li
          key={`${a.provider_id}-${a.alert_type}-${a.opened_at}`}
          className="flex flex-wrap items-baseline gap-2 text-xs"
        >
          <Badge tone={a.severity === "CRITICAL" ? "negative" : "warning"}>{humanize(a.severity)}</Badge>
          <span className="font-medium text-fg">{humanize(a.alert_type)}</span>
          <span className="text-fg-muted">{a.provider_id}</span>
          <span className="figure text-fg-subtle">
            {formatDateTime(a.opened_at)}
            {a.resolved_at ? ` → resolved ${formatDateTime(a.resolved_at)}` : " · open"}
          </span>
        </li>
      ))}
    </ul>
  );
}
