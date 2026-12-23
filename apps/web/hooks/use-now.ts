"use client";

import { useEffect, useState } from "react";

/**
 * The current time, updated every `intervalMs`. Null before the first tick, so server and client
 * render the same markup and nothing time-dependent is guessed during render.
 */
export function useNow(intervalMs = 1_000): number | null {
  const [now, setNow] = useState<number | null>(null);
  useEffect(() => {
    const tick = () => setNow(Date.now());
    const first = setTimeout(tick, 0);
    const interval = setInterval(tick, intervalMs);
    return () => {
      clearTimeout(first);
      clearInterval(interval);
    };
  }, [intervalMs]);
  return now;
}
