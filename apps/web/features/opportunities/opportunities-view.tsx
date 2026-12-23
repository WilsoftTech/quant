"use client";

import { AlertTriangle, FlaskConical, PauseCircle, ShieldAlert, ShieldCheck, Target } from "lucide-react";
import Link from "next/link";
import { useCallback, useId, useState } from "react";

import { Badge, DataModeBadge, FreshnessBadge, type Tone } from "@/components/ui/badge";
import { Panel, Stat } from "@/components/ui/panel";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/states";
import { useApiResource } from "@/hooks/use-api-resource";
import { apiClient, type ApiClient } from "@/lib/api/client";
import { formatDateTime, formatDecimal, formatRatioAsPercent, humanize, plainDecimal } from "@/lib/format";
import type {
  EvaluationWarning,
  LegView,
  MerchantGrade,
  OpportunityEngineStatus,
  OpportunityView,
} from "@/types/api";

/** Served from API memory after every ingestion cycle: cheap to poll, never hits the provider. */
const REFRESH_MS = 15_000;

interface BoardData {
  engine: OpportunityEngineStatus;
  opportunities: OpportunityView[];
}

export const GRADE_TONE: Record<MerchantGrade, Tone> = {
  A: "positive",
  B: "info",
  C: "warning",
  D: "negative",
};

const WARNING_TEXT: Record<EvaluationWarning, string> = {
  LIMIT_UNIT_UNVERIFIED: "Ad limit unit is inferred, not documented by Binance",
  NO_CAPITAL_CEILING: "No approved capital ceiling: size bounded by the ads only",
  SEND_RAIL_LIMIT_UNKNOWN: "Sending limit of the buy rail unknown",
  RECEIVE_RAIL_LIMIT_UNKNOWN: "Receiving limit of the sell rail unknown",
  LOW_HISTORY_COUNTERPARTY: "A counterparty has fewer than 20 orders in 30 days",
  TIME_UNKNOWN: "A payment, settlement or transfer time is unknown",
};

export function fiat(value: string | null | undefined): string {
  return formatDecimal(value, { minFractionDigits: 2, maxFractionDigits: 2 });
}

/**
 * A ratio as a percentage with two digits, truncated rather than rounded so the display
 * never shows more return than the engine computed (0.0020794 → "0.20 %", not "0.21 %").
 */
export function returnPercent(value: string | null | undefined): string {
  if (value === null || value === undefined) return "—";
  const plain = plainDecimal(value);
  const match = /^(-?\d+)\.(\d{4})\d*$/.exec(plain);
  return formatRatioAsPercent(match ? `${match[1]}.${match[2]}` : plain, 2);
}

export function OpportunitiesView({ client = apiClient }: { client?: ApiClient }) {
  const loader = useCallback(
    async (signal: AbortSignal): Promise<BoardData> => {
      const [engine, opportunities] = await Promise.all([
        client.opportunityEngine({ signal }),
        client.opportunities("active", { signal }),
      ]);
      return { engine: engine.data, opportunities: opportunities.data };
    },
    [client],
  );
  const board = useApiResource(loader, { intervalMs: REFRESH_MS });
  const engine = board.data?.engine;

  return (
    <div className="mx-auto max-w-7xl space-y-6">
      <header className="flex flex-wrap items-center gap-3">
        <Target aria-hidden className="size-6 text-accent" />
        <h1 className="font-display text-2xl font-semibold tracking-tight">Opportunities</h1>
        {engine && <DataModeBadge mode={engine.data_mode} />}
        {engine && (
          <Badge tone={engine.enabled ? "accent" : "neutral"} dot>
            {engine.enabled ? "Engine running" : "Engine idle"}
          </Badge>
        )}
      </header>

      <p
        role="note"
        className="flex items-start gap-3 rounded-lg border border-border bg-surface px-4 py-3 text-sm text-fg-muted"
      >
        <AlertTriangle aria-hidden className="mt-0.5 size-4 shrink-0 text-warning" />
        <span>
          {engine?.disclaimer ??
            "Indicative analysis of public advertisements, not financial advice."}{" "}
          Wilsoft Quant never places orders.
        </span>
      </p>

      {engine?.data_mode === "MOCK" && (
        <div
          role="note"
          className="flex items-start gap-3 rounded-lg border border-warning/40 bg-warning-muted px-4 py-3"
        >
          <FlaskConical aria-hidden className="mt-0.5 size-4 shrink-0 text-warning" />
          <p className="text-sm text-fg-muted">
            <strong className="font-semibold text-warning">Simulation mode.</strong> Opportunities
            computed from synthetic prices are not real.
          </p>
        </div>
      )}

      {board.status === "loading" && <LoadingState rows={4} />}
      {board.status === "error" && !board.data && (
        <ErrorState error={board.error} onRetry={() => void board.refresh()} />
      )}

      {engine && (
        <div className="grid gap-4 lg:grid-cols-5">
          <Panel className="lg:col-span-3" title="Engine" description="Evaluated after every ingestion cycle">
            <EnginePanel engine={engine} />
          </Panel>
          <Panel className="lg:col-span-2" title="Cost verification" description="What a net figure needs">
            <CostReadinessPanel engine={engine} />
          </Panel>
        </div>
      )}

      {board.data && engine?.enabled && <OpportunityList opportunities={board.data.opportunities} />}

      <p className="text-right text-[11px] text-fg-subtle">
        Last updated {formatDateTime(board.updatedAt ?? null)}
        {board.status === "error" && board.data && (
          <span className="text-warning"> · refresh failed, showing previous result</span>
        )}
      </p>
    </div>
  );
}

function EnginePanel({ engine }: { engine: OpportunityEngineStatus }) {
  if (!engine.enabled) {
    return (
      <EmptyState title="Engine idle" icon={<PauseCircle aria-hidden className="size-6" />}>
        The engine evaluates the snapshots collected by ingestion. Turn ingestion on (
        <code className="figure">INGESTION_ENABLED=true</code>) to start it.
      </EmptyState>
    );
  }
  const t = engine.thresholds;
  return (
    <dl className="grid grid-cols-2 gap-4 sm:grid-cols-4">
      <Stat label="Active" value={engine.active_opportunities} hint={`${engine.open_opportunities} open`} />
      <Stat label="Evaluations" value={engine.evaluations} hint={formatDateTime(engine.last_evaluated_at)} />
      <Stat
        label="Fresh slices"
        value={`${engine.fresh_slices} / ${engine.total_slices}`}
        hint="stale data never creates an opportunity"
      />
      <Stat
        label="Seen / ended"
        value={`${engine.detected_total} / ${engine.ended_total}`}
        hint="since start"
      />
      <Stat label="Min net profit" value={fiat(t.min_net_profit)} />
      <Stat label="Min net return" value={returnPercent(t.min_net_return_ratio)} />
      <Stat label="Min counterparty" value={formatDecimal(t.min_counterparty_score)} hint="score 0–1" />
      <Stat
        label="Storage"
        value={engine.last_flush_failed ? "Write failing" : formatDateTime(engine.last_flush_at)}
        hint={`${engine.pending_writes} pending · kept ${engine.retention_days} d`}
      />
    </dl>
  );
}

function CostReadinessPanel({ engine }: { engine: OpportunityEngineStatus }) {
  const { ready_rail_pairs, total_rail_pairs, settlement_profile_version } = engine.costs;
  const ready = ready_rail_pairs > 0;
  return (
    <div className="space-y-3 text-xs">
      <div
        className={`flex items-start gap-3 rounded-md border px-3 py-3 ${ready ? "border-positive/40 bg-positive-muted" : "border-warning/40 bg-warning-muted"}`}
      >
        {ready ? (
          <ShieldCheck aria-hidden className="mt-0.5 size-4 shrink-0 text-positive" />
        ) : (
          <ShieldAlert aria-hidden className="mt-0.5 size-4 shrink-0 text-warning" />
        )}
        <div className="space-y-1 text-fg-muted">
          <p className="font-medium text-fg">
            {ready
              ? `Costs verified for ${ready_rail_pairs} of ${total_rail_pairs} rail pairs`
              : "No rail pair has complete, verified costs"}
          </p>
          <p>
            {ready
              ? "Other pairs are shown gross only."
              : "Every opportunity is shown gross only. No net profit is claimed."}
          </p>
        </div>
      </div>
      <p className="text-fg-muted">
        Settlement profile:{" "}
        {settlement_profile_version === null ? "none approved" : `version ${settlement_profile_version}`}.{" "}
        <Link href="/settings/cost-profiles" className="font-medium text-accent hover:underline">
          Review cost profiles
        </Link>
      </p>
    </div>
  );
}

function OpportunityList({ opportunities }: { opportunities: OpportunityView[] }) {
  if (opportunities.length === 0) {
    return (
      <Panel title="Active opportunities">
        <EmptyState title="No opportunity right now">
          No buy-then-sell cycle on the fresh snapshots clears its costs and thresholds. This is
          the normal state of an efficient market.
        </EmptyState>
      </Panel>
    );
  }
  return (
    <section aria-label="Active opportunities" className="space-y-3">
      {opportunities.map((opportunity) => (
        <OpportunityCard key={opportunity.id} opportunity={opportunity} />
      ))}
    </section>
  );
}

function OpportunityCard({ opportunity: o }: { opportunity: OpportunityView }) {
  const [expanded, setExpanded] = useState(false);
  const detailsId = useId();
  const net = o.gate.status === "PASSED" ? o.projection : null;
  const label = `Buy ${o.pair.asset} via ${o.buy.payment_method_id}, sell via ${o.sell.payment_method_id}`;
  return (
    <article aria-label={label} className="space-y-3 rounded-lg border border-border bg-surface p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <h2 className="font-display text-sm font-semibold">
            Buy via {o.buy.payment_method_id} @ {fiat(o.buy.advertisement.price)} → sell via{" "}
            {o.sell.payment_method_id} @ {fiat(o.sell.advertisement.price)}
          </h2>
          <p className="text-[11px] text-fg-subtle">
            {humanize(o.kind)} · detected {formatDateTime(o.detected_at)}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={net ? "positive" : "warning"}>{net ? "Projected net profit" : "Gross only"}</Badge>
          <Badge tone={o.state === "ACTIVE" ? "accent" : "neutral"}>{humanize(o.state)}</Badge>
          <DataModeBadge mode={o.data_mode} />
          <FreshnessBadge state={o.freshness.state} />
        </div>
      </div>

      <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        <Stat label={`Size (${o.pair.asset})`} value={formatDecimal(o.quantity, { maxFractionDigits: 2 })} />
        <Stat label={`Capital (${o.pair.fiat})`} value={fiat(o.capital_required)} />
        <Stat
          label={`Gross (${o.pair.fiat})`}
          value={fiat(o.gross_profit)}
          hint={`spread ${returnPercent(o.gross_spread_ratio)}`}
        />
        <Stat
          label={`Projected net (${o.pair.fiat})`}
          value={net ? fiat(net.net_profit) : "withheld"}
          hint={
            net
              ? `costs ${fiat(net.total_costs)} · buffers ${fiat(net.total_buffers)}`
              : `${o.gate.blockers.length} ${o.gate.blockers.length === 1 ? "reason" : "reasons"}`
          }
        />
        <Stat label="Projected return" value={net ? returnPercent(net.net_return_ratio) : "—"} />
        <Stat
          label="Counterparties"
          value={
            <span className="flex gap-1">
              <GradeBadge leg={o.buy} /> <GradeBadge leg={o.sell} />
            </span>
          }
          hint={o.worst_case_minutes !== null ? `≤ ${o.worst_case_minutes} min` : "time unknown"}
        />
      </dl>

      {o.warnings.length > 0 && (
        <ul aria-label="Warnings" className="flex flex-wrap gap-1.5">
          {o.warnings.map((warning) => (
            <li key={warning}>
              <Badge tone="warning" title={WARNING_TEXT[warning]}>
                {humanize(warning)}
              </Badge>
            </li>
          ))}
        </ul>
      )}

      <button
        type="button"
        onClick={() => setExpanded((value) => !value)}
        aria-expanded={expanded}
        aria-controls={detailsId}
        className="text-xs font-medium text-accent hover:underline"
      >
        {expanded ? "Hide breakdown" : net ? "Show cost breakdown" : "Show why net is withheld"}
      </button>
      {expanded && <Breakdown id={detailsId} opportunity={o} />}
    </article>
  );
}

function GradeBadge({ leg }: { leg: LegView }) {
  const { grade, score, low_history } = leg.counterparty;
  const side = leg.direction === "USER_BUYS_ASSET" ? "Seller" : "Buyer";
  return (
    <Badge
      tone={GRADE_TONE[grade]}
      title={`${side} ${leg.advertisement.advertiser_key.slice(0, 8)}: score ${score}${low_history ? ", low history" : ""}`}
    >
      {side[0]} {grade}
    </Badge>
  );
}

function Breakdown({ id, opportunity: o }: { id: string; opportunity: OpportunityView }) {
  const net = o.gate.status === "PASSED" ? o.projection : null;
  return (
    <div id={id} className="space-y-3">
      {!net && (
        <div className="rounded-md border border-warning/40 bg-warning-muted px-3 py-2 text-xs">
          <p className="font-medium text-warning">Why no net figure is shown</p>
          <ul className="mt-1 list-disc space-y-0.5 pl-4 text-fg-muted">
            {o.gate.blockers.map((blocker) => (
              <li key={`${blocker.code}:${blocker.subject}`}>{blocker.message}</li>
            ))}
          </ul>
        </div>
      )}
      <div className="overflow-x-auto">
        <table className="w-full min-w-[28rem] text-left text-xs">
          <caption className="sr-only">Cash flows and costs of this cycle</caption>
          <tbody>
            <Row label={`Pay for ${formatDecimal(o.quantity)} ${o.pair.asset} (rounded up)`} value={fiat(o.fiat_paid)} />
            <Row label="Receive from the buyer (rounded down)" value={fiat(o.fiat_received)} />
            <Row label="Gross profit" value={fiat(o.gross_profit)} strong />
            {net?.lines.map((line, index) => (
              <Row
                key={`${line.code}:${index}`}
                label={line.kind === "ASSUMPTION" ? `Safety buffer: ${line.description}` : line.description}
                value={`− ${fiat(line.amount)}`}
                note={
                  line.charged !== null && line.charged_currency !== o.pair.fiat
                    ? `${formatDecimal(line.charged)} ${line.charged_currency}`
                    : undefined
                }
              />
            ))}
            <Row
              label="Projected net profit"
              value={net ? fiat(net.net_profit) : "withheld"}
              strong
            />
          </tbody>
        </table>
      </div>
      <p className="text-[11px] text-fg-subtle">
        Size limited by {o.size_bound_by.map(humanize).join(", ").toLowerCase()}. Settlement
        profile {o.cost_profile_version ?? "none"}. Buy ad {o.buy.advertisement.advertisement_id} observed{" "}
        {formatDateTime(o.buy.observed_at)}; sell ad {o.sell.advertisement.advertisement_id} observed{" "}
        {formatDateTime(o.sell.observed_at)}. Costs round up and proceeds round down, so rounding
        never adds profit. A projection assumes both orders fill at these prices; it is not a
        realized gain.
      </p>
    </div>
  );
}

function Row({ label, value, strong = false, note }: { label: string; value: string; strong?: boolean; note?: string }) {
  return (
    <tr className="border-b border-border/50 last:border-0">
      <th scope="row" className={`py-1.5 pr-2 font-normal ${strong ? "font-medium text-fg" : "text-fg-muted"}`}>
        {label}
        {note && <span className="figure ml-2 text-fg-subtle">{note}</span>}
      </th>
      <td className={`figure py-1.5 text-right ${strong ? "text-fg" : ""}`}>{value}</td>
    </tr>
  );
}
