"use client";

import { useCallback, useEffect, useReducer, useRef } from "react";

import { ApiError } from "@/lib/api/client";

type Loader<T> = (signal: AbortSignal) => Promise<T>;

/**
 * `data` is the last good result, possibly from an earlier loader (other parameters): views must
 * check that it matches what they show. `status`, `error` and `updatedAt` always describe the
 * current loader, so an error from other parameters is never shown for these ones.
 */
export type ResourceState<T> =
  | { status: "loading"; data: T | undefined; error: undefined; updatedAt: undefined }
  | { status: "success"; data: T; error: undefined; updatedAt: Date }
  | { status: "error"; data: T | undefined; error: ApiError; updatedAt: Date | undefined };

type Stored<T> = ResourceState<T> & { source: Loader<T> | null };

type Action<T> =
  | { type: "success"; data: T; source: Loader<T> }
  | { type: "error"; error: ApiError; source: Loader<T> };

function reducer<T>(state: Stored<T>, action: Action<T>): Stored<T> {
  if (action.type === "success") {
    return { status: "success", data: action.data, error: undefined, updatedAt: new Date(), source: action.source };
  }
  // Keep the last good data visible, but flag it: the UI labels it as possibly stale. Its time
  // only carries over when it answered the same loader.
  const updatedAt = state.source === action.source ? state.updatedAt : undefined;
  return { status: "error", data: state.data, error: action.error, updatedAt, source: action.source };
}

/**
 * Load an API resource on mount and (optionally) on an interval.
 * `loader` must be stable (module-level function or wrapped in useCallback).
 */
export function useApiResource<T>(loader: Loader<T>, options: { intervalMs?: number } = {}) {
  const [stored, dispatch] = useReducer(reducer<T>, {
    status: "loading",
    data: undefined,
    error: undefined,
    updatedAt: undefined,
    source: null,
  } as Stored<T>);
  const controllerRef = useRef<AbortController | null>(null);

  const load = useCallback(async () => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    try {
      const data = await loader(controller.signal);
      if (!controller.signal.aborted) dispatch({ type: "success", data, source: loader });
    } catch (error) {
      if (controller.signal.aborted) return;
      dispatch({
        type: "error",
        error:
          error instanceof ApiError ? error : new ApiError("network", "Unexpected client error."),
        source: loader,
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

  const { source, ...state } = stored;
  // Until the current loader answers, it is loading, whatever an earlier one ended with.
  const current: ResourceState<T> =
    source === loader
      ? state
      : { status: "loading", data: state.data, error: undefined, updatedAt: undefined };
  return { ...current, refresh: load };
}
