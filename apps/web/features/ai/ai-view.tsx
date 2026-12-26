"use client";

import { BrainCircuit } from "lucide-react";
import { useCallback, type ReactNode } from "react";

import { Badge, DataModeBadge } from "@/components/ui/badge";
import { Panel, Stat } from "@/components/ui/panel";
import { scrollRegion } from "@/components/ui/scroll-region";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/states";
import { useApiResource } from "@/hooks/use-api-resource";
import { apiClient, type ApiClient } from "@/lib/api/client";
import { formatDateTime, formatDecimal, humanize } from "@/lib/format";
import type { AIOutputView, AIStatusView, AnomalyView, FactView } from "@/types/api";

/** Commentary is generated hours apart and anomalies once an hour: poll slowly. */
const REFRESH_MS = 120_000;
const TH = "py-1.5 pr-3 font-medium";
const HEAD_ROW = "border-b border-border text-[10.5px] uppercase tracking-wider text-fg-subtle";

export function AiBadge() {
  return (
    <Badge tone="info" dot title="Written by a language model from stored facts. Not financial advice.">
      AI-generated
    </Badge>
  );
}

function StatisticalBadge() {
  return (
    <Badge tone="neutral" title="Robust statistics on stored snapshots. No language model is involved.">
      Statistical · no AI
    </Badge>
  );
}

function StatusPanel({ status }: { status: AIStatusView }) {
  const usage =
    status.requests_today === null
      ? "—"
      : `${status.requests_today} of ${status.max_requests_per_day} calls · ${formatDecimal(String(status.tokens_today ?? 0), { maxFractionDigits: 0 })} of ${formatDecimal(String(status.max_tokens_per_day), { maxFractionDigits: 0 })} tokens`;
  return (
    <Panel title="Status" description={status.data_sharing}>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        {status.enabled ? <Badge tone="positive">AI on</Badge> : <Badge tone="neutral">AI off</Badge>}
        {status.local ? (
          <Badge tone="accent" title="Prompts stay on this host or network.">
            Local · {status.destination}
          </Badge>
        ) : (
          <Badge tone="warning" title="Aggregated facts are sent to a cloud provider when AI is on.">
            Cloud · {status.destination}
          </Badge>
        )}
        {status.anomaly_detection_enabled ? (
          <Badge tone="positive">Anomaly detection on</Badge>
        ) : (
          <Badge tone="neutral">Anomaly detection off</Badge>
        )}
        {status.last_error && <Badge tone="negative">Last call: {status.last_error}</Badge>}
      </div>
      <dl className="grid grid-cols-2 gap-4 sm:grid-cols-4">
        <Stat label="Model" value={status.model ? `${status.provider}/${status.model}` : "Not set"} />
        <Stat label="Used today" value={usage} />
        <Stat
          label="Commentary"
          value={status.commentary_interval_hours ? `Every ${status.commentary_interval_hours} h` : "On demand"}
          hint={`Facts from the last ${status.window_hours} h`}
        />
        <Stat
          label="Anomaly threshold"
          value={`Score ≥ ${status.anomaly_threshold}`}
          hint={`Baseline ${status.anomaly_baseline_days} days${status.last_detected_hour ? ` · last hour ${formatDateTime(status.last_detected_hour)}` : ""}`}
        />
      </dl>
    </Panel>
  );
}

function series(a: AnomalyView): string {
  if (a.buy_method && a.sell_method) return `Buy ${a.buy_method} → sell ${a.sell_method}`;
  const side = a.direction === "USER_BUYS_ASSET" ? "buy" : "sell";
  return `${a.payment_method_id ?? ""} · ${side}`;
}

function AnomalyTable({ items }: { items: AnomalyView[] }) {
  if (items.length === 0) {
    return (
      <EmptyState title="No anomalies">
        <p>No stored hour was unusual for its series in this window.</p>
      </EmptyState>
    );
  }
  return (
    <div {...scrollRegion("Anomalies")}>
      <table className="w-full text-left text-sm">
        <caption className="sr-only">Statistically unusual hours, newest first</caption>
        <thead>
          <tr className={HEAD_ROW}>
            <th scope="col" className={TH}>Hour</th>
            <th scope="col" className={TH}>Kind</th>
            <th scope="col" className={TH}>Series</th>
            <th scope="col" className={`${TH} text-right`}>Value</th>
            <th scope="col" className={`${TH} text-right`}>Usual (median)</th>
            <th scope="col" className={`${TH} text-right`}>Score</th>
            <th scope="col" className={TH}>Severity</th>
          </tr>
        </thead>
        <tbody>
          {items.map((a) => (
            <tr key={a.id} className="border-b border-border/60 last:border-0">
              <td className="figure py-1.5 pr-3">{formatDateTime(a.bucket_start)}</td>
              <td className="py-1.5 pr-3">{humanize(a.kind)}</td>
              <td className="py-1.5 pr-3">{series(a)}</td>
              <td className="figure py-1.5 pr-3 text-right">{formatDecimal(a.value, { maxFractionDigits: 4 })}</td>
              <td className="figure py-1.5 pr-3 text-right">
                {formatDecimal(a.baseline_median, { maxFractionDigits: 4 })}
              </td>
              <td className="figure py-1.5 pr-3 text-right">{formatDecimal(a.score, { maxFractionDigits: 1 })}</td>
              <td className="py-1.5 pr-3">
                <Badge tone={a.severity === "HIGH" ? "negative" : "warning"}>{humanize(a.severity)}</Badge>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function FactList({ facts }: { facts: FactView[] }) {
  if (facts.length === 0) return null;
  return (
    <details className="mt-2 text-xs text-fg-muted">
      <summary className="cursor-pointer">Sources: {facts.length} cited fact(s)</summary>
      <ul className="mt-1 space-y-1 pl-1">
        {facts.map((f) => (
          <li key={f.id}>
            <span className="figure text-fg-subtle">[{f.id}]</span> {f.label}:{" "}
            <span className="figure text-fg">
              {f.value}
              {f.unit ? ` ${f.unit}` : ""}
            </span>{" "}
            <span className="figure text-fg-subtle">← {f.sources.map((s) => s.ref).join(", ")}</span>
          </li>
        ))}
      </ul>
    </details>
  );
}

function OutputCard({ item }: { item: AIOutputView }) {
  return (
    <article className="rounded-md border border-border p-3" aria-label={`${humanize(item.kind)} ${formatDateTime(item.created_at)}`}>
      <div className="mb-2 flex flex-wrap items-center gap-2 text-xs text-fg-subtle">
        <AiBadge />
        <DataModeBadge mode={item.data_mode} />
        {item.status === "NOT_IN_DATA" && <Badge tone="neutral">Not in the data</Badge>}
        <span>{formatDateTime(item.created_at)}</span>
        <span>
          {item.provider}/{item.model} ({item.local ? "local" : "cloud"})
        </span>
      </div>
      {item.question && <p className="mb-1 text-sm font-medium text-fg">Q: {item.question}</p>}
      <p className="text-sm text-fg">{item.text}</p>
      <FactList facts={item.facts} />
    </article>
  );
}

function OutputList({ items, empty }: { items: AIOutputView[]; empty: ReactNode }) {
  if (items.length === 0) return <>{empty}</>;
  return (
    <div className="space-y-3">
      {items.map((item) => (
        <OutputCard key={item.id} item={item} />
      ))}
    </div>
  );
}

export function AiView({ client = apiClient }: { client?: ApiClient }) {
  const statusLoader = useCallback(async (signal: AbortSignal) => (await client.aiStatus({ signal })).data, [client]);
  const commentaryLoader = useCallback(
    async (signal: AbortSignal) => (await client.aiOutputs("COMMENTARY", 5, { signal })).data,
    [client],
  );
  const answerLoader = useCallback(
    async (signal: AbortSignal) => (await client.aiOutputs("ANSWER", 10, { signal })).data,
    [client],
  );
  const anomalyLoader = useCallback(async (signal: AbortSignal) => (await client.aiAnomalies(72, { signal })).data, [client]);
  const status = useApiResource(statusLoader, { intervalMs: REFRESH_MS });
  const commentary = useApiResource(commentaryLoader, { intervalMs: REFRESH_MS });
  const answers = useApiResource(answerLoader, { intervalMs: REFRESH_MS });
  const anomalies = useApiResource(anomalyLoader, { intervalMs: REFRESH_MS });

  return (
    <div className="mx-auto max-w-7xl space-y-6">
      <header className="flex flex-wrap items-center gap-3">
        <BrainCircuit aria-hidden className="size-6 text-accent" />
        <h1 className="font-display text-2xl font-semibold tracking-tight">AI Intelligence</h1>
        <AiBadge />
      </header>
      <p className="text-sm text-fg-muted">
        Anomalies come from robust statistics on stored snapshots. Commentary and answers are written by a language
        model from a sheet of facts the system already computed: every number shown is copied from a cited fact and
        checked, and text that fails the check is never shown. AI output is not financial advice and cannot trigger an
        alert, a trade or any change.
      </p>

      {status.status === "loading" && !status.data && <LoadingState label="Loading AI status" />}
      {status.error && <ErrorState error={status.error} onRetry={status.refresh} />}
      {status.data && <StatusPanel status={status.data} />}

      <Panel title="Anomalies" description="Unusual hours in the last 72 hours, newest first" actions={<StatisticalBadge />}>
        {anomalies.status === "loading" && !anomalies.data && <LoadingState label="Loading anomalies" />}
        {anomalies.error && <ErrorState error={anomalies.error} onRetry={anomalies.refresh} />}
        {anomalies.data && <AnomalyTable items={anomalies.data} />}
      </Panel>

      <Panel title="Market commentary" description="Latest verified commentary" actions={<AiBadge />}>
        {commentary.status === "loading" && !commentary.data && <LoadingState label="Loading commentary" />}
        {commentary.error && <ErrorState error={commentary.error} onRetry={commentary.refresh} />}
        {commentary.data && (
          <OutputList
            items={commentary.data}
            empty={
              <EmptyState title="No commentary yet">
                <p>
                  Turn AI on (AI_ENABLED) and set AI_COMMENTARY_INTERVAL_HOURS, or run{" "}
                  <code className="figure">python -m scripts.ai commentary</code>.
                </p>
              </EmptyState>
            }
          />
        )}
      </Panel>

      <Panel title="Questions and answers" description="Asked with the operator CLI; answered from cited facts only" actions={<AiBadge />}>
        {answers.status === "loading" && !answers.data && <LoadingState label="Loading answers" />}
        {answers.error && <ErrorState error={answers.error} onRetry={answers.refresh} />}
        {answers.data && (
          <OutputList
            items={answers.data}
            empty={
              <EmptyState title="No questions yet">
                <p>
                  Ask with <code className="figure">python -m scripts.ai ask &quot;How wide was the MTN to Airtel spread?&quot;</code>.
                  The web view is read-only.
                </p>
              </EmptyState>
            }
          />
        )}
      </Panel>
    </div>
  );
}
