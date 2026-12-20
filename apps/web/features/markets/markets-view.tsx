"use client";

import { Activity } from "lucide-react";
import { useCallback } from "react";

import { Badge } from "@/components/ui/badge";
import { Panel } from "@/components/ui/panel";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/states";
import { MarketList } from "@/features/overview/overview-view";
import { useApiResource } from "@/hooks/use-api-resource";
import { apiClient } from "@/lib/api/client";

export function MarketsView() {
  const loader = useCallback(
    async (signal: AbortSignal) => (await apiClient.supportedMarkets({ signal })).data,
    [],
  );
  const markets = useApiResource(loader);

  return (
    <div className="mx-auto max-w-5xl space-y-6">
      <header className="flex flex-wrap items-center gap-3">
        <Activity aria-hidden className="size-6 text-accent" />
        <h1 className="font-display text-2xl font-semibold tracking-tight">P2P Markets</h1>
        <Badge tone="info">Live feed · Phase 02</Badge>
      </header>
      <div className="grid gap-4 lg:grid-cols-2">
        <Panel title="Configured markets" description="Payment methods reported by the active provider">
          {markets.status === "loading" && <LoadingState rows={4} />}
          {markets.status === "error" && !markets.data && (
            <ErrorState error={markets.error} onRetry={() => void markets.refresh()} />
          )}
          {markets.data && <MarketList markets={markets.data} />}
        </Panel>
        <Panel title="Advertisement feed" description="Ranked buy and sell advertisements">
          <EmptyState title="Arrives in Phase 02">
            Advertisement ingestion, freshness tracking and history storage are built in Phase 02
            on the Binance P2P interfaces verified in Phase 01. No advertisements are displayed
            until then.
          </EmptyState>
        </Panel>
      </div>
    </div>
  );
}
