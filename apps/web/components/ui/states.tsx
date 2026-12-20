import { AlertTriangle, Inbox, RefreshCw } from "lucide-react";
import type { ReactNode } from "react";

import type { ApiError } from "@/lib/api/client";

export function LoadingState({ label = "Loading", rows = 3 }: { label?: string; rows?: number }) {
  return (
    <div role="status" aria-live="polite" className="space-y-2">
      <span className="sr-only">{label}…</span>
      {Array.from({ length: rows }, (_, index) => (
        <div
          key={index}
          aria-hidden
          className="h-4 animate-pulse rounded-sm bg-surface"
          style={{ width: `${90 - index * 15}%` }}
        />
      ))}
    </div>
  );
}

export function ErrorState({
  title = "Unable to load data",
  error,
  onRetry,
}: {
  title?: string;
  error: ApiError;
  onRetry?: () => void;
}) {
  const hint =
    error.kind === "network" || error.kind === "timeout"
      ? "The backend API could not be reached. Check that it is running."
      : error.message;
  return (
    <div role="alert" className="flex flex-col items-start gap-3 rounded-md border border-negative/40 bg-negative-muted p-4">
      <div className="flex items-center gap-2 text-sm font-medium text-negative">
        <AlertTriangle aria-hidden className="size-4" />
        {title}
      </div>
      <p className="text-xs text-fg-muted">{hint}</p>
      {(error.code || error.requestId) && (
        <p className="figure text-[11px] text-fg-subtle">
          {error.code && <>code {error.code}</>}
          {error.requestId && <> · request {error.requestId}</>}
        </p>
      )}
      {onRetry && (
        <button
          type="button"
          onClick={onRetry}
          className="inline-flex items-center gap-1.5 rounded-md border border-border bg-surface px-3 py-1.5 text-xs font-medium text-fg transition-colors hover:bg-surface-hover"
        >
          <RefreshCw aria-hidden className="size-3.5" />
          Retry
        </button>
      )}
    </div>
  );
}

export function EmptyState({
  title,
  children,
  icon,
}: {
  title: string;
  children?: ReactNode;
  icon?: ReactNode;
}) {
  return (
    <div className="flex flex-col items-center justify-center gap-2 rounded-md border border-dashed border-border px-6 py-10 text-center">
      <div className="text-fg-subtle">{icon ?? <Inbox aria-hidden className="size-6" />}</div>
      <p className="text-sm font-medium text-fg">{title}</p>
      {children && <div className="max-w-md text-xs text-fg-muted">{children}</div>}
    </div>
  );
}
