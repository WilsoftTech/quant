"use client";

import { ListOrdered } from "lucide-react";
import { useCallback, useState } from "react";

import { Badge, type Tone } from "@/components/ui/badge";
import { Panel, Stat } from "@/components/ui/panel";
import { scrollRegion } from "@/components/ui/scroll-region";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/states";
import { BooksBadge } from "@/features/portfolio/portfolio-view";
import { useApiResource } from "@/hooks/use-api-resource";
import { apiClient, type ApiClient } from "@/lib/api/client";
import { compareDecimal } from "@/lib/decimal";
import { formatDateTime, formatDecimal, humanize } from "@/lib/format";
import type {
  AmountView,
  CycleView,
  EntryListView,
  ReconciliationExceptionKind,
  ReconciliationView,
  RecordView,
  TrialBalanceView,
} from "@/types/api";

const REFRESH_MS = 60_000;
const ENTRY_LIMIT = 100;
const TH = "py-1.5 pr-3 font-medium";
const HEAD_ROW = "border-b border-border text-[10.5px] uppercase tracking-wider text-fg-subtle";

const EXCEPTION_TONE: Record<ReconciliationExceptionKind, Tone> = {
  ORDER_WITHOUT_STATEMENT_LINE: "warning",
  STATEMENT_LINE_WITHOUT_ORDER: "warning",
  UNMAPPED_PAYMENT_METHOD: "negative",
  ORDER_NOT_POSTED: "negative",
};

function amounts(list: AmountView[]): string {
  if (list.length === 0) return "—";
  return list.map((a) => `${formatDecimal(a.amount, { maxFractionDigits: 8 })} ${a.currency}`).join(" · ");
}

/** A signed amount; the sign is in the text, colour only repeats it. */
function Signed({ value, currency }: { value: string; currency: string }) {
  const sign = compareDecimal(value, "0");
  return (
    <span className={sign < 0 ? "text-negative" : ""}>
      {formatDecimal(value, { maxFractionDigits: 8 })} {currency}
    </span>
  );
}

function recordLabel(r: RecordView): string {
  if (r.kind === "BINANCE_ORDER") return `Binance ${r.side ?? ""} · ${r.payment_method ?? "unknown rail"}`;
  return `Statement · ${r.account ?? ""}`;
}

function TrialBalancePanel({ data }: { data: TrialBalanceView }) {
  return (
    <Panel
      title="Trial balance"
      description="Sum of every posting per currency. Each must be exactly zero."
      actions={
        <Badge tone={data.balanced ? "positive" : "negative"} dot>
          {data.balanced ? "Balanced" : "Not balanced"}
        </Badge>
      }
    >
      <dl className="grid grid-cols-2 gap-4 sm:grid-cols-4">
        {data.currencies.length === 0 && <Stat label="Postings" value="None yet" />}
        {data.currencies.map((c) => (
          <Stat key={c.currency} label={c.currency} value={formatDecimal(c.total)} hint={c.balanced ? "Balanced" : "Off"} />
        ))}
      </dl>
    </Panel>
  );
}

function ReconciliationPanel({ data }: { data: ReconciliationView }) {
  return (
    <Panel
      title="Reconciliation"
      description={`Binance orders against statement lines: exact amount, opposite direction, within ${data.rules.window_minutes} min`}
    >
      <dl className="mb-4 grid grid-cols-2 gap-4 sm:grid-cols-5">
        <Stat label="Orders" value={data.orders} />
        <Stat label="Statement lines" value={data.lines} />
        <Stat label="Matched" value={data.matched} />
        <Stat label="Open" value={data.open} hint={data.open === 0 ? "Nothing to explain" : "Explain with the CLI"} />
        <Stat label="Clearing" value={amounts(data.clearing)} />
      </dl>
      {data.unrecorded_matches > 0 && (
        <p className="mb-3 text-xs text-warning">
          {data.unrecorded_matches} match(es) found but not stored yet: run the reconcile command.
        </p>
      )}
      {data.open_items.length === 0 ? (
        <EmptyState title="No open exceptions">
          <p>Every stored order and statement line is matched or explained.</p>
        </EmptyState>
      ) : (
        <div {...scrollRegion("Open exceptions")}>
          <table className="w-full text-left text-sm">
            <caption className="sr-only">Open reconciliation exceptions</caption>
            <thead>
              <tr className={HEAD_ROW}>
                <th scope="col" className={TH}>When</th>
                <th scope="col" className={TH}>Record</th>
                <th scope="col" className={`${TH} text-right`}>Amount</th>
                <th scope="col" className={TH}>Exception</th>
                <th scope="col" className={TH}>Record id</th>
              </tr>
            </thead>
            <tbody>
              {data.open_items.map((item) => (
                <tr key={item.record.id} className="border-b border-border/60 last:border-0">
                  <td className="figure py-1.5 pr-3">{formatDateTime(item.record.occurred_at)}</td>
                  <td className="py-1.5 pr-3">{recordLabel(item.record)}</td>
                  <td className="figure py-1.5 pr-3 text-right">
                    <Signed value={item.record.amount} currency={item.record.currency} />
                  </td>
                  <td className="py-1.5 pr-3">
                    <Badge tone={EXCEPTION_TONE[item.kind]}>{humanize(item.kind)}</Badge>
                    {item.detail && <span className="ml-2 text-xs text-fg-muted">{humanize(item.detail)}</span>}
                  </td>
                  <td className="figure py-1.5 pr-3 text-[11px] text-fg-subtle">{item.record.id}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {data.explanations.length > 0 && (
        <div className="mt-4">
          <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-fg-subtle">Explained</h3>
          <ul className="space-y-1 text-sm">
            {data.explanations.map((x) => (
              <li key={x.record.id}>
                <span className="figure">{formatDateTime(x.record.occurred_at)}</span> · {recordLabel(x.record)} ·{" "}
                <Signed value={x.record.amount} currency={x.record.currency} /> · {x.note}
                {x.reclass_entry_key && <span className="text-fg-muted"> (reclassified)</span>}
              </li>
            ))}
          </ul>
        </div>
      )}
    </Panel>
  );
}

function CyclesPanel({ cycles }: { cycles: CycleView[] }) {
  return (
    <Panel title="Trade cycles" description="Realised only when every unit bought was sold">
      {cycles.length === 0 ? (
        <p className="text-sm text-fg-muted">No cycle grouped yet.</p>
      ) : (
        <div {...scrollRegion("Trade cycles")}>
          <table className="w-full text-left text-sm">
            <caption className="sr-only">Trade cycles</caption>
            <thead>
              <tr className={HEAD_ROW}>
                <th scope="col" className={TH}>Cycle</th>
                <th scope="col" className={TH}>State</th>
                <th scope="col" className={`${TH} text-right`}>Realised</th>
                <th scope="col" className={`${TH} text-right`}>Left over</th>
                <th scope="col" className={`${TH} text-right`}>Costs</th>
              </tr>
            </thead>
            <tbody>
              {cycles.map((c) => (
                <tr key={c.key} className="border-b border-border/60 last:border-0">
                  <th scope="row" className="py-1.5 pr-3 font-normal">
                    <span className="block">{c.key}</span>
                    <span className="text-xs text-fg-muted">{c.description}</span>
                  </th>
                  <td className="py-1.5 pr-3">
                    <Badge tone={c.state === "CLOSED" ? "positive" : "info"}>{humanize(c.state)}</Badge>
                  </td>
                  <td className="figure py-1.5 pr-3 text-right">{amounts(c.realised)}</td>
                  <td className="figure py-1.5 pr-3 text-right">{amounts(c.residual)}</td>
                  <td className="figure py-1.5 pr-3 text-right">{amounts(c.costs)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
  );
}

function JournalPanel({
  data,
  accounts,
  account,
  onAccount,
}: {
  data: EntryListView | undefined;
  accounts: string[];
  account: string | null;
  onAccount: (value: string | null) => void;
}) {
  return (
    <Panel
      title="Journal"
      description={data ? `${data.entries.length} of ${data.total} entries, newest first` : "Entries, newest first"}
      actions={
        <label className="flex items-center gap-2 text-xs text-fg-muted">
          Account
          <select
            className="rounded-md border border-border bg-surface px-2 py-1 text-xs text-fg"
            value={account ?? ""}
            onChange={(event) => onAccount(event.target.value || null)}
          >
            <option value="">All accounts</option>
            {accounts.map((code) => (
              <option key={code} value={code}>
                {code}
              </option>
            ))}
          </select>
        </label>
      }
    >
      {!data ? (
        <LoadingState label="Loading journal" />
      ) : data.entries.length === 0 ? (
        <EmptyState title="No entries">
          <p>Post opening balances, sync Binance orders or import a statement with the ledger CLI.</p>
        </EmptyState>
      ) : (
        <div {...scrollRegion("Journal entries")}>
          <table className="w-full text-left text-sm">
            <caption className="sr-only">Journal entries and their postings</caption>
            <thead>
              <tr className={HEAD_ROW}>
                <th scope="col" className={TH}>When</th>
                <th scope="col" className={TH}>Entry</th>
                <th scope="col" className={TH}>Postings</th>
              </tr>
            </thead>
            <tbody>
              {data.entries.map((e) => (
                <tr key={e.id} className="border-b border-border/60 align-top last:border-0">
                  <td className="figure py-2 pr-3 whitespace-nowrap">{formatDateTime(e.occurred_at)}</td>
                  <td className="py-2 pr-3">
                    <span className="block">{e.description}</span>
                    <span className="mt-0.5 flex flex-wrap items-center gap-1.5">
                      <Badge tone="neutral">{humanize(e.source)}</Badge>
                      {e.reversed_by && <Badge tone="warning">Reversed</Badge>}
                      {e.cycle && <Badge tone="info">Cycle {e.cycle}</Badge>}
                      <span className="figure text-[11px] text-fg-subtle">{e.key}</span>
                    </span>
                  </td>
                  <td className="py-2 pr-3">
                    <ul className="space-y-0.5">
                      {e.postings.map((p, i) => (
                        <li key={i} className="figure flex justify-between gap-4 text-xs">
                          <span>{p.account}</span>
                          <Signed value={p.amount} currency={p.currency} />
                        </li>
                      ))}
                    </ul>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
  );
}

export function TransactionsView({ client = apiClient }: { client?: ApiClient }) {
  const [account, setAccount] = useState<string | null>(null);

  const trialLoader = useCallback(async (signal: AbortSignal) => (await client.trialBalance({ signal })).data, [client]);
  const trial = useApiResource(trialLoader, { intervalMs: REFRESH_MS });
  const recLoader = useCallback(async (signal: AbortSignal) => (await client.reconciliation({ signal })).data, [client]);
  const rec = useApiResource(recLoader, { intervalMs: REFRESH_MS });
  const cycleLoader = useCallback(async (signal: AbortSignal) => (await client.ledgerCycles({ signal })).data, [client]);
  const cycles = useApiResource(cycleLoader, { intervalMs: REFRESH_MS });
  const entryLoader = useCallback(
    async (signal: AbortSignal) => ({
      account,
      list: (await client.ledgerEntries(account, ENTRY_LIMIT, { signal })).data,
    }),
    [client, account],
  );
  const entries = useApiResource(entryLoader, { intervalMs: REFRESH_MS });
  const entryList = entries.data?.account === account ? entries.data.list : undefined;

  return (
    <div className="mx-auto max-w-7xl space-y-6">
      <header className="flex flex-wrap items-center gap-3">
        <ListOrdered aria-hidden className="size-6 text-accent" />
        <h1 className="font-display text-2xl font-semibold tracking-tight">Transactions</h1>
        <BooksBadge />
      </header>
      <p className="text-sm text-fg-muted">
        The double-entry ledger of your real activity. Every entry balances per currency and is never
        edited: corrections are reversing entries. Imports, reconciliation and explanations are done
        with the operator CLI; this page only reads. Personal details from statements are stored
        encrypted and never shown here.
      </p>

      {trial.error && !trial.data ? (
        <ErrorState error={trial.error} onRetry={trial.refresh} />
      ) : trial.data ? (
        <TrialBalancePanel data={trial.data} />
      ) : (
        <LoadingState label="Loading trial balance" />
      )}

      {rec.error && !rec.data ? (
        <ErrorState title="Unable to load reconciliation" error={rec.error} onRetry={rec.refresh} />
      ) : rec.data ? (
        <ReconciliationPanel data={rec.data} />
      ) : (
        <LoadingState label="Loading reconciliation" />
      )}

      {cycles.data && <CyclesPanel cycles={cycles.data} />}

      {entries.error && !entryList ? (
        <ErrorState title="Unable to load the journal" error={entries.error} onRetry={entries.refresh} />
      ) : (
        <JournalPanel
          data={entryList}
          accounts={trial.data?.accounts.map((a) => a.code) ?? []}
          account={account}
          onAccount={setAccount}
        />
      )}
    </div>
  );
}
