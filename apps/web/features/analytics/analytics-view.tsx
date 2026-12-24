"use client";

import { BarChart3, Info } from "lucide-react";
import { useCallback, useId, useMemo, useState } from "react";

import { CHART_COLORS, TimeSeriesChart, type ChartSeries } from "@/components/charts/time-series-chart";
import { Badge, DataModeBadge, FreshnessBadge } from "@/components/ui/badge";
import { Panel, Stat } from "@/components/ui/panel";
import { scrollRegion } from "@/components/ui/scroll-region";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/states";
import { useApiResource } from "@/hooks/use-api-resource";
import { apiClient, type ApiClient } from "@/lib/api/client";
import { seriesPoints } from "@/lib/charts/adapter";
import { compareDecimal } from "@/lib/decimal";
import { formatDateTime, formatDecimal, formatRatioAsPercent } from "@/lib/format";
import type { AnalyticsSummary, PairStats, TradingPair } from "@/types/api";

/** Read from the database: refresh slowly so a serverless database can sleep. */
const REFRESH_MS = 300_000;
const WINDOWS = [1, 7, 14, 30] as const;
const TH = "px-2 py-1.5 font-medium";
const TD = "figure px-2 py-1";

const price = (value: string | null | undefined) =>
  formatDecimal(value, { minFractionDigits: 2, maxFractionDigits: 2 });

const DAY = new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", weekday: "short", day: "2-digit", month: "short" });
const formatDay = (day: string) => DAY.format(new Date(`${day}T00:00:00Z`));

export function AnalyticsView({ client = apiClient }: { client?: ApiClient }) {
  const [days, setDays] = useState<(typeof WINDOWS)[number]>(7);
  const loader = useCallback(
    async (signal: AbortSignal) => (await client.analyticsSummary(days, { signal })).data,
    [client, days],
  );
  const summary = useApiResource(loader, { intervalMs: REFRESH_MS });
  const data = summary.data?.days === days ? summary.data : undefined;

  return (
    <div className="mx-auto max-w-7xl space-y-6">
      <header className="flex flex-wrap items-center gap-3">
        <BarChart3 aria-hidden className="size-6 text-accent" />
        <h1 className="font-display text-2xl font-semibold tracking-tight">Analytics</h1>
        {data && <DataModeBadge mode={data.data_mode} />}
        {data && <FreshnessBadge state={data.freshness.state} />}
        <div role="group" aria-label="Window" className="ml-auto flex gap-1">
          {WINDOWS.map((option) => (
            <button
              key={option}
              type="button"
              aria-pressed={option === days}
              onClick={() => setDays(option)}
              className={`h-9 min-w-11 rounded-md border px-2.5 text-xs font-medium ${
                option === days
                  ? "border-accent bg-accent-muted text-accent"
                  : "border-border text-fg-muted hover:bg-surface-hover"
              }`}
            >
              {option} d
            </button>
          ))}
        </div>
      </header>

      <p
        role="note"
        className="flex items-start gap-3 rounded-lg border border-border bg-surface px-4 py-3 text-sm text-fg-muted"
      >
        <Info aria-hidden className="mt-0.5 size-4 shrink-0 text-info" />
        <span>
          Built from hourly averages of the best advertised prices. Every spread is <strong>gross</strong>:
          before fees, taxes and settlement charges, and not a price anyone traded at. Indicative only.
        </span>
      </p>

      {data?.data_mode === "MOCK" && (
        <p role="note" className="rounded-lg border border-warning/40 bg-warning-muted px-4 py-3 text-sm text-warning">
          Simulation mode: these statistics describe synthetic prices.
        </p>
      )}

      {data?.freshness.state === "STALE" && (
        <p role="note" className="rounded-lg border border-warning/40 bg-warning-muted px-4 py-3 text-sm text-warning">
          No successful observation since {formatDateTime(data.freshness.observed_at ?? null)}: ingestion has
          stopped or is failing, so recent prices are missing from these statistics.
        </p>
      )}

      {!data && summary.status !== "error" && <LoadingState rows={6} label="Loading analytics" />}
      {summary.status === "error" && !data && (
        <ErrorState error={summary.error} onRetry={() => void summary.refresh()} />
      )}
      {data && data.rails.length === 0 && (
        <Panel>
          <EmptyState title="No stored history in this window" icon={<BarChart3 aria-hidden className="size-6" />}>
            Analytics need ingestion with a database. Nothing was stored in the last {days} days.
          </EmptyState>
        </Panel>
      )}
      {data && data.rails.length > 0 && <AnalyticsBody summary={data} />}

      <p className="text-right text-[11px] text-fg-subtle">
        Latest observation {formatDateTime(data?.freshness.observed_at ?? null)} · generated{" "}
        {formatDateTime(data?.generated_at ?? null)} · days and hours in {data?.timezone ?? "EAT"}
        {summary.status === "error" && data && (
          <span className="text-warning"> · refresh failed, showing previous result</span>
        )}
      </p>
    </div>
  );
}

function AnalyticsBody({ summary }: { summary: AnalyticsSummary }) {
  const id = useId();
  const pairs = summary.pairs;
  const keyOf = (p: PairStats) => `${p.buy_method}>${p.sell_method}`;
  const [selected, setSelected] = useState(() => {
    const first = pairs.find((p) => p.hours > 0) ?? pairs[0];
    return first ? keyOf(first) : "";
  });
  const pair = pairs.find((p) => keyOf(p) === selected) ?? pairs[0];
  return (
    <div className="space-y-4">
      <Panel title="Rail comparison" description="Per payment method and side, over the whole window">
        <RailTable summary={summary} />
      </Panel>

      {pair && (
        <Panel
          title="Gross spread by rail pair"
          description="Buy on one rail, sell on another (or the same). Hours where both sides had a price."
          actions={
            <label className="flex items-center gap-2 text-[11px] font-medium text-fg-muted" htmlFor={`${id}-pair`}>
              Rail pair
              <select
                id={`${id}-pair`}
                className="h-9 rounded-md border border-border bg-surface px-2.5 text-sm text-fg"
                value={selected}
                onChange={(event) => setSelected(event.target.value)}
              >
                {pairs.map((p) => (
                  <option key={keyOf(p)} value={keyOf(p)}>
                    {p.buy_method} → {p.sell_method}
                    {p.hours === 0 ? " (no data)" : ""}
                  </option>
                ))}
              </select>
            </label>
          }
        >
          <PairDetail pair={pair} market={summary.pair} />
        </Panel>
      )}

      <Panel title="Provider uptime" description="Successful polling attempts per day, and alerts opened">
        <UptimeTable summary={summary} />
      </Panel>
    </div>
  );
}

function RailTable({ summary }: { summary: AnalyticsSummary }) {
  return (
    <div {...scrollRegion("Rail statistics")}>
      <table className="w-full min-w-[36rem] text-left text-xs">
        <caption className="sr-only">Average best price, liquidity and uptime per rail and side</caption>
        <thead>
          <tr className="border-b border-border text-[10.5px] uppercase tracking-wider text-fg-subtle">
            <th scope="col" className={TH}>Payment method</th>
            <th scope="col" className={TH}>Side</th>
            <th scope="col" className={`${TH} text-right`}>Avg best ({summary.pair.fiat})</th>
            <th scope="col" className={`${TH} text-right`}>Avg liquidity ({summary.pair.asset})</th>
            <th scope="col" className={`${TH} text-right`}>Uptime</th>
            <th scope="col" className={`${TH} text-right`}>Attempts</th>
          </tr>
        </thead>
        <tbody>
          {summary.rails.map((rail) => (
            <tr key={`${rail.payment_method_id}:${rail.direction}`} className="border-b border-border/50 last:border-0">
              <th scope="row" className="px-2 py-1 font-normal text-fg">{rail.payment_method_id}</th>
              <td className="px-2 py-1 text-fg-muted">{rail.direction === "USER_BUYS_ASSET" ? "Buy" : "Sell"}</td>
              <td className={`${TD} text-right`}>{price(rail.best_avg)}</td>
              <td className={`${TD} text-right`}>{formatDecimal(rail.liquidity_avg, { maxFractionDigits: 2 })}</td>
              <td className={`${TD} text-right`}>{formatRatioAsPercent(rail.uptime_ratio)}</td>
              <td className={`${TD} text-right text-fg-muted`}>
                {rail.samples}
                {rail.failed > 0 && <span className="text-warning"> ({rail.failed} failed)</span>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function PairDetail({ pair, market }: { pair: PairStats; market: TradingPair }) {
  const series = useMemo<ChartSeries[]>(() => {
    // Days are local dates: plot each at local noon (EAT, UTC+3) so it sits inside its day.
    const at = (d: { day: string }) => `${d.day}T12:00:00+03:00`;
    const daily = { stepSeconds: 86_400, line: true }; // a day with no data is a gap
    return [
      { id: "max", label: "Daily max", kind: "line", color: CHART_COLORS.positive, dashed: true, points: seriesPoints(pair.daily, at, (d) => d.spread_max, daily) },
      { id: "avg", label: "Daily average", kind: "line", color: CHART_COLORS.accent, points: seriesPoints(pair.daily, at, (d) => d.spread_avg, daily) },
      { id: "min", label: "Daily min", kind: "line", color: CHART_COLORS.negative, dashed: true, points: seriesPoints(pair.daily, at, (d) => d.spread_min, daily) },
    ];
  }, [pair.daily]);

  if (pair.hours === 0) {
    return (
      <p className="text-xs text-fg-muted">
        No hour had both a buy price on {pair.buy_method} and a sell price on {pair.sell_method}.
      </p>
    );
  }
  const bestHours = [...pair.by_hour].sort((a, b) => compareDecimal(b.spread_avg, a.spread_avg)).slice(0, 3);
  return (
    <div className="space-y-5">
      <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Stat label={`Average (${market.fiat})`} value={price(pair.spread_avg)} />
        <Stat label={`Highest hour (${market.fiat})`} value={price(pair.spread_max)} />
        <Stat label="Hours above zero" value={`${pair.positive_hours} of ${pair.hours}`} />
        <Stat
          label="Best hours (EAT)"
          value={bestHours.map((h) => `${String(h.hour).padStart(2, "0")}:00`).join(", ")}
          hint="highest average gross spread"
        />
      </dl>
      {pair.daily.length > 1 && (
        <TimeSeriesChart
          series={series}
          height={180}
          summary={`Daily minimum, average and maximum gross spread, ${pair.buy_method} to ${pair.sell_method}.`}
        />
      )}
      <div className="grid gap-4 lg:grid-cols-2">
        <div {...scrollRegion("Spread by day")}>
          <table className="w-full text-left text-xs">
            <caption className="mb-1 text-left text-[11px] font-semibold text-fg">By day</caption>
            <thead>
              <tr className="border-b border-border text-[10.5px] uppercase tracking-wider text-fg-subtle">
                <th scope="col" className={TH}>Day</th>
                <th scope="col" className={`${TH} text-right`}>Min</th>
                <th scope="col" className={`${TH} text-right`}>Avg</th>
                <th scope="col" className={`${TH} text-right`}>Max</th>
                <th scope="col" className={`${TH} text-right`}>Hours &gt; 0</th>
              </tr>
            </thead>
            <tbody>
              {[...pair.daily].reverse().map((d) => (
                <tr key={d.day} className="border-b border-border/50 last:border-0">
                  <th scope="row" className="px-2 py-1 font-normal text-fg-muted">{formatDay(d.day)}</th>
                  <td className={`${TD} text-right`}>{price(d.spread_min)}</td>
                  <td className={`${TD} text-right`}>{price(d.spread_avg)}</td>
                  <td className={`${TD} text-right`}>{price(d.spread_max)}</td>
                  <td className={`${TD} text-right text-fg-muted`}>
                    {d.positive_hours}/{d.hours}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div {...scrollRegion("Spread by hour of day")}>
          <table className="w-full text-left text-xs">
            <caption className="mb-1 text-left text-[11px] font-semibold text-fg">By hour of day (EAT)</caption>
            <thead>
              <tr className="border-b border-border text-[10.5px] uppercase tracking-wider text-fg-subtle">
                <th scope="col" className={TH}>Hour</th>
                <th scope="col" className={`${TH} text-right`}>Avg gross spread</th>
                <th scope="col" className={`${TH} text-right`}>Days</th>
              </tr>
            </thead>
            <tbody>
              {pair.by_hour.map((h) => (
                <tr key={h.hour} className="border-b border-border/50 last:border-0">
                  <th scope="row" className="figure px-2 py-1 font-normal text-fg-muted">
                    {String(h.hour).padStart(2, "0")}:00
                    {bestHours.includes(h) && (
                      <Badge tone="accent" className="ml-2">
                        best
                      </Badge>
                    )}
                  </th>
                  <td className={`${TD} text-right ${compareDecimal(h.spread_avg, "0") < 0 ? "text-negative" : ""}`}>
                    {price(h.spread_avg)}
                  </td>
                  <td className={`${TD} text-right text-fg-muted`}>{h.days}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}

function UptimeTable({ summary }: { summary: AnalyticsSummary }) {
  return (
    <div {...scrollRegion("Daily uptime")}>
      <table className="w-full min-w-[28rem] text-left text-xs">
        <caption className="sr-only">Polling attempts, failures, uptime and alerts per day</caption>
        <thead>
          <tr className="border-b border-border text-[10.5px] uppercase tracking-wider text-fg-subtle">
            <th scope="col" className={TH}>Day</th>
            <th scope="col" className={`${TH} text-right`}>Attempts</th>
            <th scope="col" className={`${TH} text-right`}>Failed</th>
            <th scope="col" className={`${TH} text-right`}>Uptime</th>
            <th scope="col" className={`${TH} text-right`}>Alerts opened</th>
          </tr>
        </thead>
        <tbody>
          {[...summary.uptime].reverse().map((d) => (
            <tr key={d.day} className="border-b border-border/50 last:border-0">
              <th scope="row" className="px-2 py-1 font-normal text-fg-muted">{formatDay(d.day)}</th>
              <td className={`${TD} text-right`}>{d.samples}</td>
              <td className={`${TD} text-right ${d.failed > 0 ? "text-warning" : ""}`}>{d.failed}</td>
              <td className={`${TD} text-right`}>{formatRatioAsPercent(d.uptime_ratio)}</td>
              <td className={`${TD} text-right`}>{d.alerts_opened}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
