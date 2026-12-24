"use client";

import { LineChart } from "lucide-react";
import { useCallback, useId, useMemo, useState } from "react";

import { CHART_COLORS, TimeSeriesChart, type ChartSeries } from "@/components/charts/time-series-chart";
import { Badge, DataModeBadge } from "@/components/ui/badge";
import { Panel } from "@/components/ui/panel";
import { scrollRegion } from "@/components/ui/scroll-region";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/states";
import { useApiResource } from "@/hooks/use-api-resource";
import { useNow } from "@/hooks/use-now";
import type { ApiClient } from "@/lib/api/client";
import { seriesPoints } from "@/lib/charts/adapter";
import { compareDecimal } from "@/lib/decimal";
import { formatDateTime, formatDecimal, formatRatioAsPercent } from "@/lib/format";
import type { AggregateHistory, HistoryBucket, SpreadBucket } from "@/types/api";

export const RANGES = [
  { id: "6h", label: "6 h", bucket: "5m", hours: 6 },
  { id: "24h", label: "24 h", bucket: "5m", hours: 24 },
  { id: "72h", label: "72 h", bucket: "5m", hours: 72 },
  { id: "7d", label: "7 d", bucket: "1h", hours: 168 },
  { id: "30d", label: "30 d", bucket: "1h", hours: 720 },
  { id: "90d", label: "90 d", bucket: "1d", hours: 2160 },
] as const satisfies readonly { id: string; label: string; bucket: HistoryBucket; hours: number }[];

type RangeId = (typeof RANGES)[number]["id"];

const BUCKET_MS: Record<HistoryBucket, number> = { "5m": 300_000, "1h": 3_600_000, "1d": 86_400_000 };
const BUCKET_TEXT: Record<HistoryBucket, string> = { "5m": "5-minute", "1h": "hourly", "1d": "daily" };
/** History is read from the database, so it refreshes less often than the in-memory feed. */
const HISTORY_REFRESH_MS = 60_000;
/** A newest bucket older than its span plus this margin means polling stopped. */
const STALE_MARGIN_MS = 10 * 60_000;
/** How often retained history is re-checked for staleness. */
const STALE_CHECK_MS = 30_000;

const SELECT =
  "h-9 rounded-md border border-border bg-surface px-2.5 text-sm text-fg focus-visible:border-border-strong";

const price = (value: string | null | undefined) =>
  formatDecimal(value, { minFractionDigits: 2, maxFractionDigits: 2 });

export function isHistoryStale(history: AggregateHistory, now: number): boolean {
  if (!history.latest_bucket) return false;
  return now - Date.parse(history.latest_bucket) > BUCKET_MS[history.bucket] + STALE_MARGIN_MS;
}

export function MarketCharts({
  client,
  methods,
  methodName,
}: {
  client: ApiClient;
  methods: string[];
  methodName: (id: string) => string;
}) {
  const id = useId();
  const [buyMethod, setBuyMethod] = useState(methods[0] ?? "");
  const [sellMethod, setSellMethod] = useState(methods[0] ?? "");
  const [rangeId, setRangeId] = useState<RangeId>("24h");
  const range = RANGES.find((r) => r.id === rangeId) ?? RANGES[1];

  const loader = useCallback(
    async (signal: AbortSignal) =>
      (
        await client.aggregateHistory(
          { buyMethod, sellMethod, bucket: range.bucket, hours: range.hours },
          { signal },
        )
      ).data,
    [client, buyMethod, sellMethod, range.bucket, range.hours],
  );
  const history = useApiResource(loader, { intervalMs: HISTORY_REFRESH_MS });
  // A response for other controls must never be drawn under the current ones.
  const data =
    history.data &&
    history.data.buy_method === buyMethod &&
    history.data.sell_method === sellMethod &&
    history.data.bucket === range.bucket &&
    history.data.hours === range.hours
      ? history.data
      : undefined;

  if (methods.length === 0) return null;
  const pairText = `${methodName(buyMethod)} → ${methodName(sellMethod)}`;

  return (
    <Panel
      title="Price, spread and liquidity"
      description="Bucket averages of the best advertised price. Gross: before any fee, tax or settlement charge."
      actions={data && <DataModeBadge mode={data.data_mode} />}
    >
      <div className="space-y-4">
        <div className="flex flex-wrap items-end gap-3">
          <label className="space-y-1 text-[11px] font-medium text-fg-muted" htmlFor={`${id}-buy`}>
            <span className="block">Buy with</span>
            <select id={`${id}-buy`} className={SELECT} value={buyMethod} onChange={(e) => setBuyMethod(e.target.value)}>
              {methods.map((m) => (
                <option key={m} value={m}>
                  {methodName(m)}
                </option>
              ))}
            </select>
          </label>
          <label className="space-y-1 text-[11px] font-medium text-fg-muted" htmlFor={`${id}-sell`}>
            <span className="block">Sell to</span>
            <select id={`${id}-sell`} className={SELECT} value={sellMethod} onChange={(e) => setSellMethod(e.target.value)}>
              {methods.map((m) => (
                <option key={m} value={m}>
                  {methodName(m)}
                </option>
              ))}
            </select>
          </label>
          <div role="group" aria-label="Time range" className="flex flex-wrap gap-1">
            {RANGES.map((r) => (
              <button
                key={r.id}
                type="button"
                aria-pressed={r.id === rangeId}
                onClick={() => setRangeId(r.id)}
                className={`h-9 min-w-11 rounded-md border px-2.5 text-xs font-medium ${
                  r.id === rangeId
                    ? "border-accent bg-accent-muted text-accent"
                    : "border-border text-fg-muted hover:bg-surface-hover"
                }`}
              >
                {r.label}
              </button>
            ))}
          </div>
        </div>

        {!data && history.status !== "error" && <LoadingState rows={6} label="Loading history" />}
        {history.status === "error" && !data && (
          <ErrorState error={history.error} onRetry={() => void history.refresh()} />
        )}
        {data && data.buckets.length === 0 && (
          <EmptyState title="No history for this range" icon={<LineChart aria-hidden className="size-6" />}>
            Nothing was stored for {pairText} in the last {range.label}. History needs ingestion and a
            database.
          </EmptyState>
        )}
        {data && data.buckets.length > 0 && (
          <HistoryCharts
            history={data}
            pairText={pairText}
            rangeLabel={range.label}
          />
        )}
        {history.status === "error" && data && (
          <p className="text-[11px] text-warning">Refresh failed; showing the previous result.</p>
        )}
      </div>
    </Panel>
  );
}

function HistoryCharts({
  history,
  pairText,
  rangeLabel,
}: {
  history: AggregateHistory;
  pairText: string;
  rangeLabel: string;
}) {
  const { buckets, pair } = history;
  // A live clock: data kept on screen after failed refreshes still turns stale when it ages.
  const now = useNow(STALE_CHECK_MS);
  const stale = now !== null && isHistoryStale(history, now);
  const latest = [...buckets].reverse().find((b) => b.spread !== null);
  // The newest bucket may have only one side priced: never pair an older spread with its time.
  const latestIsNewest =
    latest !== undefined &&
    history.latest_bucket !== null &&
    Date.parse(latest.start) === Date.parse(history.latest_bucket);
  const scope = `${pairText}, last ${rangeLabel} in ${BUCKET_TEXT[history.bucket]} buckets`;

  const charts = useMemo(() => {
    const at = (b: SpreadBucket) => b.start;
    const step = BUCKET_MS[history.bucket] / 1000;
    const line = { stepSeconds: step, line: true };
    const priceSeries: ChartSeries[] = [
      { id: "buy", label: "Best buy (avg)", kind: "line", color: CHART_COLORS.info, points: seriesPoints(buckets, at, (b) => b.buy?.best_avg, line) },
      { id: "sell", label: "Best sell (avg)", kind: "line", color: CHART_COLORS.accent, dashed: true, points: seriesPoints(buckets, at, (b) => b.sell?.best_avg, line) },
    ];
    const spreadSeries: ChartSeries[] = [
      {
        id: "spread",
        label: "Gross spread (sell − buy); red below zero",
        kind: "histogram",
        color: CHART_COLORS.positive,
        points: seriesPoints(buckets, at, (b) => b.spread, {
          stepSeconds: step,
          color: (b) => (compareDecimal(b.spread, "0") < 0 ? CHART_COLORS.negative : CHART_COLORS.positive),
        }),
      },
    ];
    const liquiditySeries: ChartSeries[] = [
      { id: "buy-liquidity", label: `Buy side (${pair.asset})`, kind: "line", color: CHART_COLORS.info, points: seriesPoints(buckets, at, (b) => b.buy?.liquidity_avg, line) },
      { id: "sell-liquidity", label: `Sell side (${pair.asset})`, kind: "line", color: CHART_COLORS.accent, dashed: true, points: seriesPoints(buckets, at, (b) => b.sell?.liquidity_avg, line) },
    ];
    return { priceSeries, spreadSeries, liquiditySeries };
  }, [buckets, history.bucket, pair.asset]);

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center gap-2 text-xs text-fg-muted" aria-live="polite">
        <span>
          Newest bucket {formatDateTime(history.latest_bucket)}
          {latest ? (
            <>
              {latestIsNewest ? " · gross spread " : " · no spread in it (one side unpriced); last gross spread "}
              <span className="figure text-fg">{price(latest.spread)} {pair.fiat}</span> (
              {formatRatioAsPercent(latest.spread_ratio, 2)})
              {!latestIsNewest && <> at {formatDateTime(latest.start)}</>}
            </>
          ) : (
            " · no bucket with both sides priced"
          )}
        </span>
        {stale && (
          <Badge tone="warning" dot>
            Stale: polling has not stored data recently
          </Badge>
        )}
      </div>
      <section aria-label="Average best prices" className="space-y-1.5">
        <h3 className="text-xs font-semibold text-fg">Average best price ({pair.fiat})</h3>
        <TimeSeriesChart series={charts.priceSeries} summary={`Average best buy and sell price, ${scope}.`} />
      </section>
      <section aria-label="Gross spread" className="space-y-1.5">
        <h3 className="text-xs font-semibold text-fg">Gross spread ({pair.fiat})</h3>
        <TimeSeriesChart series={charts.spreadSeries} height={160} summary={`Gross spread, ${scope}. Gaps mean one side had no price.`} />
      </section>
      <section aria-label="Liquidity" className="space-y-1.5">
        <h3 className="text-xs font-semibold text-fg">Average advertised liquidity ({pair.asset})</h3>
        <TimeSeriesChart series={charts.liquiditySeries} height={160} summary={`Average advertised quantity on each side, ${scope}.`} />
      </section>
      <HistoryTable history={history} />
      <p className="text-[11px] text-fg-subtle">
        Indicative and possibly stale: averages of what was advertised, not prices anyone traded at.
        Gaps mean no successful observation. Charts by{" "}
        <a href="https://www.tradingview.com/" target="_blank" rel="noopener noreferrer" className="text-accent underline underline-offset-2">
          TradingView Lightweight Charts™
        </a>
        .
      </p>
    </div>
  );
}

function HistoryTable({ history }: { history: AggregateHistory }) {
  const [open, setOpen] = useState(false);
  const tableId = useId();
  const { pair } = history;
  return (
    <div className="text-xs">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={tableId}
        onClick={() => setOpen((value) => !value)}
        className="font-medium text-accent hover:underline"
      >
        {open ? "Hide data table" : "Show data table"}
      </button>
      {open && (
        <div
          id={tableId}
          {...scrollRegion("Stored buckets, newest first", "mt-2 max-h-80 overflow-auto rounded-md border border-border")}
        >
          <table className="w-full min-w-[40rem] text-left">
            <caption className="sr-only">Bucketed history, newest first</caption>
            <thead className="sticky top-0 bg-surface">
              <tr className="border-b border-border text-[10.5px] uppercase tracking-wider text-fg-subtle">
                <th scope="col" className="px-2 py-1.5 font-medium">Bucket (EAT)</th>
                <th scope="col" className="px-2 py-1.5 text-right font-medium">Buy avg</th>
                <th scope="col" className="px-2 py-1.5 text-right font-medium">Sell avg</th>
                <th scope="col" className="px-2 py-1.5 text-right font-medium">Gross spread</th>
                <th scope="col" className="px-2 py-1.5 text-right font-medium">Buy liq. ({pair.asset})</th>
                <th scope="col" className="px-2 py-1.5 text-right font-medium">Sell liq. ({pair.asset})</th>
                <th scope="col" className="px-2 py-1.5 text-right font-medium">Failed polls</th>
              </tr>
            </thead>
            <tbody>
              {[...history.buckets].reverse().map((b) => (
                <tr key={b.start} className="border-b border-border/50 last:border-0">
                  <td className="figure px-2 py-1 text-fg-muted">{formatDateTime(b.start)}</td>
                  <td className="figure px-2 py-1 text-right">{price(b.buy?.best_avg)}</td>
                  <td className="figure px-2 py-1 text-right">{price(b.sell?.best_avg)}</td>
                  <td className="figure px-2 py-1 text-right">{price(b.spread)}</td>
                  <td className="figure px-2 py-1 text-right">{formatDecimal(b.buy?.liquidity_avg, { maxFractionDigits: 2 })}</td>
                  <td className="figure px-2 py-1 text-right">{formatDecimal(b.sell?.liquidity_avg, { maxFractionDigits: 2 })}</td>
                  <td className="figure px-2 py-1 text-right">{(b.buy?.failed ?? 0) + (b.sell?.failed ?? 0)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
