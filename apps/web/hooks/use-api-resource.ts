"use client";

import { useCallback, useEffect, useReducer, useRef } from "react";

import { ApiError } from "@/lib/api/client";

export type ResourceState<T> =
  | { status: "loading"; data: undefined; error: undefined; updatedAt: undefined }
  | { status: "success"; data: T; error: undefined; updatedAt: Date }
  | { status: "error"; data: T | undefined; error: ApiError; updatedAt: Date | undefined };

type Action<T> =
  | { type: "success"; data: T }
  | { type: "error"; error: ApiError };

function reducer<T>(state: ResourceState<T>, action: Action<T>): ResourceState<T> {
  if (action.type === "success") {
    return { status: "success", data: action.data, error: undefined, updatedAt: new Date() };
  }
  // Keep the last good data visible, but flag it: the UI labels it as possibly stale.
  return { status: "error", data: state.data, error: action.error, updatedAt: state.updatedAt };
}

const INITIAL = { status: "loading", data: undefined, error: undefined, updatedAt: undefined } as const;

/**
 * Load an API resource on mount and (optionally) on an interval.
 * `loader` must be stable (module-level function or wrapped in useCallback).
 */
export function useApiResource<T>(
  loader: (signal: AbortSignal) => Promise<T>,
  options: { intervalMs?: number } = {},
) {
  const [state, dispatch] = useReducer(reducer<T>, INITIAL as ResourceState<T>);
  const controllerRef = useRef<AbortController | null>(null);

  const load = useCallback(async () => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    try {
      const data = await loader(controller.signal);
      if (!controller.signal.aborted) dispatch({ type: "success", data });
    } catch (error) {
      if (controller.signal.aborted) return;
      dispatch({
        type: "error",
        error:
          error instanceof ApiError ? error : new ApiError("network", "Unexpected client error."),
      });
    }
  }, [loader]);

  useEffect(() => {
    void load();
    const interval = options.intervalMs
      ? setInterval(() => void load(), options.intervalMs)
      : undefined;
    return () => {
      if (interval) clearInterval(interval);
      controllerRef.current?.abort();
    };
  }, [load, options.intervalMs]);

  return { ...state, refresh: load };
}
