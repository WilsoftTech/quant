"use client";

import { PauseCircle, Store } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { Badge, DataModeBadge } from "@/components/ui/badge";
import { Panel, Stat } from "@/components/ui/panel";
import { scrollRegion } from "@/components/ui/scroll-region";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/states";
import { GRADE_TONE } from "@/features/opportunities/opportunities-view";
import { useApiResource } from "@/hooks/use-api-resource";
import { apiClient, type ApiClient } from "@/lib/api/client";
import { formatDateTime, formatDecimal, formatRatioAsPercent, humanize } from "@/lib/format";
import type { IngestionStatus, MerchantSummaryView } from "@/types/api";

const REFRESH_MS = 30_000;

interface Data {
  status: IngestionStatus;
  merchants: MerchantSummaryView[];
}

const ADVERTISER_KEY = /^[0-9a-f]{32}$/;

export function merchantFromHash(hash: string): string | null {
  const key = hash.replace(/^#/, "");
  return ADVERTISER_KEY.test(key) ? key : null;
}

export function MerchantsView({ client = apiClient }: { client?: ApiClient }) {
  const loader = useCallback(
    async (signal: AbortSignal): Promise<Data> => {
      const [status, merchants] = await Promise.all([
        client.ingestionStatus({ signal }),
        client.merchants({ signal }),
      ]);
      return { status: status.data, merchants: merchants.data };
    },
    [client],
  );
  const resource = useApiResource(loader, { intervalMs: REFRESH_MS });
  // `/merchants#<advertiser key>` opens that counterparty (links from opportunity details).
  const [selected, setSelectedState] = useState<string | null>(() =>
    typeof window === "undefined" ? null : merchantFromHash(window.location.hash),
  );
  const setSelected = useCallback((key: string | null) => {
    setSelectedState(key);
    window.history.replaceState(null, "", key ? `#${key}` : window.location.pathname);
  }, []);
  // Follow the URL when it changes without a reload (a new link, Back/Forward): the History panel
  // must always show the counterparty the address names, and nothing for an invalid key.
  useEffect(() => {
    const follow = () => setSelectedState(merchantFromHash(window.location.hash));
    window.addEventListener("hashchange", follow);
    window.addEventListener("popstate", follow);
    return () => {
      window.removeEventListener("hashchange", follow);
      window.removeEventListener("popstate", follow);
    };
  }, []);
  const status = resource.data?.status;

  return (
    <div className="mx-auto max-w-7xl space-y-6">
      <header className="flex flex-wrap items-center gap-3">
        <Store aria-hidden className="size-6 text-accent" />
        <h1 className="font-display text-2xl font-semibold tracking-tight">Merchants</h1>
        {status && <DataModeBadge mode={status.data_mode} />}
      </header>
      <p className="text-sm text-fg-muted">
        Counterparties in the newest snapshots, scored from Binance&apos;s own 30-day statistics:
        50 % completion, 30 % positive feedback, 20 % order volume (saturating at 100 orders).
        Advertisers appear only as pseudonyms; nicknames are never stored.
      </p>

      {resource.status === "loading" && <LoadingState rows={5} />}
      {resource.status === "error" && !resource.data && (
        <ErrorState error={resource.error} onRetry={() => void resource.refresh()} />
      )}
      {status && !status.enabled && (
        <Panel>
          <EmptyState title="Ingestion is off" icon={<PauseCircle aria-hidden className="size-6" />}>
            Merchant scores come from collected snapshots. Set{" "}
            <code className="figure">INGESTION_ENABLED=true</code> on the API to start collecting.
          </EmptyState>
        </Panel>
      )}

      {resource.data && status?.enabled && (
        <div className="grid gap-4 xl:grid-cols-3">
          <Panel className="xl:col-span-2" title="Current counterparties" description="Best score first">
            <MerchantTable
              merchants={resource.data.merchants}
              selected={selected}
              onSelect={setSelected}
            />
          </Panel>
          <Panel title="History" description="Stored observations">
            {selected ? (
              <MerchantDetail key={selected} client={client} advertiserKey={selected} />
            ) : (
              <p className="text-xs text-fg-muted">Select a counterparty to see its stored history.</p>
            )}
          </Panel>
        </div>
      )}

      {resource.data && (
        <p className="text-right text-[11px] text-fg-subtle">
          Last updated {formatDateTime(resource.updatedAt)}
          {resource.status === "error" && (
            <span className="text-warning"> · refresh failed, showing previous result</span>
          )}
        </p>
      )}
    </div>
  );
}

function MerchantTable({
  merchants,
  selected,
  onSelect,
}: {
  merchants: MerchantSummaryView[];
  selected: string | null;
  onSelect: (key: string) => void;
}) {
  if (merchants.length === 0) {
    return <EmptyState title="No counterparties yet">No fresh snapshot lists a counterparty.</EmptyState>;
  }
  return (
    <div {...scrollRegion("Counterparties")}>
      <table className="w-full min-w-[40rem] text-left text-xs">
        <caption className="sr-only">Counterparties with reliability scores</caption>
        <thead>
          <tr className="border-b border-border text-[10.5px] uppercase tracking-wider text-fg-subtle">
            <th scope="col" className="py-1.5 pr-2 font-medium">Pseudonym</th>
            <th scope="col" className="py-1.5 pr-2 font-medium">Grade</th>
            <th scope="col" className="py-1.5 pr-2 text-right font-medium">Score</th>
            <th scope="col" className="py-1.5 pr-2 text-right font-medium">Completion</th>
            <th scope="col" className="py-1.5 pr-2 text-right font-medium">Feedback</th>
            <th scope="col" className="py-1.5 pr-2 text-right font-medium">Orders 30d</th>
            <th scope="col" className="py-1.5 pr-2 font-medium">Rails</th>
          </tr>
        </thead>
        <tbody>
          {merchants.map((m) => (
            <tr
              key={m.advertiser_key}
              className={`border-b border-border/50 last:border-0 ${selected === m.advertiser_key ? "bg-accent-muted" : ""}`}
            >
              <td className="py-1.5 pr-2">
                <button
                  type="button"
                  onClick={() => onSelect(m.advertiser_key)}
                  aria-pressed={selected === m.advertiser_key}
                  className="figure text-accent hover:underline"
                  title={m.advertiser_key}
                >
                  {m.advertiser_key.slice(0, 8)}
                </button>
                {m.is_merchant && (
                  <Badge tone="info" className="ml-1.5">
                    Merchant
                  </Badge>
                )}
              </td>
              <td className="py-1.5 pr-2">
                <Badge tone={GRADE_TONE[m.score.grade]}>{m.score.grade}</Badge>
                {m.score.low_history && (
                  <span className="ml-1 text-[10.5px] text-warning" title="Fewer than 20 orders in 30 days">
                    low history
                  </span>
                )}
              </td>
              <td className="figure py-1.5 pr-2 text-right">{formatDecimal(m.score.score, { minFractionDigits: 2 })}</td>
              <td className="figure py-1.5 pr-2 text-right">{formatRatioAsPercent(m.month_completion_ratio)}</td>
              <td className="figure py-1.5 pr-2 text-right">{formatRatioAsPercent(m.positive_feedback_ratio)}</td>
              <td className="figure py-1.5 pr-2 text-right">{m.month_order_count ?? "—"}</td>
              <td className="py-1.5 pr-2 text-fg-muted">{m.payment_method_ids.join(", ")}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function MerchantDetail({ client, advertiserKey }: { client: ApiClient; advertiserKey: string }) {
  const loader = useCallback(
    async (signal: AbortSignal) => (await client.merchant(advertiserKey, { signal })).data,
    [client, advertiserKey],
  );
  const detail = useApiResource(loader);
  if (detail.status === "loading") return <LoadingState rows={3} />;
  if (detail.status === "error" && !detail.data) {
    return <ErrorState error={detail.error} onRetry={() => void detail.refresh()} />;
  }
  const d = detail.data;
  if (!d) return null;
  return (
    <div className="space-y-3">
      <p className="figure break-all text-[11px] text-fg-muted">{d.advertiser_key}</p>
      <dl className="grid grid-cols-2 gap-3">
        <Stat label="Grade" value={<Badge tone={GRADE_TONE[d.score.grade]}>{d.score.grade}</Badge>} hint={`score ${d.score.score}`} />
        <Stat label="Days observed" value={d.days_observed} hint={`of ${d.history_window_days}`} />
        <Stat label="Ad observations" value={d.ad_observations} hint={`${d.snapshots} snapshots`} />
        <Stat label="Orders 30d" value={d.month_order_count ?? "—"} />
        <Stat label="First seen" value={formatDateTime(d.first_seen_at)} />
        <Stat label="Last seen" value={formatDateTime(d.last_seen_at)} />
      </dl>
      <p className="text-[11px] text-fg-subtle">
        Sides: {d.directions.map(humanize).join(", ")} · rails: {d.payment_method_ids.join(", ")}
        {d.score.incomplete && " · some statistics were not reported (counted as 0)"}
      </p>
    </div>
  );
}
