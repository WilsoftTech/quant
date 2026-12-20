import type { ReactNode } from "react";

import type { DataMode } from "@/types/api";

export type Tone = "neutral" | "accent" | "info" | "positive" | "negative" | "warning";

const TONES: Record<Tone, string> = {
  neutral: "border-border bg-surface text-fg-muted",
  accent: "border-accent/40 bg-accent-muted text-accent",
  info: "border-info/40 bg-info-muted text-info",
  positive: "border-positive/40 bg-positive-muted text-positive",
  negative: "border-negative/40 bg-negative-muted text-negative",
  warning: "border-warning/40 bg-warning-muted text-warning",
};

export function Badge({
  tone = "neutral",
  children,
  dot = false,
  className = "",
  title,
}: {
  tone?: Tone;
  children: ReactNode;
  dot?: boolean;
  className?: string;
  title?: string;
}) {
  return (
    <span
      title={title}
      className={`inline-flex items-center gap-1.5 rounded-sm border px-2 py-0.5 font-mono text-[11px] font-medium uppercase tracking-wider whitespace-nowrap ${TONES[tone]} ${className}`}
    >
      {dot && <span aria-hidden className="size-1.5 rounded-full bg-current" />}
      {children}
    </span>
  );
}

/**
 * Every place that shows market data shows its mode. MOCK is labelled as simulation data in
 * the warning tone so it can never be mistaken for live prices.
 */
export function DataModeBadge({ mode }: { mode: DataMode }) {
  return mode === "MOCK" ? (
    <Badge tone="warning" dot title="Deterministic simulation data. Not real market information.">
      Simulation data
    </Badge>
  ) : (
    <Badge tone="accent" dot title="Data from a live provider.">
      Live data
    </Badge>
  );
}
