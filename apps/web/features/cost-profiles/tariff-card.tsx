"use client";

import { ChevronDown, ExternalLink } from "lucide-react";
import { useCallback, useId, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Stat } from "@/components/ui/panel";
import { scrollRegion } from "@/components/ui/scroll-region";
import { ErrorState, LoadingState } from "@/components/ui/states";
import { useApiResource } from "@/hooks/use-api-resource";
import type { ApiClient } from "@/lib/api/client";
import { formatDateTime, formatDecimal } from "@/lib/format";
import type { TariffBracket, TariffVersionView, TariffView } from "@/types/api";

import {
  STATUS,
  chargeSummary,
  chargeText,
  deductionText,
  formatDate,
  serviceName,
  verifiedReview,
} from "./labels";
import { ReviewHistory, ReviewWorkflow } from "./review-workflow";

const HEADING = "text-[11px] font-medium uppercase tracking-wider text-fg-subtle";

export function TariffCard({ tariff, client }: { tariff: TariffView; client: ApiClient }) {
  const [open, setOpen] = useState(false);
  const detailsId = useId();
  const { latest } = tariff;
  const status = STATUS[latest.status];
  return (
    <article aria-label={latest.description} className="rounded-md border border-border bg-surface">
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
        aria-controls={detailsId}
        className="relative flex w-full flex-wrap items-center gap-x-4 gap-y-2 py-3 pl-4 pr-11 text-left hover:bg-surface-hover"
      >
        <span className="min-w-0 flex-1 basis-56">
          <span className="block text-sm font-medium text-fg">{serviceName(tariff.service)}</span>
          <span className="block text-xs text-fg-muted">{latest.description}</span>
        </span>
        <span className="figure text-xs text-fg-muted">
          {chargeSummary(latest)}
        </span>
        <Badge tone={status.tone} dot>
          {status.label}
        </Badge>
        <ChevronDown
          aria-hidden
          className={`absolute right-4 top-4 size-4 text-fg-subtle transition-transform ${open ? "rotate-180" : ""}`}
        />
      </button>
      {open && (
        <div id={detailsId} className="space-y-5 border-t border-border px-4 py-4">
          <TariffDetails tariff={tariff} client={client} />
        </div>
      )}
    </article>
  );
}

function TariffDetails({ tariff, client }: { tariff: TariffView; client: ApiClient }) {
  const { latest } = tariff;
  const review = verifiedReview(latest);
  return (
    <>
      {tariff.problem && (
        <p role="note" className="rounded-md border border-warning/40 bg-warning-muted px-3 py-2 text-xs text-fg-muted">
          <strong className="font-medium text-warning">Not usable.</strong> {tariff.problem.message}
        </p>
      )}

      <dl className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Stat label="Provider" value={<span className="font-sans">{tariff.provider}</span>} />
        <Stat
          label="Version"
          value={`${latest.version} of ${tariff.versions}`}
          hint={tariff.applied_version ? `version ${tariff.applied_version} applies` : "none applies"}
        />
        <Stat
          label="Verified"
          value={review ? formatDateTime(review.reviewed_at).slice(0, 11) : "never"}
          hint={review ? `check again by ${formatDate(review.reverify_by)}` : undefined}
        />
        <Stat
          label="Effective"
          value={formatDate(review?.effective_from ?? latest.published_effective_from)}
          hint={
            latest.published_effective_to
              ? `until ${formatDate(latest.published_effective_to)}`
              : "no end date stated"
          }
        />
      </dl>

      <section className="space-y-2">
        <h4 className={HEADING}>Charges</h4>
        <BracketTable version={latest} />
        <p className="text-xs text-fg-muted">
          {deductionText(latest)}.
          {latest.tax_inclusive === false && " The withdrawal tax is a separate charge."}
          {latest.tax_inclusive === true && " The withdrawal tax is included."}
        </p>
        {latest.zero_evidence && (
          <p className="text-xs text-fg-muted">Evidence that it is free: “{latest.zero_evidence}”</p>
        )}
      </section>

      <Evidence version={latest} />

      {latest.open_questions.length > 0 && (
        <section className="space-y-2">
          <h4 className={HEADING}>Open questions</h4>
          <ul className="list-disc space-y-1 pl-5 text-xs text-fg-muted">
            {latest.open_questions.map((question) => (
              <li key={question}>{question}</li>
            ))}
          </ul>
        </section>
      )}

      <ReviewWorkflow
        target={{
          key: tariff.key,
          version: latest.version,
          sha256: latest.content_sha256,
          gaps: latest.verification_gaps,
          hasEvidenceHash: latest.source.sha256 !== null,
          publishedFrom: latest.published_effective_from,
          kind: "tariff",
        }}
      />

      <section className="space-y-2">
        <h4 className={HEADING}>Revision history</h4>
        {/* A new version, review or status reloads the history; it is still fetched only once
            the card is opened. */}
        <RevisionHistory
          key={`${tariff.versions}:${latest.version}:${latest.status}:${latest.reviews.length}:${tariff.applied_version}`}
          tariffKey={tariff.key}
          client={client}
        />
      </section>
    </>
  );
}

function bracketRange(bracket: TariffBracket): string {
  const low = formatDecimal(bracket.min_amount);
  return bracket.max_amount === null ? `${low} and above` : `${low} – ${formatDecimal(bracket.max_amount)}`;
}

function BracketTable({ version }: { version: TariffVersionView }) {
  if (version.brackets.length === 0) {
    return (
      <p className="rounded-md border border-dashed border-border px-3 py-4 text-xs text-fg-muted">
        The source states no amount. The charge is unknown and is never treated as zero.
      </p>
    );
  }
  return (
    <div {...scrollRegion(`Charges of version ${version.version}`, "overflow-x-auto rounded-md border border-border")}>
      <table className="w-full text-xs">
        <caption className="sr-only">Charges of version {version.version} by amount</caption>
        <thead>
          <tr className="border-b border-border text-left text-fg-subtle">
            <th scope="col" className="px-3 py-2 font-medium">Amount ({version.amount_currency})</th>
            <th scope="col" className="px-3 py-2 text-right font-medium">Charge ({version.fee_currency})</th>
          </tr>
        </thead>
        <tbody>
          {version.brackets.map((bracket) => (
            <tr key={bracket.min_amount} className="border-b border-border/50 last:border-0">
              <th scope="row" className="figure px-3 py-1.5 text-left font-normal text-fg-muted">
                {bracketRange(bracket)}
              </th>
              <td className="figure px-3 py-1.5 text-right text-fg">{chargeText(bracket)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Evidence({ version }: { version: TariffVersionView }) {
  const { source } = version;
  const isLink = source.url.startsWith("https://");
  return (
    <section className="space-y-2 text-xs text-fg-muted">
      <h4 className={HEADING}>Evidence</h4>
      {isLink ? (
        <a
          href={source.url}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center gap-1.5 break-words font-medium text-accent hover:underline"
        >
          {source.title}
          <ExternalLink aria-hidden className="size-3.5 shrink-0" />
          <span className="sr-only">(opens in a new tab)</span>
        </a>
      ) : (
        <p className="font-medium text-fg">{source.title}</p>
      )}
      <p className="border-l-2 border-border-strong pl-3">{source.excerpt}</p>
      <p>
        Read on {formatDateTime(source.retrieved_at)}. Published: {formatDate(source.published_on)}.
      </p>
      <p className="figure break-all text-[11px] text-fg-subtle">
        evidence sha256 {source.sha256 ?? "not recorded"}
        <br />
        content sha256 {version.content_sha256}
      </p>
    </section>
  );
}

function RevisionHistory({ tariffKey, client }: { tariffKey: string; client: ApiClient }) {
  const loader = useCallback(
    async (signal: AbortSignal) => (await client.tariff(tariffKey, { signal })).data.history,
    [client, tariffKey],
  );
  const history = useApiResource(loader);
  if (history.status === "loading") return <LoadingState rows={2} label="Loading revisions" />;
  if (!history.data) {
    return history.error ? (
      <ErrorState error={history.error} onRetry={() => void history.refresh()} />
    ) : null;
  }
  const versions = history.data;
  return (
    <ol className="space-y-3">
      {versions.map((version) => (
        <li key={version.version} className="space-y-2 rounded-md border border-border px-3 py-2.5">
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="figure text-fg">Version {version.version}</span>
            <Badge tone={STATUS[version.status].tone}>{STATUS[version.status].label}</Badge>
            <span className="text-fg-muted">imported {formatDateTime(version.created_at)}</span>
          </div>
          <ReviewHistory reviews={version.reviews} />
          {version.version !== versions[0].version && (
            <details className="text-xs">
              <summary className="cursor-pointer text-accent">Charges of this version</summary>
              <div className="mt-2">
                <BracketTable version={version} />
              </div>
            </details>
          )}
        </li>
      ))}
    </ol>
  );
}
