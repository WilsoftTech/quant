"use client";

import { Wallet } from "lucide-react";
import { useCallback } from "react";

import { Badge, DataModeBadge } from "@/components/ui/badge";
import { Panel, Stat } from "@/components/ui/panel";
import { scrollRegion } from "@/components/ui/scroll-region";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/states";
import { useApiResource } from "@/hooks/use-api-resource";
import { apiClient, type ApiClient } from "@/lib/api/client";
import { formatDateTime, formatDecimal, formatRatioAsPercent } from "@/lib/format";
import type { AmountView, PortfolioView as Portfolio, ValuationView } from "@/types/api";

/** The books change only when the operator imports: refresh slowly so the database can sleep. */
const REFRESH_MS = 60_000;
const TH = "py-1.5 pr-3 font-medium";
const HEAD_ROW = "border-b border-border text-[10.5px] uppercase tracking-wider text-fg-subtle";

export function BooksBadge() {
  return (
    <Badge tone="accent" dot title="The operator's real books, from imported statements and order history.">
      Real books
    </Badge>
  );
}

function amounts(list: AmountView[]): string {
  if (list.length === 0) return "—";
  return list.map((a) => `${formatDecimal(a.amount, { maxFractionDigits: 8 })} ${a.currency}`).join(" · ");
}

function ValuationPanel({ valuation }: { valuation: ValuationView }) {
  const quote = valuation.quote;
  return (
    <div className="space-y-2 text-sm">
      <dl className="grid grid-cols-2 gap-4 sm:grid-cols-4">
        <Stat label={`${valuation.asset} held`} value={formatDecimal(valuation.quantity, { maxFractionDigits: 8 })} />
        <Stat
          label={`Value in ${valuation.fiat}`}
          value={valuation.value === null ? "Unknown" : formatDecimal(valuation.value, { maxFractionDigits: 0 })}
        />
        <Stat
          label="Bid used"
          value={quote ? formatDecimal(quote.price, { maxFractionDigits: 2 }) : "—"}
          hint={quote ? `${quote.payment_method}, lowest of ${quote.rails_considered} rail(s)` : undefined}
        />
        <Stat label="Observed" value={quote ? formatDateTime(quote.observed_at) : "—"} />
      </dl>
      <div className="flex flex-wrap items-center gap-2">
        {quote && <DataModeBadge mode={quote.data_mode} />}
        {valuation.state === "UNKNOWN" && <Badge tone="warning">Not valued</Badge>}
        {valuation.exceeds_visible_depth && (
          <Badge tone="warning" title="The holding is larger than the visible quantity of that rail.">
            Exceeds visible depth
          </Badge>
        )}
      </div>
      {valuation.reason && <p className="text-xs text-fg-muted">Why: {valuation.reason}.</p>}
    </div>
  );
}

function PortfolioBody({ data }: { data: Portfolio }) {
  return (
    <>
      <Panel title="Summary" description={`As of ${formatDateTime(data.as_of)}`}>
        <dl className="grid grid-cols-2 gap-4 sm:grid-cols-4">
          <Stat
            label={`Capital (${data.fiat})`}
            value={data.capital === null ? "Incomplete" : formatDecimal(data.capital, { maxFractionDigits: 0 })}
            hint={data.capital_complete ? "Every holding valued" : "A holding has no fresh price"}
          />
          <Stat
            label="Realised result"
            value={amounts(data.realised)}
            hint={`${data.closed_cycles} closed, ${data.open_cycles} open cycle(s)`}
          />
          <Stat label="Fees and commissions" value={amounts(data.costs)} />
          <Stat
            label="Unreconciled (clearing)"
            value={amounts(data.clearing)}
            hint="Orders and statement lines not matched yet"
          />
        </dl>
      </Panel>

      <Panel title="Holdings" description="Asset accounts and their share of the valued capital">
        {data.holdings.length === 0 ? (
          <EmptyState title="No accounts yet">
            <p>Import the chart of accounts and post opening balances with the ledger CLI.</p>
          </EmptyState>
        ) : (
          <div {...scrollRegion("Holdings")}>
            <table className="w-full text-left text-sm">
              <caption className="sr-only">Holdings per account</caption>
              <thead>
                <tr className={HEAD_ROW}>
                  <th scope="col" className={TH}>Account</th>
                  <th scope="col" className={`${TH} text-right`}>Balance</th>
                  <th scope="col" className={`${TH} text-right`}>Value ({data.fiat})</th>
                  <th scope="col" className={`${TH} text-right`}>Share</th>
                </tr>
              </thead>
              <tbody>
                {data.holdings.map((h) => (
                  <tr key={h.account} className="border-b border-border/60 last:border-0">
                    <th scope="row" className="py-1.5 pr-3 font-normal">
                      <span className="block text-fg">{h.name}</span>
                      <span className="figure text-[11px] text-fg-subtle">{h.account}</span>
                    </th>
                    <td className="figure py-1.5 pr-3 text-right">
                      {formatDecimal(h.balance, { maxFractionDigits: 8 })} {h.currency}
                    </td>
                    <td className="figure py-1.5 pr-3 text-right">
                      {h.value === null ? (
                        <span className="text-fg-subtle">Unknown</span>
                      ) : (
                        formatDecimal(h.value, { maxFractionDigits: 0 })
                      )}
                    </td>
                    <td className="figure py-1.5 pr-3 text-right">
                      {h.share === null ? "—" : formatRatioAsPercent(h.share)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>

      <Panel title="Valuation" description={data.valuation_policy}>
        {data.valuations.length === 0 ? (
          <p className="text-sm text-fg-muted">No asset holding to value.</p>
        ) : (
          <div className="space-y-4">
            {data.valuations.map((v) => (
              <ValuationPanel key={v.asset} valuation={v} />
            ))}
          </div>
        )}
      </Panel>

      <Panel title="Limitations">
        <ul className="list-disc space-y-1 pl-5 text-xs text-fg-muted">
          {data.limitations.map((l) => (
            <li key={l}>{l}</li>
          ))}
        </ul>
      </Panel>
    </>
  );
}

export function PortfolioView({ client = apiClient }: { client?: ApiClient }) {
  const loader = useCallback(async (signal: AbortSignal) => (await client.portfolio({ signal })).data, [client]);
  const resource = useApiResource(loader, { intervalMs: REFRESH_MS });

  return (
    <div className="mx-auto max-w-7xl space-y-6">
      <header className="flex flex-wrap items-center gap-3">
        <Wallet aria-hidden className="size-6 text-accent" />
        <h1 className="font-display text-2xl font-semibold tracking-tight">Portfolio</h1>
        <BooksBadge />
      </header>
      <p className="text-sm text-fg-muted">
        Balances from the double-entry ledger: opening balances, Binance P2P orders and imported
        mobile-money and bank statements. USDT is valued at the price you could sell it for now, from
        fresh market snapshots only; without one its value is unknown. Nothing here can move money.
      </p>
      {resource.status === "loading" && !resource.data && <LoadingState label="Loading portfolio" />}
      {resource.error && <ErrorState error={resource.error} onRetry={resource.refresh} />}
      {resource.data && <PortfolioBody data={resource.data} />}
    </div>
  );
}
