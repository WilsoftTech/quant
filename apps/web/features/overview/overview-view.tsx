"use client";

import { motion } from "framer-motion";
import { CheckCircle2, CircleDashed, FlaskConical, RefreshCw, ShieldCheck, XCircle } from "lucide-react";
import { useCallback } from "react";

import { Badge, DataModeBadge } from "@/components/ui/badge";
import { Panel, Stat } from "@/components/ui/panel";
import { scrollRegion } from "@/components/ui/scroll-region";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/states";
import { CapabilityStatusBadge } from "@/features/overview/capability-badge";
import { useSystemStatus } from "@/features/system/system-status";
import { useApiResource } from "@/hooks/use-api-resource";
import { apiClient, type ApiClient } from "@/lib/api/client";
import { formatDateTime, formatLatency, humanize } from "@/lib/format";
import type {
  CheckStatus,
  ProviderSummary,
  ReadinessReport,
  SupportedMarket,
} from "@/types/api";

interface OverviewData {
  readiness: ReadinessReport;
  providers: ProviderSummary[];
  markets: SupportedMarket[];
}

const REFRESH_MS = 30_000;

const fade = {
  hidden: { opacity: 0, y: 6 },
  show: (index: number) => ({ opacity: 1, y: 0, transition: { delay: index * 0.04 } }),
};

export function OverviewView({ client = apiClient }: { client?: ApiClient }) {
  const system = useSystemStatus();
  const loader = useCallback(
    async (signal: AbortSignal): Promise<OverviewData> => {
      const [readiness, providers, markets] = await Promise.all([
        client.readiness({ signal }),
        client.providers({ signal }),
        client.supportedMarkets({ signal }),
      ]);
      return { readiness, providers: providers.data, markets: markets.data };
    },
    [client],
  );
  const overview = useApiResource(loader, { intervalMs: REFRESH_MS });
  const refreshAll = () => {
    void overview.refresh();
    void system.refresh();
  };

  return (
    <div className="mx-auto max-w-7xl space-y-6">
      <section className="relative overflow-hidden rounded-lg border border-border bg-bg-elevated px-5 py-6">
        <div aria-hidden className="terminal-grid pointer-events-none absolute inset-0" />
        <div className="relative flex flex-wrap items-end justify-between gap-4">
          <div>
            <p className="font-mono text-[11px] uppercase tracking-[0.2em] text-accent">
              System overview
            </p>
            <h1 className="mt-1 font-display text-2xl font-semibold tracking-tight sm:text-3xl">
              Wilsoft Quant
            </h1>
            <p className="mt-1 text-sm text-fg-muted">
              Foundation status for the USDT/UGX P2P intelligence platform.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {system.data && <DataModeBadge mode={system.data.info.data_mode} />}
            {system.data && <Badge tone="info">{system.data.info.phase.replace("_", " ")}</Badge>}
            <button
              type="button"
              onClick={refreshAll}
              className="inline-flex items-center gap-1.5 rounded-md border border-border bg-surface px-3 py-1.5 text-xs font-medium text-fg transition-colors hover:bg-surface-hover"
            >
              <RefreshCw aria-hidden className="size-3.5" />
              Refresh
            </button>
          </div>
        </div>
      </section>

      {system.data?.info.data_mode === "MOCK" && (
        <div
          role="note"
          className="flex items-start gap-3 rounded-lg border border-warning/40 bg-warning-muted px-4 py-3"
        >
          <FlaskConical aria-hidden className="mt-0.5 size-4 shrink-0 text-warning" />
          <p className="text-sm text-fg">
            <strong className="font-semibold text-warning">Simulation mode.</strong>{" "}
            <span className="text-fg-muted">
              The active provider is the deterministic mock. Every market value shown is synthetic
              and must not be used for trading decisions.
            </span>
          </p>
        </div>
      )}

      <div className="grid gap-4 lg:grid-cols-3">
        <motion.div variants={fade} initial="hidden" animate="show" custom={0}>
          <Panel title="Application" description="Backend system information">
            {system.status === "loading" && <LoadingState rows={4} />}
            {system.status === "error" && !system.data && (
              <ErrorState error={system.error} onRetry={() => void system.refresh()} />
            )}
            {system.data && (
              <dl className="grid grid-cols-2 gap-4">
                <Stat label="Version" value={system.data.info.version} />
                <Stat label="Environment" value={system.data.info.environment} />
                <Stat label="Default pair" value={`${system.data.info.default_pair.asset}/${system.data.info.default_pair.fiat}`} />
                <Stat label="Timezone" value={system.data.info.timezone} />
              </dl>
            )}
          </Panel>
        </motion.div>

        <motion.div variants={fade} initial="hidden" animate="show" custom={1}>
          <Panel
            title="Readiness"
            description="Mandatory dependencies gate readiness; providers do not"
            actions={
              overview.data && (
                <Badge tone={overview.data.readiness.status === "ready" ? "positive" : "negative"} dot>
                  {overview.data.readiness.status.replace("_", " ")}
                </Badge>
              )
            }
          >
            {overview.status === "loading" && <LoadingState rows={3} />}
            {overview.status === "error" && !overview.data && (
              <ErrorState error={overview.error} onRetry={() => void overview.refresh()} />
            )}
            {overview.data && (
              <ul className="space-y-2.5">
                {overview.data.readiness.checks.map((check) => (
                  <li key={check.name} className="flex items-center justify-between gap-3 text-sm">
                    <span className="flex min-w-0 items-center gap-2">
                      <CheckIcon status={check.status} />
                      <span className="truncate font-mono text-xs text-fg">{check.name}</span>
                      {check.mandatory && (
                        <span className="text-[10px] uppercase tracking-wider text-fg-subtle">required</span>
                      )}
                    </span>
                    <span className="text-xs text-fg-muted">{humanize(check.status)}</span>
                  </li>
                ))}
              </ul>
            )}
          </Panel>
        </motion.div>

        <motion.div variants={fade} initial="hidden" animate="show" custom={2}>
          <Panel title="Active provider" description="Probed at most once per cache window">
            {system.status === "loading" && <LoadingState rows={4} />}
            {system.status === "error" && !system.data && (
              <ErrorState error={system.error} onRetry={() => void system.refresh()} />
            )}
            {system.data && (
              <dl className="grid grid-cols-2 gap-4">
                <Stat label="Provider" value={system.data.info.active_provider} />
                <Stat label="Health" value={system.data.providerHealth.status} />
                <Stat label="Latency" value={formatLatency(system.data.providerHealth.latency_ms)} />
                <Stat
                  label="Checked"
                  value={formatDateTime(system.data.providerHealth.checked_at)}
                  hint={system.data.providerHealth.cached ? "cached result" : "fresh probe"}
                />
              </dl>
            )}
          </Panel>
        </motion.div>
      </div>

      <div className="grid gap-4 xl:grid-cols-5">
        <motion.div className="min-w-0 xl:col-span-3" variants={fade} initial="hidden" animate="show" custom={3}>
          <Panel title="Market-data providers" description="Capability classification from the feasibility study">
            {overview.status === "loading" && <LoadingState rows={5} />}
            {overview.status === "error" && !overview.data && (
              <ErrorState error={overview.error} onRetry={() => void overview.refresh()} />
            )}
            {overview.data && <ProviderTable providers={overview.data.providers} />}
          </Panel>
        </motion.div>

        <motion.div className="min-w-0 space-y-4 xl:col-span-2" variants={fade} initial="hidden" animate="show" custom={4}>
          <Panel title="Supported markets" description="Availability at the active provider">
            {overview.status === "loading" && <LoadingState rows={3} />}
            {overview.status === "error" && !overview.data && (
              <ErrorState error={overview.error} onRetry={() => void overview.refresh()} />
            )}
            {overview.data && <MarketList markets={overview.data.markets} />}
          </Panel>
          <SafetyPanel />
        </motion.div>
      </div>

      <p className="text-right text-[11px] text-fg-subtle">
        Last updated {formatDateTime(overview.updatedAt ?? null)}
        {overview.status === "error" && overview.data && (
          <span className="text-warning"> · refresh failed, showing previous result</span>
        )}
      </p>
    </div>
  );
}

function CheckIcon({ status }: { status: CheckStatus }) {
  if (status === "ok") return <CheckCircle2 aria-hidden className="size-4 shrink-0 text-positive" />;
  if (status === "failed") return <XCircle aria-hidden className="size-4 shrink-0 text-negative" />;
  return <CircleDashed aria-hidden className="size-4 shrink-0 text-fg-subtle" />;
}

function ProviderTable({ providers }: { providers: ProviderSummary[] }) {
  if (providers.length === 0) return <EmptyState title="No providers registered" />;
  return (
    <div className="space-y-5">
      {providers.map((provider) => (
        <div key={provider.id}>
          <div className="mb-2 flex flex-wrap items-center gap-2">
            <h3 className="font-display text-sm font-semibold">{provider.display_name}</h3>
            <DataModeBadge mode={provider.data_mode} />
            {provider.active && <Badge tone="accent">Active</Badge>}
            {!provider.enabled && <Badge>Disabled</Badge>}
          </div>
          <div {...scrollRegion(`Capabilities of ${provider.display_name}`)}>
            <table className="w-full min-w-[28rem] text-left text-xs">
              <caption className="sr-only">Capabilities of {provider.display_name}</caption>
              <thead>
                <tr className="border-b border-border text-[10.5px] uppercase tracking-wider text-fg-subtle">
                  <th scope="col" className="py-1.5 pr-3 font-medium">Capability</th>
                  <th scope="col" className="py-1.5 pr-3 font-medium">Status</th>
                  <th scope="col" className="py-1.5 font-medium">Implemented</th>
                </tr>
              </thead>
              <tbody>
                {provider.capabilities.map((cap) => (
                  <tr key={cap.capability} className="border-b border-border/50 last:border-0">
                    <td className="py-1.5 pr-3 font-mono text-fg" title={cap.notes ?? undefined}>
                      {humanize(cap.capability)}
                    </td>
                    <td className="py-1.5 pr-3">
                      <CapabilityStatusBadge status={cap.status} />
                    </td>
                    <td className="py-1.5 text-fg-muted">{cap.implemented ? "Yes" : "No"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ))}
    </div>
  );
}

export function MarketList({ markets }: { markets: SupportedMarket[] }) {
  if (markets.length === 0) {
    return <EmptyState title="No markets configured">Set DEFAULT_ASSET and DEFAULT_FIAT on the API.</EmptyState>;
  }
  return (
    <ul className="space-y-4">
      {markets.map((market) => (
        <li key={`${market.provider_id}-${market.symbol}`} className="space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="figure text-base font-semibold">{market.symbol}</span>
            <div className="flex items-center gap-2">
              <DataModeBadge mode={market.data_mode} />
              <Badge tone={market.availability === "AVAILABLE" ? "positive" : "negative"} dot>
                {market.availability.toLowerCase()}
              </Badge>
            </div>
          </div>
          {market.error && (
            <p className="text-xs text-negative">
              {market.error.message} <span className="figure text-fg-subtle">({market.error.code})</span>
            </p>
          )}
          {market.note && <p className="text-xs text-fg-muted">{market.note}</p>}
          <div>
            <p className="mb-1.5 text-[10.5px] uppercase tracking-wider text-fg-subtle">
              Payment methods ({market.payment_methods.length})
            </p>
            {market.payment_methods.length > 0 ? (
              <ul className="flex flex-wrap gap-1.5">
                {market.payment_methods.map((method) => (
                  <li key={method.identifier}>
                    <Badge>{method.name}</Badge>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="text-xs text-fg-muted">None available.</p>
            )}
          </div>
          <p className="text-[11px] text-fg-subtle">
            Freshness <span className="figure text-fg-muted">{market.freshness.state}</span>
            {market.freshness.observed_at && <> · observed {formatDateTime(market.freshness.observed_at)}</>}
          </p>
        </li>
      ))}
    </ul>
  );
}

function SafetyPanel() {
  const system = useSystemStatus();
  const safety = system.data?.info.safety;
  return (
    <Panel title="Safety posture" description="Enforced by the backend; not configurable">
      {!safety ? (
        <LoadingState rows={2} />
      ) : (
        <ul className="space-y-2 text-sm">
          {[
            ["Read-only mode", safety.read_only],
            ["Live trading", safety.live_trading_enabled],
            ["Withdrawals", safety.withdrawals_enabled],
            ["Payment automation", safety.payment_automation_enabled],
          ].map(([label, value]) => (
            <li key={String(label)} className="flex items-center justify-between">
              <span className="flex items-center gap-2 text-fg-muted">
                <ShieldCheck aria-hidden className="size-4 text-accent" />
                {label}
              </span>
              <span className="figure text-xs">{value ? "ON" : "OFF"}</span>
            </li>
          ))}
          <li className="flex items-center justify-between border-t border-border pt-2">
            <span className="text-fg-muted">Financial mutation endpoints</span>
            <span className="figure text-xs">{safety.financial_mutation_endpoints}</span>
          </li>
        </ul>
      )}
    </Panel>
  );
}
