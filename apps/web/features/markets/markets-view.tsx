"use client";

import { Activity, AlertTriangle, FlaskConical, PauseCircle } from "lucide-react";
import { useCallback, useMemo, useState } from "react";

import { Badge, DataModeBadge, FreshnessBadge, type Tone } from "@/components/ui/badge";
import { Panel, Stat } from "@/components/ui/panel";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/states";
import { MarketList } from "@/features/overview/overview-view";
import { useApiResource } from "@/hooks/use-api-resource";
import { apiClient, type ApiClient } from "@/lib/api/client";
import { formatDateTime, formatDecimal, formatRatioAsPercent, humanize } from "@/lib/format";
import type {
  AdvertisementView,
  AlertView,
  CycleOutcome,
  IngestionStatus,
  LatestSnapshot,
  TradeDirection,
} from "@/types/api";

/** The feed is served from API memory, so polling it is cheap and never hits the provider. */
const FEED_REFRESH_MS = 15_000;
const MARKETS_REFRESH_MS = 60_000;
const COLLAPSED_ROWS = 5;

interface FeedData {
  status: IngestionStatus;
  snapshots: LatestSnapshot[];
}

const OUTCOME_TONE: Record<CycleOutcome, Tone> = {
  SUCCESS: "positive",
  PARTIAL: "warning",
  FAILED: "negative",
};

const DIRECTIONS: { direction: TradeDirection; title: string; hint: string }[] = [
  { direction: "USER_BUYS_ASSET", title: "Buy", hint: "You pay fiat · best = lowest price" },
  { direction: "USER_SELLS_ASSET", title: "Sell", hint: "You receive fiat · best = highest price" },
];

export function MarketsView({ client = apiClient }: { client?: ApiClient }) {
  const feedLoader = useCallback(
    async (signal: AbortSignal): Promise<FeedData> => {
      const [status, snapshots] = await Promise.all([
        client.ingestionStatus({ signal }),
        client.latestSnapshots({ signal }),
      ]);
      return { status: status.data, snapshots: snapshots.data };
    },
    [client],
  );
  const marketsLoader = useCallback(
    async (signal: AbortSignal) => (await client.supportedMarkets({ signal })).data,
    [client],
  );
  const feed = useApiResource(feedLoader, { intervalMs: FEED_REFRESH_MS });
  const markets = useApiResource(marketsLoader, { intervalMs: MARKETS_REFRESH_MS });

  const methodNames = useMemo(() => {
    const names = new Map<string, string>();
    for (const market of markets.data ?? []) {
      for (const method of market.payment_methods) names.set(method.identifier, method.name);
    }
    return names;
  }, [markets.data]);

  const status = feed.data?.status;

  return (
    <div className="mx-auto max-w-7xl space-y-6">
      <header className="flex flex-wrap items-center gap-3">
        <Activity aria-hidden className="size-6 text-accent" />
        <h1 className="font-display text-2xl font-semibold tracking-tight">P2P Markets</h1>
        {status && <DataModeBadge mode={status.data_mode} />}
        {status && (
          <Badge tone={status.running ? "accent" : "neutral"} dot>
            {status.running ? "Ingestion running" : "Ingestion off"}
          </Badge>
        )}
      </header>

      {status?.data_mode === "MOCK" && (
        <div
          role="note"
          className="flex items-start gap-3 rounded-lg border border-warning/40 bg-warning-muted px-4 py-3"
        >
          <FlaskConical aria-hidden className="mt-0.5 size-4 shrink-0 text-warning" />
          <p className="text-sm text-fg-muted">
            <strong className="font-semibold text-warning">Simulation mode.</strong> Every price on
            this page is synthetic and must not be used for trading decisions.
          </p>
        </div>
      )}

      <div className="grid gap-4 lg:grid-cols-5">
        <Panel
          className="lg:col-span-3"
          title="Ingestion"
          description="Scheduler state, freshness and provider alerts"
          actions={
            status?.last_cycle_outcome && (
              <Badge tone={OUTCOME_TONE[status.last_cycle_outcome]} dot>
                Last cycle {status.last_cycle_outcome.toLowerCase()}
              </Badge>
            )
          }
        >
          {feed.status === "loading" && <LoadingState rows={4} />}
          {feed.status === "error" && !feed.data && (
            <ErrorState error={feed.error} onRetry={() => void feed.refresh()} />
          )}
          {status && <IngestionPanel status={status} />}
        </Panel>
        <Panel
          className="lg:col-span-2"
          title="Configured markets"
          description="Payment methods reported by the active provider"
        >
          {markets.status === "loading" && <LoadingState rows={4} />}
          {markets.status === "error" && !markets.data && (
            <ErrorState error={markets.error} onRetry={() => void markets.refresh()} />
          )}
          {markets.data && <MarketList markets={markets.data} />}
        </Panel>
      </div>

      {feed.data && feed.data.status.enabled && (
        <AdvertisementFeed snapshots={feed.data.snapshots} methodNames={methodNames} />
      )}

      <p className="text-right text-[11px] text-fg-subtle">
        Last updated {formatDateTime(feed.updatedAt ?? null)}
        {feed.status === "error" && feed.data && (
          <span className="text-warning"> · refresh failed, showing previous result</span>
        )}
      </p>
    </div>
  );
}

function IngestionPanel({ status }: { status: IngestionStatus }) {
  if (!status.enabled) {
    return (
      <EmptyState title="Ingestion is off" icon={<PauseCircle aria-hidden className="size-6" />}>
        Live advertisement polling is disabled by default because it keeps the database busy. Set{" "}
        <code className="figure">INGESTION_ENABLED=true</code> and an{" "}
        <code className="figure">ADVERTISER_PSEUDONYM_KEY</code> on the API to start it. Polling
        covers {status.queries} market slices every {status.interval_seconds} s.
      </EmptyState>
    );
  }
  const fresh = status.freshness_counts;
  return (
    <div className="space-y-4">
      <dl className="grid grid-cols-2 gap-4 sm:grid-cols-4">
        <Stat label="Provider" value={status.provider_id} />
        <Stat label="Cycles" value={status.cycles_completed} />
        <Stat label="Last cycle" value={formatDateTime(status.last_cycle_finished_at)} />
        <Stat label="Next cycle" value={formatDateTime(status.next_cycle_at)} />
        <Stat
          label="Polling"
          value={`${status.queries} × every ${status.interval_seconds} s`}
          hint={`${status.request_spacing_seconds} s between requests`}
        />
        <Stat
          label="Freshness"
          value={`${fresh.LIVE ?? 0} fresh · ${fresh.STALE ?? 0} stale`}
          hint={`stale after ${status.stale_after_seconds} s`}
        />
        <Stat
          label="Storage"
          value={status.last_flush_failed ? "Write failing" : formatDateTime(status.last_flush_at)}
          hint={
            status.flush_interval_seconds
              ? `batched every ${status.flush_interval_seconds} s · ${status.buffered_snapshots} buffered`
              : "written every cycle"
          }
        />
        <Stat
          label="Backoff"
          value={status.backoff_level ? `level ${status.backoff_level}` : "none"}
          hint={status.last_cycle_rate_limited ? "rate limited last cycle" : undefined}
        />
      </dl>
      <AlertList alerts={status.active_alerts} />
      <p className="text-[11px] text-fg-subtle">
        Retention: advertisements {status.retention.advertisement_days} d · market summaries{" "}
        {status.retention.market_summary_days} d. Advertiser nicknames are never stored.
      </p>
    </div>
  );
}

function AlertList({ alerts }: { alerts: AlertView[] }) {
  if (alerts.length === 0) {
    return <p className="text-xs text-fg-muted">No active alerts.</p>;
  }
  return (
    <ul aria-label="Active alerts" className="space-y-2">
      {alerts.map((alert) => (
        <li
          key={alert.alert_type}
          className="flex items-start gap-2 rounded-md border border-warning/40 bg-warning-muted px-3 py-2"
        >
          <AlertTriangle
            aria-hidden
            className={`mt-0.5 size-4 shrink-0 ${alert.severity === "CRITICAL" ? "text-negative" : "text-warning"}`}
          />
          <div className="min-w-0 text-xs">
            <p className="font-medium text-fg">
              {humanize(alert.alert_type)}{" "}
              <Badge tone={alert.severity === "CRITICAL" ? "negative" : "warning"}>{alert.severity}</Badge>
            </p>
            <p className="text-fg-muted">{alert.message}</p>
            <p className="text-fg-subtle">Since {formatDateTime(alert.opened_at)}</p>
          </div>
        </li>
      ))}
    </ul>
  );
}

function AdvertisementFeed({
  snapshots,
  methodNames,
}: {
  snapshots: LatestSnapshot[];
  methodNames: Map<string, string>;
}) {
  const methods = [...new Set(snapshots.map((s) => s.payment_method_id))];
  if (methods.length === 0) {
    return (
      <Panel title="Advertisement feed">
        <EmptyState title="Waiting for the first cycle">No market slices have been polled yet.</EmptyState>
      </Panel>
    );
  }
  return (
    <section aria-label="Advertisement feed" className="space-y-4">
      {methods.map((method) => (
        <Panel
          key={method}
          title={methodNames.get(method) ?? method}
          description={`Top advertisements filtered by ${method}`}
        >
          <div className="grid gap-4 xl:grid-cols-2">
            {DIRECTIONS.map(({ direction, title, hint }) => {
              const snapshot = snapshots.find(
                (s) => s.payment_method_id === method && s.direction === direction,
              );
              return snapshot ? (
                <SliceCard key={direction} snapshot={snapshot} title={title} hint={hint} />
              ) : null;
            })}
          </div>
        </Panel>
      ))}
      <p className="text-[11px] text-fg-subtle">
        * Per-order limits are shown in the asset. Binance does not document their unit; it is
        inferred from observed data and marked unverified.
      </p>
    </section>
  );
}

function SliceCard({ snapshot, title, hint }: { snapshot: LatestSnapshot; title: string; hint: string }) {
  const [expanded, setExpanded] = useState(false);
  const { pair, summary } = snapshot;
  const ads = expanded ? snapshot.advertisements : snapshot.advertisements.slice(0, COLLAPSED_ROWS);
  const heading = `${title} ${pair.asset}`;
  return (
    <article aria-label={`${heading} via ${snapshot.payment_method_id}`} className="min-w-0 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="font-display text-sm font-semibold">{heading}</h3>
          <p className="text-[11px] text-fg-subtle">{hint}</p>
        </div>
        <div className="flex items-center gap-2">
          <DataModeBadge mode={snapshot.data_mode} />
          <FreshnessBadge state={snapshot.freshness.state} />
        </div>
      </div>

      {snapshot.last_attempt_status === "FAILED" && (
        <p className="text-xs text-negative">
          Last attempt failed <span className="figure text-fg-subtle">({snapshot.last_error_code})</span>
          {summary ? "; showing the previous result." : "."}
        </p>
      )}

      {summary ? (
        <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <Stat
            label={`Best (${pair.fiat})`}
            value={formatDecimal(summary.best_price, { minFractionDigits: 2, maxFractionDigits: 2 })}
          />
          <Stat
            label={`Worst (${pair.fiat})`}
            value={formatDecimal(summary.worst_price, { minFractionDigits: 2, maxFractionDigits: 2 })}
          />
          <Stat
            label={`Liquidity (${pair.asset})`}
            value={formatDecimal(summary.total_available_quantity, { maxFractionDigits: 2 })}
          />
          <Stat
            label="Ads"
            value={`${summary.ad_count}${snapshot.truncated_by_provider ? "+" : ""}`}
            hint={`${summary.merchant_ad_count} merchants`}
          />
        </dl>
      ) : (
        <p className="text-xs text-fg-muted">No data for this slice yet.</p>
      )}

      {ads.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[34rem] text-left text-xs">
            <caption className="sr-only">
              {heading} advertisements via {snapshot.payment_method_id}, best price first
            </caption>
            <thead>
              <tr className="border-b border-border text-[10.5px] uppercase tracking-wider text-fg-subtle">
                <th scope="col" className="py-1.5 pr-2 font-medium">#</th>
                <th scope="col" className="py-1.5 pr-2 text-right font-medium">Price</th>
                <th scope="col" className="py-1.5 pr-2 text-right font-medium">Available</th>
                <th scope="col" className="py-1.5 pr-2 text-right font-medium">Limits*</th>
                <th scope="col" className="py-1.5 pr-2 font-medium">Advertiser</th>
                <th scope="col" className="py-1.5 pr-2 text-right font-medium">Completion</th>
                <th scope="col" className="py-1.5 text-right font-medium">Orders 30d</th>
              </tr>
            </thead>
            <tbody>
              {ads.map((ad) => (
                <AdRow key={ad.advertisement_id} ad={ad} />
              ))}
            </tbody>
          </table>
        </div>
      )}
      {snapshot.advertisements.length > COLLAPSED_ROWS && (
        <button
          type="button"
          onClick={() => setExpanded((value) => !value)}
          aria-expanded={expanded}
          className="text-xs font-medium text-accent hover:underline"
        >
          {expanded ? "Show top 5" : `Show all ${snapshot.advertisements.length}`}
        </button>
      )}
      <p className="text-[11px] text-fg-subtle">
        Observed {formatDateTime(snapshot.freshness.observed_at)}
      </p>
    </article>
  );
}

function AdRow({ ad }: { ad: AdvertisementView }) {
  const limits = `${formatDecimal(ad.min_limit, { maxFractionDigits: 2 })} – ${formatDecimal(ad.max_limit, { maxFractionDigits: 2 })}`;
  return (
    <tr className="border-b border-border/50 last:border-0">
      <td className="figure py-1.5 pr-2 text-fg-subtle">{ad.rank}</td>
      <td className="figure py-1.5 pr-2 text-right text-fg">
        {formatDecimal(ad.price, { minFractionDigits: 2, maxFractionDigits: 2 })}
      </td>
      <td className="figure py-1.5 pr-2 text-right">{formatDecimal(ad.available_quantity, { maxFractionDigits: 2 })}</td>
      <td
        className="figure py-1.5 pr-2 text-right text-fg-muted"
        title={ad.limit_unit_verified ? undefined : "Unit inferred, not documented by the provider"}
      >
        {limits}
      </td>
      <td className="py-1.5 pr-2">
        <span className="flex items-center gap-1.5">
          <span className="figure text-fg-muted" title="Pseudonymous advertiser key">
            {ad.advertiser_key.slice(0, 8)}
          </span>
          {ad.is_merchant && <Badge tone="info">Merchant</Badge>}
        </span>
      </td>
      <td className="figure py-1.5 pr-2 text-right">{formatRatioAsPercent(ad.month_completion_ratio)}</td>
      <td className="figure py-1.5 text-right">{ad.month_order_count ?? "—"}</td>
    </tr>
  );
}
