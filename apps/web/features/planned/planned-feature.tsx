import { Clock } from "lucide-react";

import { findNavItem } from "@/components/shell/nav-items";
import { Badge } from "@/components/ui/badge";
import { EmptyState } from "@/components/ui/states";

/** Placeholder for navigation entries delivered in later phases. Shows no fabricated data. */
export function PlannedFeature({ href }: { href: string }) {
  const item = findNavItem(href);
  if (!item) return null;
  const Icon = item.icon;
  return (
    <div className="mx-auto max-w-3xl space-y-6">
      <header className="flex flex-wrap items-center gap-3">
        <Icon aria-hidden className="size-6 text-fg-subtle" />
        <h1 className="font-display text-2xl font-semibold tracking-tight">{item.label}</h1>
        <Badge tone="info">Planned · {item.phase}</Badge>
      </header>
      <EmptyState title="Not available yet" icon={<Clock aria-hidden className="size-6" />}>
        <p>{item.description}</p>
        <p className="mt-2">
          This section is intentionally empty: no prices, profits or balances are shown until the
          feature is built on verified data. See ROADMAP.md.
        </p>
      </EmptyState>
    </div>
  );
}
