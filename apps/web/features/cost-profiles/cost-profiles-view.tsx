"use client";

import { ArrowLeft, ReceiptText, ShieldAlert, ShieldCheck } from "lucide-react";
import Link from "next/link";
import { useCallback, type ReactNode } from "react";

import { Badge } from "@/components/ui/badge";
import { Panel, Stat } from "@/components/ui/panel";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/states";
import { useApiResource } from "@/hooks/use-api-resource";
import { apiClient, type ApiClient } from "@/lib/api/client";
import { formatDateTime, formatDecimal } from "@/lib/format";
import type { CostProfileOverview, SettlementProfileView, TariffView } from "@/types/api";

import { CostSimulator } from "./cost-simulator";
import { OUTCOME, STATUS, exactPercent, formatDate, railName, stepText } from "./labels";
import { ReviewHistory, ReviewWorkflow } from "./review-workflow";
import { TariffCard } from "./tariff-card";

const REFRESH_MS = 60_000;

export function CostProfilesView({ client = apiClient }: { client?: ApiClient }) {
  const loader = useCallback(
    async (signal: AbortSignal) => (await client.costProfiles({ signal })).data,
    [client],
  );
  const overview = useApiResource(loader, { intervalMs: REFRESH_MS });
  const data = overview.data;
  return (
    <div className="mx-auto max-w-6xl space-y-6">
      <header className="space-y-3">
        <Link
          href="/settings"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-fg-muted hover:text-fg"
        >
          <ArrowLeft aria-hidden className="size-3.5" />
          Settings
        </Link>
        <div className="flex flex-wrap items-center gap-3">
          <ReceiptText aria-hidden className="size-6 text-accent" />
          <h1 className="font-display text-2xl font-semibold tracking-tight">Cost profiles</h1>
          <Badge title="Reviews are recorded on the server by the operator CLI.">Read-only</Badge>
        </div>
        <p className="max-w-3xl text-sm text-fg-muted">
          What Binance, mobile-money operators, banks and the tax authority charge, where each
          figure comes from, and who verified it. A net profit is reported only while every charge
          on its route is verified and in force.
        </p>
      </header>

      {overview.status === "loading" && <LoadingState rows={6} label="Loading cost profiles" />}
      {overview.error && (
        <ErrorState
          title={data ? "Refresh failed: the result below may be out of date" : "Unable to load cost profiles"}
          error={overview.error}
          onRetry={() => void overview.refresh()}
        />
      )}
      {data && <Overview data={data} client={client} />}
      {overview.updatedAt && (
        <p className="text-right text-[11px] text-fg-subtle">
          Last updated {formatDateTime(overview.updatedAt)}
        </p>
      )}
    </div>
  );
}

function groupByRail(tariffs: TariffView[]): [string | null, TariffView[]][] {
  const groups = new Map<string | null, TariffView[]>();
  for (const tariff of tariffs) {
    groups.set(tariff.payment_method_id, [...(groups.get(tariff.payment_method_id) ?? []), tariff]);
  }
  return [...groups].sort(([a], [b]) => (a === null ? -1 : b === null ? 1 : railName(b).localeCompare(railName(a))));
}

function Overview({ data, client }: { data: CostProfileOverview; client: ApiClient }) {
  const rails = [...new Set(data.readiness.map((pair) => pair.buy_rail))];
  return (
    <>
      <GateStatus data={data} />
      <Readiness data={data} />
      <SettlementPanel data={data} />
      {data.tariffs.length === 0 ? (
        <Panel title="Tariffs">
          <EmptyState title={data.storage_configured ? "No tariff imported yet" : "No database configured"}>
            {data.storage_configured ? (
              <>
                Import the recorded evidence in <code className="figure">services/api</code>:
                <Code>uv run python -m scripts.cost_profiles import cost_profiles/tariffs/*.toml --by &quot;YOUR NAME&quot;</Code>
              </>
            ) : (
              "Tariffs and their reviews are kept in PostgreSQL. Set DATABASE_URL on the server to use them."
            )}
          </EmptyState>
        </Panel>
      ) : (
        groupByRail(data.tariffs).map(([rail, tariffs]) => (
          <Panel
            key={rail ?? "exchange"}
            title={railName(rail)}
            description={`${tariffs.filter((t) => t.usable).length} of ${tariffs.length} charges verified and in force`}
          >
            <div className="space-y-2">
              {tariffs.map((tariff) => (
                <TariffCard key={tariff.key} tariff={tariff} client={client} />
              ))}
            </div>
          </Panel>
        ))
      )}
      <CostSimulator client={client} rails={rails} pair={data.pair} />
    </>
  );
}

function Code({ children }: { children: ReactNode }) {
  return (
    <code className="figure mt-2 block overflow-x-auto whitespace-nowrap rounded-md border border-border bg-bg px-3 py-2 text-left text-[11px] text-fg">
      {children}
    </code>
  );
}

function GateStatus({ data }: { data: CostProfileOverview }) {
  const ready = data.readiness.filter((pair) => pair.ready).length;
  const count = (...states: string[]) =>
    data.tariffs.filter((tariff) => states.includes(tariff.latest.status)).length;
  const lapsed = count("EXPIRED", "REVERIFY");
  return (
    <section
      aria-label="Net profit reporting"
      className={`space-y-4 rounded-lg border p-4 ${ready ? "border-positive/40 bg-positive-muted" : "border-warning/40 bg-warning-muted"}`}
    >
      <div className="flex items-start gap-3">
        {ready ? (
          <ShieldCheck aria-hidden className="mt-0.5 size-5 shrink-0 text-positive" />
        ) : (
          <ShieldAlert aria-hidden className="mt-0.5 size-5 shrink-0 text-warning" />
        )}
        <div>
          <h2 className="font-display text-sm font-semibold text-fg">
            {ready
              ? `Net profit can be projected on ${ready} of ${data.readiness.length} rail pairs`
              : "Net profit reporting is blocked"}
          </h2>
          <p className="mt-0.5 text-xs text-fg-muted">
            {ready
              ? "Each opportunity must also pass the freshness, liquidity and size checks."
              : "No rail pair has a complete set of verified charges, so opportunities are shown gross only."}
          </p>
        </div>
      </div>
      <dl className="grid grid-cols-2 gap-4 sm:grid-cols-4">
        <Stat label="In force" value={`${data.tariffs.filter((t) => t.usable).length} / ${data.tariffs.length}`} />
        <Stat label="To review" value={count("PENDING_VERIFICATION")} />
        <Stat
          label="Expired or outdated"
          value={<span className={lapsed ? "text-negative" : undefined}>{lapsed}</span>}
        />
        <Stat label="Checked for" value={formatDate(data.checked_on)} />
      </dl>
    </section>
  );
}

function Readiness({ data }: { data: CostProfileOverview }) {
  return (
    <Panel title="Rail pairs" description="What each combination still needs before a net figure may exist">
      <ul className="grid gap-2 md:grid-cols-2 xl:grid-cols-3">
        {data.readiness.map((pair) => (
          <li key={`${pair.buy_rail}:${pair.sell_rail}`} className="rounded-md border border-border bg-surface px-3 py-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-xs font-medium text-fg">
                {railName(pair.buy_rail)} → {railName(pair.sell_rail)}
              </span>
              <Badge tone={pair.ready ? "positive" : "warning"}>{pair.ready ? "Ready" : "Blocked"}</Badge>
            </div>
            {pair.blockers.length > 0 && (
              <ul className="mt-1.5 space-y-0.5 text-[11px] text-fg-muted">
                {pair.blockers.map((blocker) => (
                  <li key={`${blocker.code}:${blocker.subject}`} className="break-words">{blocker.message}</li>
                ))}
              </ul>
            )}
          </li>
        ))}
      </ul>
    </Panel>
  );
}

function SettlementPanel({ data }: { data: CostProfileOverview }) {
  const item = data.settlement_profile;
  if (!item) {
    return (
      <Panel title="Settlement profile" description="How your money really moves, and the limits you accept">
        <EmptyState title="No settlement profile">
          Only you know whether the proceeds stay in a wallet or are withdrawn as cash. Copy{" "}
          <code className="figure">cost_profiles/example.toml</code>, describe your routes, limits
          and buffers, then import and verify it.
        </EmptyState>
      </Panel>
    );
  }
  return (
    <Panel
      title="Settlement profile"
      description={item.profile.description}
      actions={
        <Badge tone={STATUS[item.status].tone} dot>
          {STATUS[item.status].label}
        </Badge>
      }
    >
      <SettlementDetails item={item} problem={data.profile_problem?.message} />
    </Panel>
  );
}

function SettlementDetails({ item, problem }: { item: SettlementProfileView; problem?: string }) {
  const { profile } = item;
  return (
    <div className="space-y-5">
      {problem && <p className="text-xs text-warning">{problem}</p>}
      <dl className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Stat label={`Capital ceiling (${profile.fiat})`} value={formatDecimal(profile.capital_ceiling)} />
        <Stat label="Largest share of an ad" value={exactPercent(profile.max_ad_share)} />
        <Stat label="Min counterparty orders" value={profile.min_counterparty_orders} hint="in 30 days" />
        <Stat
          label="Undocumented ad limits"
          value={profile.accept_unverified_ad_limits ? "Accepted" : "Not accepted"}
        />
        <Stat label="Slippage buffer" value={exactPercent(profile.buffers.slippage_ratio)} hint="of the sale" />
        <Stat label="Risk buffer" value={exactPercent(profile.buffers.risk_ratio)} hint="of the payment" />
        <Stat label={`Fixed buffer (${profile.fiat})`} value={formatDecimal(profile.buffers.fixed)} hint="per cycle" />
        <Stat label="Version" value={item.version} />
      </dl>
      <ul className="space-y-2">
        {profile.routes.map((route) => (
          <li key={`${route.buy_rail}:${route.sell_rail}`} className="rounded-md border border-border bg-surface px-3 py-2.5 text-xs">
            <p className="font-medium text-fg">
              {railName(route.buy_rail)} → {railName(route.sell_rail)}: {OUTCOME[route.outcome]}
            </p>
            <ol className="mt-1.5 list-decimal space-y-0.5 pl-5 text-fg-muted">
              {route.steps.map((step, index) => (
                <li key={index}>
                  {stepText(step)} <span className="figure text-fg-subtle">{step.tariffs.join(" + ")}</span>
                </li>
              ))}
            </ol>
          </li>
        ))}
      </ul>
      <ReviewHistory reviews={item.reviews} />
      <ReviewWorkflow
        target={{
          key: profile.key,
          version: item.version,
          sha256: item.content_sha256,
          gaps: [],
          hasEvidenceHash: true,
          publishedFrom: null,
          kind: "profile",
        }}
      />
    </div>
  );
}
