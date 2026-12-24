"use client";

import { FlaskConical } from "lucide-react";
import { useCallback, useState } from "react";

import { CHART_COLORS, TimeSeriesChart, type ChartSeries } from "@/components/charts/time-series-chart";
import { Badge, DataModeBadge, type Tone } from "@/components/ui/badge";
import { Panel, Stat } from "@/components/ui/panel";
import { scrollRegion } from "@/components/ui/scroll-region";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/states";
import { useApiResource } from "@/hooks/use-api-resource";
import { apiClient, type ApiClient } from "@/lib/api/client";
import { chartTime, seriesPoints } from "@/lib/charts/adapter";
import { compareDecimal } from "@/lib/decimal";
import { formatDateTime, formatDecimal, formatRatioAsPercent, humanize } from "@/lib/format";
import type {
  CycleListView,
  EquityPoint,
  ExecutionAssumptions,
  PaperStatusView,
  RunDetailView,
  RunListKind,
  RunStatus,
  RunSummaryView,
  ScenarioResult,
  SimulatedCycle,
  SimulatedOutcome,
} from "@/types/api";

/** Runs are read from the database: refresh slowly so a serverless database can sleep. */
const REFRESH_MS = 60_000;
const CYCLE_LIMIT = 200;

const KINDS: { value: RunListKind; label: string }[] = [
  { value: "all", label: "All runs" },
  { value: "BACKTEST", label: "Backtests" },
  { value: "PAPER", label: "Paper runs" },
];

export const RUN_STATUS_TONE: Record<RunStatus, Tone> = {
  RUNNING: "info",
  COMPLETED: "positive",
  STOPPED: "neutral",
  FAILED: "negative",
};

export const OUTCOME_TONE: Record<SimulatedOutcome, Tone> = {
  COMPLETED: "positive",
  MISSED: "neutral",
  CANCELLED: "warning",
  TIMED_OUT: "warning",
  STRANDED: "negative",
  ABANDONED: "neutral",
};

const TH = "py-1.5 pr-2 font-medium";
const HEAD_ROW = "border-b border-border text-[10.5px] uppercase tracking-wider text-fg-subtle";

function PaperBadge() {
  return (
    <Badge tone="warning" dot title="Simulated result. No order was placed and no money moved.">
      Paper
    </Badge>
  );
}

/** A signed fiat amount, coloured by sign (the sign is also in the text). */
function Money({ value, fiat }: { value: string | null | undefined; fiat?: string }) {
  if (value === null || value === undefined) return <span className="text-fg-subtle">—</span>;
  const sign = compareDecimal(value, "0");
  const tone = sign > 0 ? "text-positive" : sign < 0 ? "text-negative" : "";
  return (
    <span className={tone}>
      {formatDecimal(value, { maxFractionDigits: 2 })}
      {fiat ? ` ${fiat}` : ""}
    </span>
  );
}

function seconds(value: number): string {
  if (value === 0) return "0 s";
  if (value % 3600 === 0) return `${value / 3600} h`;
  if (value % 60 === 0) return `${value / 60} min`;
  return `${value} s`;
}

export function PaperTradingView({ client = apiClient }: { client?: ApiClient }) {
  const [kind, setKind] = useState<RunListKind>("all");
  const [selected, setSelected] = useState<string | null>(null);

  const paperLoader = useCallback(
    async (signal: AbortSignal): Promise<PaperStatusView> => (await client.simulationPaper({ signal })).data,
    [client],
  );
  const paper = useApiResource(paperLoader, { intervalMs: REFRESH_MS });

  const runsLoader = useCallback(
    async (signal: AbortSignal): Promise<{ kind: RunListKind; runs: RunSummaryView[] }> => ({
      kind,
      runs: (await client.simulationRuns(kind, { signal })).data,
    }),
    [client, kind],
  );
  const runs = useApiResource(runsLoader, { intervalMs: REFRESH_MS });
  const runList = runs.data?.kind === kind ? runs.data.runs : undefined;
  // The newest run until one is picked, and again if the pick is no longer listed.
  const shown =
    runList && selected !== null && runList.some((r) => r.id === selected)
      ? selected
      : (runList?.[0]?.id ?? null);

  return (
    <div className="mx-auto max-w-7xl space-y-6">
      <header className="flex flex-wrap items-center gap-3">
        <FlaskConical aria-hidden className="size-6 text-accent" />
        <h1 className="font-display text-2xl font-semibold tracking-tight">Paper trading</h1>
        <PaperBadge />
        {paper.data && (
          <Badge tone={paper.data.active ? "info" : "neutral"} dot>
            {paper.data.active ? "Paper runner on" : "Paper runner off"}
          </Badge>
        )}
      </header>
      <p className="text-sm text-fg-muted">
        Simulated results only. Strategies are replayed over recorded order books (backtests) or run
        forward on live snapshots (paper runs). No order is placed, no advertisement is touched and
        no money moves. Every cycle uses the same profitability gate as the opportunity engine, plus
        the execution assumptions shown with each run: latency, cancellations, timeouts, partial
        fills and transfer failures. A simulated profit is not a forecast.
      </p>

      <PaperStatusPanel resource={paper} />

      <Panel
        title="Runs"
        description="Backtests from the CLI and paper runs from the API, newest first"
        actions={
          <label className="flex items-center gap-2 text-xs text-fg-muted">
            Show
            <select
              className="rounded-sm border border-border bg-surface px-2 py-1 text-xs text-fg"
              value={kind}
              onChange={(event) => setKind(event.target.value as RunListKind)}
            >
              {KINDS.map((k) => (
                <option key={k.value} value={k.value}>
                  {k.label}
                </option>
              ))}
            </select>
          </label>
        }
      >
        {runs.status === "loading" && <LoadingState rows={3} />}
        {runs.status === "error" && !runList && (
          <ErrorState error={runs.error} onRetry={() => void runs.refresh()} />
        )}
        {runList && <RunTable runs={runList} selected={shown} onSelect={setSelected} />}
      </Panel>

      {shown && <RunDetail key={shown} client={client} runId={shown} />}
    </div>
  );
}

function PaperStatusPanel({ resource }: { resource: ReturnType<typeof useApiResource<PaperStatusView>> }) {
  if (resource.status === "loading") return <LoadingState rows={2} />;
  if (resource.status === "error" && !resource.data) {
    return <ErrorState error={resource.error} onRetry={() => void resource.refresh()} />;
  }
  const status = resource.data;
  if (!status) return null;
  if (!status.enabled) {
    return (
      <Panel>
        <EmptyState title="The paper runner is off" icon={<FlaskConical aria-hidden className="size-6" />}>
          Set <code className="figure">PAPER_TRADING_ENABLED=true</code> and{" "}
          <code className="figure">PAPER_STRATEGY_KEY</code> on the API (ingestion and the database
          are required). Backtests run from the CLI:{" "}
          <code className="figure">uv run python -m scripts.simulation backtest KEY --by NAME</code>.
        </EmptyState>
      </Panel>
    );
  }
  return (
    <Panel
      title="Paper runner"
      description={
        status.strategy_key
          ? `${status.strategy_key} v${status.strategy_version ?? "?"} · forward on live snapshots`
          : "Forward on live snapshots"
      }
      actions={<DataModeBadge mode={status.source_data_mode} />}
    >
      {status.problem && (
        <p role="status" className="mb-4 text-xs text-warning">
          Not running: {humanize(status.problem)}.
        </p>
      )}
      <dl className="grid grid-cols-2 gap-4 sm:grid-cols-4">
        <Stat label="Started" value={formatDateTime(status.started_at)} />
        <Stat label="Last tick" value={formatDateTime(status.last_tick_at)} hint={`${status.ticks} ticks`} />
        <Stat label="Opportunities seen" value={status.detected} />
        <Stat label="Open cycles" value={status.open_cycles} />
        <Stat
          label="Capital locked"
          value={formatDecimal(status.capital_locked, { maxFractionDigits: 2 })}
          hint={status.capital_limit ? `of ${formatDecimal(status.capital_limit)}` : undefined}
        />
        <Stat label="Cycles recorded" value={status.trades_total} />
        <Stat label="Net so far" value={<Money value={status.net_total} />} />
        <Stat label="Unwritten" value={status.pending_writes} hint={status.dropped_trades ? `${status.dropped_trades} dropped` : undefined} />
      </dl>
      {status.last_flush_failed && (
        <p role="status" className="mt-4 text-xs text-warning">
          The last write to the database failed; {status.pending_writes} cycles are kept in memory
          and retried.
        </p>
      )}
    </Panel>
  );
}

function RunTable({
  runs,
  selected,
  onSelect,
}: {
  runs: RunSummaryView[];
  selected: string | null;
  onSelect: (id: string) => void;
}) {
  if (runs.length === 0) {
    return (
      <EmptyState title="No runs yet">
        Import a strategy and run a backtest with the CLI, or turn the paper runner on.
      </EmptyState>
    );
  }
  return (
    <div {...scrollRegion("Simulation runs")}>
      <table className="w-full min-w-[48rem] text-left text-xs">
        <caption className="sr-only">Simulation runs, newest first</caption>
        <thead>
          <tr className={HEAD_ROW}>
            <th scope="col" className={TH}>Started</th>
            <th scope="col" className={TH}>Kind</th>
            <th scope="col" className={TH}>Strategy</th>
            <th scope="col" className={TH}>Data</th>
            <th scope="col" className={TH}>Status</th>
            <th scope="col" className={`${TH} text-right`}>Filled / cycles</th>
            <th scope="col" className={`${TH} text-right`}>Net</th>
            <th scope="col" className={`${TH} text-right`}>Return</th>
            <th scope="col" className={TH}><span className="sr-only">Details</span></th>
          </tr>
        </thead>
        <tbody>
          {runs.map((run) => (
            <tr key={run.id} className={`border-b border-border/60 ${run.id === selected ? "bg-surface" : ""}`}>
              <td className="figure py-1.5 pr-2 whitespace-nowrap">{formatDateTime(run.started_at)}</td>
              <td className="py-1.5 pr-2">{humanize(run.kind)}</td>
              <td className="figure py-1.5 pr-2">
                {run.strategy_key} v{run.strategy_version}
              </td>
              <td className="py-1.5 pr-2">
                <DataModeBadge mode={run.source_data_mode} />
              </td>
              <td className="py-1.5 pr-2">
                <Badge tone={RUN_STATUS_TONE[run.status]}>{humanize(run.status)}</Badge>
              </td>
              <td className="figure py-1.5 pr-2 text-right">
                {run.filled} / {run.trades}
              </td>
              <td className="figure py-1.5 pr-2 text-right">
                <Money value={run.net_profit} />
              </td>
              <td className="figure py-1.5 pr-2 text-right">{formatRatioAsPercent(run.return_on_capital, 2)}</td>
              <td className="py-1.5 pr-2 text-right">
                <button
                  type="button"
                  className="rounded-sm border border-border px-2 py-0.5 text-xs text-fg hover:bg-surface"
                  aria-pressed={run.id === selected}
                  aria-label={`Show run ${run.strategy_key} v${run.strategy_version} started ${formatDateTime(run.started_at)}`}
                  onClick={() => onSelect(run.id)}
                >
                  View
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

interface DetailData {
  detail: RunDetailView;
  cycles: CycleListView;
}

function RunDetail({ client, runId }: { client: ApiClient; runId: string }) {
  // Only a running paper run changes; a finished run is read once.
  const [running, setRunning] = useState(false);
  const loader = useCallback(
    async (signal: AbortSignal): Promise<DetailData> => {
      const [detail, cycles] = await Promise.all([
        client.simulationRun(runId, { signal }),
        client.simulationCycles(runId, CYCLE_LIMIT, { signal }),
      ]);
      setRunning(detail.data.summary.status === "RUNNING");
      return { detail: detail.data, cycles: cycles.data };
    },
    [client, runId],
  );
  const resource = useApiResource(loader, running ? { intervalMs: REFRESH_MS } : {});

  if (resource.status === "loading") return <LoadingState rows={5} label="Loading run" />;
  if (resource.status === "error" && !resource.data) {
    return <ErrorState error={resource.error} onRetry={() => void resource.refresh()} />;
  }
  if (!resource.data) return null;
  const { detail, cycles } = resource.data;
  const { summary, metrics } = detail;
  const fiat = summary.fiat;

  return (
    <div className="space-y-4">
      <Panel
        title={`${humanize(summary.kind)} · ${summary.strategy_key} v${summary.strategy_version}`}
        description={`${formatDateTime(summary.window_start)} to ${formatDateTime(summary.window_end ?? metrics.window_end)} · seed ${summary.seed}${detail.metrics_final ? "" : " · figures so far"}`}
        actions={
          <>
            <PaperBadge />
            <DataModeBadge mode={summary.source_data_mode} />
          </>
        }
      >
        <dl className="grid grid-cols-2 gap-4 sm:grid-cols-4">
          <Stat label="Net profit" value={<Money value={metrics.net_profit} fiat={fiat} />} />
          <Stat
            label="Return on capital"
            value={formatRatioAsPercent(metrics.return_on_capital, 2)}
            hint={`Capital limit ${formatDecimal(metrics.capital_limit)} ${fiat}`}
          />
          <Stat
            label="Hit rate"
            value={formatRatioAsPercent(metrics.hit_rate, 1)}
            hint={`${metrics.profitable} profitable of ${metrics.filled} filled`}
          />
          <Stat
            label="Max drawdown"
            value={`${formatDecimal(metrics.max_drawdown, { maxFractionDigits: 2 })} ${fiat}`}
            hint={formatRatioAsPercent(metrics.max_drawdown_ratio, 2)}
          />
          <Stat label="Cycles" value={metrics.trades} hint={`${metrics.abandoned} abandoned at the end`} />
          <Stat label="Average net" value={<Money value={metrics.average_net} />} />
          <Stat
            label="Best / worst"
            value={
              <>
                <Money value={metrics.best_net} /> / <Money value={metrics.worst_net} />
              </>
            }
          />
          <Stat label="Capital used" value={formatRatioAsPercent(metrics.capital_utilisation, 1)} hint="Time-weighted" />
          <Stat label="Partial fills" value={metrics.partial_fills} />
          <Stat label="Transfer failures" value={metrics.transfer_failures} />
          <Stat label="Snapshots replayed" value={detail.snapshots} hint={`${detail.ticks} ticks`} />
          <Stat
            label="Stranded"
            value={formatDecimal(metrics.stranded_quantity)}
            hint="Asset written down to zero"
          />
        </dl>
        <div className="mt-4 flex flex-wrap gap-1.5">
          {Object.entries(metrics.outcomes).map(([outcome, count]) => (
            <Badge key={outcome} tone={OUTCOME_TONE[outcome as SimulatedOutcome] ?? "neutral"}>
              {humanize(outcome)} {count}
            </Badge>
          ))}
          {Object.entries(metrics.miss_reasons).map(([reason, count]) => (
            <Badge key={reason}>
              Missed: {humanize(reason)} {count}
            </Badge>
          ))}
        </div>
      </Panel>

      <Panel title="Equity" description={`Cumulative net profit in ${fiat}, by when each cycle settled`}>
        <EquityChart equity={detail.equity} truncated={detail.equity_truncated} fiat={fiat} />
      </Panel>

      <div className="grid gap-4 lg:grid-cols-2">
        <Panel title="Where the money went" description="Over the filled cycles; friction over every cycle">
          <dl className="mb-3 grid grid-cols-2 gap-4">
            <Stat label="Gross" value={<Money value={metrics.gross_profit} fiat={fiat} />} />
            <Stat label="Costs" value={`${formatDecimal(metrics.total_costs, { maxFractionDigits: 2 })} ${fiat}`} />
            <Stat label="Buffers" value={`${formatDecimal(metrics.total_buffers, { maxFractionDigits: 2 })} ${fiat}`} />
            <Stat label="Friction" value={`${formatDecimal(metrics.total_friction, { maxFractionDigits: 2 })} ${fiat}`} />
          </dl>
          {metrics.cost_breakdown.length === 0 ? (
            <p className="text-xs text-fg-muted">No cost was charged.</p>
          ) : (
            <table className="w-full text-left text-xs">
              <caption className="sr-only">Costs by line</caption>
              <thead>
                <tr className={HEAD_ROW}>
                  <th scope="col" className={TH}>Kind</th>
                  <th scope="col" className={TH}>Line</th>
                  <th scope="col" className={`${TH} text-right`}>Amount</th>
                </tr>
              </thead>
              <tbody>
                {metrics.cost_breakdown.map((line) => (
                  <tr key={`${line.kind}-${line.code}`} className="border-b border-border/60">
                    <td className="py-1.5 pr-2">{humanize(line.kind)}</td>
                    <td className="figure py-1.5 pr-2">{line.code}</td>
                    <td className="figure py-1.5 pr-2 text-right">{formatDecimal(line.amount, { maxFractionDigits: 2 })}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Panel>
        <AssumptionsPanel assumptions={detail.assumptions} sha256={detail.assumptions_sha256} />
      </div>

      {detail.sensitivity && <SensitivityPanel scenarios={detail.sensitivity} fiat={fiat} />}

      <Panel title="Limitations" description="What this result does not show">
        <ul className="list-disc space-y-1 pl-5 text-xs text-fg-muted">
          {detail.limitations.map((text) => (
            <li key={text}>{text}</li>
          ))}
        </ul>
        <p className="mt-3 break-all text-[11px] text-fg-subtle">
          Inputs <span className="figure">{summary.inputs_sha256 ?? "—"}</span> · results{" "}
          <span className="figure">{summary.results_sha256 ?? "—"}</span>
        </p>
      </Panel>

      <Panel
        title="Cycles"
        description={
          cycles.total > cycles.cycles.length
            ? `The latest ${cycles.cycles.length} of ${cycles.total}`
            : `${cycles.total} in this run`
        }
      >
        <CycleTable cycles={cycles.cycles} />
      </Panel>
    </div>
  );
}

/** One point per chart second: the last cumulative figure at that time. */
function lastPerSecond(equity: EquityPoint[]): EquityPoint[] {
  return equity.filter(
    (point, index) => index === equity.length - 1 || chartTime(equity[index + 1].at) !== chartTime(point.at),
  );
}

function EquityChart({ equity, truncated, fiat }: { equity: EquityPoint[]; truncated: boolean; fiat: string }) {
  if (equity.length === 0) {
    return <EmptyState title="No settled cycle">Nothing has settled in this run yet.</EmptyState>;
  }
  const series: ChartSeries[] = [
    {
      id: "equity",
      label: `Cumulative net (${fiat})`,
      kind: "line",
      color: CHART_COLORS.accent,
      points: seriesPoints(lastPerSecond(equity), (p) => p.at, (p) => p.cumulative_net),
    },
  ];
  const last = equity[equity.length - 1];
  return (
    <>
      <TimeSeriesChart
        series={series}
        height={200}
        summary={`Cumulative simulated net profit over ${equity.length} settled cycles, ending at ${formatDecimal(last.cumulative_net, { maxFractionDigits: 2 })} ${fiat}.`}
      />
      {truncated && (
        <p className="mt-2 text-[11px] text-fg-subtle">Thinned to the points shown; figures above use every cycle.</p>
      )}
    </>
  );
}

function AssumptionsPanel({ assumptions: a, sha256 }: { assumptions: ExecutionAssumptions; sha256: string }) {
  return (
    <Panel title="Execution assumptions" description={`Fingerprint ${sha256.slice(0, 12)}`}>
      <dl className="grid grid-cols-2 gap-4 sm:grid-cols-3">
        <Stat label="Detection latency" value={seconds(a.detection_latency_seconds)} />
        <Stat label="Buy completes in" value={seconds(a.buy_completion_seconds)} />
        <Stat label="Max hold" value={seconds(a.max_hold_seconds)} />
        <Stat label="Cancel" value={formatRatioAsPercent(a.cancel_probability, 1)} />
        <Stat label="Timeout" value={formatRatioAsPercent(a.timeout_probability, 1)} />
        <Stat
          label="Partial fill"
          value={formatRatioAsPercent(a.partial_fill_probability, 1)}
          hint={`At least ${formatRatioAsPercent(a.partial_fill_min_ratio, 0)} filled`}
        />
        <Stat
          label="Transfer failure"
          value={formatRatioAsPercent(a.transfer_failure_probability, 1)}
          hint={`+${seconds(a.transfer_failure_delay_seconds)}, cost ${formatDecimal(a.transfer_failure_cost)}`}
        />
        <Stat label="Refund delay" value={seconds(a.refund_delay_seconds)} />
        <Stat label="Cost stress" value={formatRatioAsPercent(a.cost_stress_ratio, 0)} />
      </dl>
    </Panel>
  );
}

function SensitivityPanel({ scenarios, fiat }: { scenarios: ScenarioResult[]; fiat: string }) {
  return (
    <Panel title="Sensitivity" description="The same data and seed replayed under harsher or kinder assumptions">
      <div {...scrollRegion("Sensitivity scenarios")}>
        <table className="w-full min-w-[40rem] text-left text-xs">
          <caption className="sr-only">Sensitivity scenarios</caption>
          <thead>
            <tr className={HEAD_ROW}>
              <th scope="col" className={TH}>Scenario</th>
              <th scope="col" className={`${TH} text-right`}>Filled</th>
              <th scope="col" className={`${TH} text-right`}>Net ({fiat})</th>
              <th scope="col" className={`${TH} text-right`}>Return</th>
              <th scope="col" className={`${TH} text-right`}>Hit rate</th>
              <th scope="col" className={`${TH} text-right`}>Max drawdown</th>
            </tr>
          </thead>
          <tbody>
            {scenarios.map((s) => (
              <tr key={s.name} className="border-b border-border/60">
                <th scope="row" className="py-1.5 pr-2 text-left font-normal">
                  <span className="font-medium text-fg">{humanize(s.name)}</span>
                  <span className="block text-[11px] text-fg-muted">{s.description}</span>
                </th>
                <td className="figure py-1.5 pr-2 text-right">{s.filled}</td>
                <td className="figure py-1.5 pr-2 text-right">
                  <Money value={s.net_profit} />
                </td>
                <td className="figure py-1.5 pr-2 text-right">{formatRatioAsPercent(s.return_on_capital, 2)}</td>
                <td className="figure py-1.5 pr-2 text-right">{formatRatioAsPercent(s.hit_rate, 1)}</td>
                <td className="figure py-1.5 pr-2 text-right">{formatDecimal(s.max_drawdown, { maxFractionDigits: 2 })}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Panel>
  );
}

function CycleTable({ cycles }: { cycles: SimulatedCycle[] }) {
  if (cycles.length === 0) {
    return <EmptyState title="No cycles">The strategy entered no cycle in this run.</EmptyState>;
  }
  return (
    <div {...scrollRegion("Simulated cycles")}>
      <table className="w-full min-w-[56rem] text-left text-xs">
        <caption className="sr-only">Simulated cycles, in order</caption>
        <thead>
          <tr className={HEAD_ROW}>
            <th scope="col" className={`${TH} text-right`}>#</th>
            <th scope="col" className={TH}>Detected</th>
            <th scope="col" className={TH}>Route</th>
            <th scope="col" className={TH}>Outcome</th>
            <th scope="col" className={`${TH} text-right`}>Quantity</th>
            <th scope="col" className={`${TH} text-right`}>Paid</th>
            <th scope="col" className={`${TH} text-right`}>Projected net</th>
            <th scope="col" className={`${TH} text-right`}>Friction</th>
            <th scope="col" className={`${TH} text-right`}>Net</th>
          </tr>
        </thead>
        <tbody>
          {cycles.map((c) => (
            <tr key={c.sequence} className="border-b border-border/60">
              <td className="figure py-1.5 pr-2 text-right">{c.sequence}</td>
              <td className="figure py-1.5 pr-2 whitespace-nowrap">{formatDateTime(c.detected_at)}</td>
              <td className="py-1.5 pr-2">
                {c.buy_rail} → {c.sell_rail}
              </td>
              <td className="py-1.5 pr-2">
                <Badge tone={OUTCOME_TONE[c.outcome]}>{humanize(c.outcome)}</Badge>
                {c.miss_reason && <span className="ml-1.5 text-fg-muted">{humanize(c.miss_reason)}</span>}
                {c.partial_fill && <span className="ml-1.5 text-fg-muted">partial</span>}
                {c.transfer_failed && <span className="ml-1.5 text-warning">transfer failed</span>}
              </td>
              <td className="figure py-1.5 pr-2 text-right">{formatDecimal(c.quantity)}</td>
              <td className="figure py-1.5 pr-2 text-right">{formatDecimal(c.fiat_paid, { maxFractionDigits: 2 })}</td>
              <td className="figure py-1.5 pr-2 text-right">
                <Money value={c.projected_net} />
              </td>
              <td className="figure py-1.5 pr-2 text-right">
                {c.friction.length
                  ? c.friction.map((f) => (
                      <span key={f.code} className="block" title={humanize(f.code)}>
                        {formatDecimal(f.amount, { maxFractionDigits: 2 })}
                      </span>
                    ))
                  : "—"}
              </td>
              <td className="figure py-1.5 pr-2 text-right">
                <Money value={c.net_profit} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
