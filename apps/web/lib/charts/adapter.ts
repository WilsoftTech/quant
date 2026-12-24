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

/** Colour of a line segment that must not be drawn (it would bridge a gap). */
export const HIDDEN_SEGMENT = "rgba(0, 0, 0, 0)";

/** Guard against a malformed step filling millions of gap points. */
const MAX_FILL = 10_000;

export interface SeriesOptions<T> {
  /** Colour per plotted point (histograms: red below zero). */
  color?: (item: T) => string | undefined;
  /**
   * Bucket length in seconds. Intervals the API omits (nothing stored) become gap points, so the
   * time axis stays evenly spaced: the library spaces points by index, not by elapsed time.
   */
  stepSeconds?: number;
  /**
   * A line series. The library drops gap points and joins its neighbours, and a segment takes
   * the colour of the point it starts from: the last point before a gap is made transparent, so
   * no line is drawn across missing data. A point between two gaps is therefore not visible;
   * the data table lists it.
   */
  line?: boolean;
}

/**
 * Points for one series, oldest first. Items without a value become gaps, so a missing
 * observation is never drawn as a line through it, and never as zero.
 */
export function seriesPoints<T>(
  items: readonly T[],
  time: (item: T) => string,
  value: (item: T) => string | null | undefined,
  options: SeriesOptions<T> = {},
): ChartPoint[] {
  const { color, stepSeconds, line = false } = options;
  const step = stepSeconds && stepSeconds > 0 ? stepSeconds : undefined;
  const points: ChartPoint[] = [];
  let previous = -Infinity;
  for (const item of items) {
    const at = chartTime(time(item));
    if (!Number.isFinite(at) || at <= previous) continue; // the library needs strictly ascending times
    if (step !== undefined && Number.isFinite(previous)) {
      for (let t = previous + step, n = 0; t < at && n < MAX_FILL; t += step, n += 1) {
        points.push({ time: t as UTCTimestamp });
      }
    }
    previous = at;
    const coordinate = plotCoordinate(value(item));
    const tint = coordinate === undefined ? undefined : color?.(item);
    points.push({
      time: at,
      ...(coordinate === undefined ? {} : { value: coordinate }),
      ...(tint ? { color: tint } : {}),
    });
  }
  if (line) {
    for (let i = 0; i < points.length - 1; i += 1) {
      if (points[i].value !== undefined && points[i + 1].value === undefined) {
        points[i] = { ...points[i], color: HIDDEN_SEGMENT };
      }
    }
  }
  return points;
}
