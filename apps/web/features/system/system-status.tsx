"use client";

import { createContext, useCallback, useContext, type ReactNode } from "react";

import { useApiResource, type ResourceState } from "@/hooks/use-api-resource";
import { apiClient, type ApiClient } from "@/lib/api/client";
import type { ProviderHealth, SystemInfo } from "@/types/api";

export interface SystemStatus {
  info: SystemInfo;
  providerHealth: ProviderHealth;
}

type SystemStatusValue = ResourceState<SystemStatus> & { refresh: () => Promise<void> };

const SystemStatusContext = createContext<SystemStatusValue | null>(null);

export const SYSTEM_STATUS_REFRESH_MS = 30_000;

export function SystemStatusProvider({
  children,
  client = apiClient,
}: {
  children: ReactNode;
  client?: ApiClient;
}) {
  const loader = useCallback(
    async (signal: AbortSignal): Promise<SystemStatus> => {
      const info = (await client.systemInfo({ signal })).data;
      const providerHealth = (await client.providerHealth(info.active_provider, { signal })).data;
      return { info, providerHealth };
    },
    [client],
  );
  const value = useApiResource(loader, { intervalMs: SYSTEM_STATUS_REFRESH_MS });
  return <SystemStatusContext.Provider value={value}>{children}</SystemStatusContext.Provider>;
}

export function useSystemStatus(): SystemStatusValue {
  const value = useContext(SystemStatusContext);
  if (!value) throw new Error("useSystemStatus must be used inside <SystemStatusProvider>");
  return value;
}
