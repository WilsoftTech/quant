import { formatDateTime } from "@/lib/format";
import type { CostReview } from "@/types/api";

import { formatDate } from "./labels";

/** First characters of a content hash the CLI needs to see repeated. */
const HASH_PREFIX = 12;

export interface ReviewTarget {
  key: string;
  version: number;
  sha256: string;
  gaps: string[];
  /** False: the source has no recorded hash, so the reviewer must attach the evidence. */
  hasEvidenceHash: boolean;
  publishedFrom: string | null;
  kind: "tariff" | "profile";
}

function command(action: "verify" | "reject", target: ReviewTarget): string {
  const base = `uv run python -m scripts.cost_profiles ${action} ${target.key} --version ${target.version} --sha256 ${target.sha256.slice(0, HASH_PREFIX)} --reviewer "YOUR NAME"`;
  if (action === "reject") return `${base} --note "WHY"`;
  const evidence = target.hasEvidenceHash ? "" : ' --evidence-file "SAVED PAGE OR SCREENSHOT"';
  return `${base} --effective-from ${target.publishedFrom ?? "YYYY-MM-DD"} --reverify-days 90${evidence} --note "WHAT YOU COMPARED"`;
}

function Command({ label, text }: { label: string; text: string }) {
  return (
    <div>
      <p className="mb-1 text-[11px] font-medium text-fg-muted">{label}</p>
      <pre
        aria-label={label}
        className="figure whitespace-pre-wrap break-words rounded-md border border-border bg-bg px-3 py-2 text-[11px] text-fg"
      >
        {text}
      </pre>
    </div>
  );
}

/**
 * The manual review of one exact version. Decisions are recorded on the server by the operator
 * CLI: the API has no authentication yet, so a button here would let anyone approve a tariff.
 */
export function ReviewWorkflow({ target }: { target: ReviewTarget }) {
  const blocked = target.gaps.length > 0;
  const steps =
    target.kind === "tariff"
      ? [
          "Open the source and confirm it is the provider's current, official tariff.",
          "Compare every bracket, currency and tax statement with the table above.",
          "Settle each open question. If anything differs, import a corrected version instead.",
          "Record your decision on the server, in services/api.",
        ]
      : [
          "Check that every route describes what you really do with the money.",
          "Check the capital ceiling, the limits you accept and your safety buffers.",
          "Record your decision on the server, in services/api.",
        ];
  return (
    <section aria-label={`Review ${target.key} version ${target.version}`} className="space-y-3">
      <h4 className="text-[11px] font-medium uppercase tracking-wider text-fg-subtle">
        Manual review
      </h4>
      <ol className="list-decimal space-y-1 pl-5 text-xs text-fg-muted">
        {steps.map((step) => (
          <li key={step}>{step}</li>
        ))}
      </ol>
      {blocked ? (
        <div className="rounded-md border border-warning/40 bg-warning-muted px-3 py-2 text-xs text-fg-muted">
          <p className="font-medium text-warning">This version cannot be verified</p>
          <ul className="mt-1 list-disc space-y-0.5 pl-4">
            {target.gaps.map((gap) => (
              <li key={gap}>{gap}</li>
            ))}
          </ul>
          <p className="mt-1">Find official evidence, complete the TOML file and import it again.</p>
        </div>
      ) : (
        <Command label="To verify" text={command("verify", target)} />
      )}
      <Command label="To reject or revoke" text={command("reject", target)} />
    </section>
  );
}

export function ReviewHistory({ reviews }: { reviews: CostReview[] }) {
  if (reviews.length === 0) return <p className="text-xs text-fg-muted">Nobody has reviewed this version.</p>;
  return (
    <ul className="space-y-1.5 text-xs text-fg-muted">
      {reviews.map((review) => (
        <li key={`${review.reviewed_at}:${review.decision}`}>
          <span className={review.decision === "VERIFIED" ? "text-positive" : "text-negative"}>
            {review.decision === "VERIFIED" ? "Verified" : "Rejected"}
          </span>{" "}
          by {review.reviewer} on {formatDateTime(review.reviewed_at)}
          {review.decision === "VERIFIED" && (
            <>
              , effective {formatDate(review.effective_from)}, check again by{" "}
              {formatDate(review.reverify_by)}
            </>
          )}
          . {review.note}
        </li>
      ))}
    </ul>
  );
}
