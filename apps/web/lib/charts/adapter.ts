/**
 * The one place where API decimal strings become JS numbers, and only for plotting.
 *
 * A chart needs coordinates. The numbers produced here are handed to the chart library and to
 * nothing else: they are never displayed as figures, summed, compared or sent anywhere. Every
 * value a person reads (legends, tables, tooltips we render) is formatted from the original
 * string with `lib/format.ts`. A guard test fails if `Number(`/`parseFloat` appear elsewhere in
 * financial code.
 */
import type { UTCTimestamp } from "lightweight-charts";

import { plainDecimal } from "@/lib/format";

/** A plotted point, or a gap: lightweight-charts draws nothing for a point without a value. */
export type ChartPoint = { time: UTCTimestamp; value?: number; color?: string };

export function chartTime(iso: string): UTCTimestamp {
  return Math.floor(Date.parse(iso) / 1000) as UTCTimestamp;
}

/** A decimal string as a plotting coordinate. Null (or anything unreadable) stays a gap. */
export function plotCoordinate(value: string | null | undefined): number | undefined {
  if (value === null || value === undefined) return undefined;
  const coordinate = Number(plainDecimal(value));
  return Number.isFinite(coordinate) ? coordinate : undefined;
}

/**
 * Points for one series, oldest first. Items without a value become gaps, so a missing
 * observation is never drawn as a line through it, and never as zero.
 */
export function seriesPoints<T>(
  items: readonly T[],
  time: (item: T) => string,
  value: (item: T) => string | null | undefined,
  color?: (item: T) => string | undefined,
): ChartPoint[] {
  const points: ChartPoint[] = [];
  let previous = -Infinity;
  for (const item of items) {
    const at = chartTime(time(item));
    if (!Number.isFinite(at) || at <= previous) continue; // the library needs strictly ascending times
    previous = at;
    const coordinate = plotCoordinate(value(item));
    const tint = coordinate === undefined ? undefined : color?.(item);
    points.push({
      time: at,
      ...(coordinate === undefined ? {} : { value: coordinate }),
      ...(tint ? { color: tint } : {}),
    });
  }
  return points;
}
