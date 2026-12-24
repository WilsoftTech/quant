"use client";

import {
  ColorType,
  HistogramSeries,
  LineSeries,
  TickMarkType,
  createChart,
  type IChartApi,
  type ISeriesApi,
  type SeriesType,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useId, useRef } from "react";

import type { ChartPoint } from "@/lib/charts/adapter";
import { DISPLAY_TIMEZONE } from "@/lib/format";

/** Chart colours, from the design tokens in app/globals.css (a canvas cannot read Tailwind). */
export const CHART_COLORS = {
  surface: "#131d2b",
  grid: "#1c2838",
  border: "#243244",
  text: "#94a3b8",
  accent: "#00d4a0",
  info: "#6aa0f9",
  positive: "#22c55e",
  negative: "#f46c6c",
  warning: "#f59e0b",
} as const;

export interface ChartSeries {
  id: string;
  label: string;
  kind: "line" | "histogram";
  color: string;
  points: ChartPoint[];
  /** Dashed line: tells series apart without relying on colour alone. */
  dashed?: boolean;
}

const AXIS_TIME = new Intl.DateTimeFormat("en-GB", {
  timeZone: DISPLAY_TIMEZONE,
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});
const AXIS_DAY = new Intl.DateTimeFormat("en-GB", { timeZone: DISPLAY_TIMEZONE, day: "2-digit", month: "short" });
const CROSSHAIR = new Intl.DateTimeFormat("en-GB", {
  timeZone: DISPLAY_TIMEZONE,
  day: "2-digit",
  month: "short",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

const asDate = (time: Time) => new Date((time as UTCTimestamp) * 1000);

function tickMark(time: Time, type: TickMarkType): string {
  const date = asDate(time);
  return type === TickMarkType.Time || type === TickMarkType.TimeWithSeconds
    ? AXIS_TIME.format(date)
    : AXIS_DAY.format(date);
}

/**
 * A time-series chart (TradingView Lightweight Charts). Times are shown in EAT.
 *
 * The figure is named by its (visually hidden) caption, `summary`; callers also render the same
 * data as a table. The container has no `img` role: the library puts its required attribution
 * link inside it, and an image cannot contain a link. Axis and crosshair labels are drawn by the
 * library from plotting coordinates; figures people read elsewhere come from decimal strings.
 */
export function TimeSeriesChart({
  series,
  summary,
  height = 220,
  precision = 2,
}: {
  series: ChartSeries[];
  summary: string;
  height?: number;
  precision?: number;
}) {
  const container = useRef<HTMLDivElement>(null);
  const chart = useRef<IChartApi | null>(null);
  const handles = useRef(new Map<string, ISeriesApi<SeriesType>>());
  const captionId = useId();

  useEffect(() => {
    if (!container.current) return;
    const instance = createChart(container.current, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: CHART_COLORS.surface },
        textColor: CHART_COLORS.text,
        fontFamily: "var(--font-plex-mono), ui-monospace, monospace",
        fontSize: 11,
        attributionLogo: true, // required by the licence: links to tradingview.com
      },
      grid: {
        vertLines: { color: CHART_COLORS.grid },
        horzLines: { color: CHART_COLORS.grid },
      },
      rightPriceScale: { borderColor: CHART_COLORS.border },
      timeScale: {
        borderColor: CHART_COLORS.border,
        timeVisible: true,
        secondsVisible: false,
        tickMarkFormatter: tickMark,
      },
      localization: { locale: "en-GB", timeFormatter: (time: Time) => `${CROSSHAIR.format(asDate(time))} EAT` },
    });
    chart.current = instance;
    const owned = handles.current;
    return () => {
      owned.clear();
      chart.current = null;
      instance.remove();
    };
  }, []);

  useEffect(() => {
    const instance = chart.current;
    if (!instance) return;
    const live = handles.current;
    const wanted = new Set(series.map((s) => s.id));
    for (const [id, handle] of live) {
      if (!wanted.has(id)) {
        instance.removeSeries(handle);
        live.delete(id);
      }
    }
    const priceFormat = { type: "price" as const, precision, minMove: 1 / 10 ** precision };
    for (const item of series) {
      let handle = live.get(item.id);
      if (!handle) {
        handle =
          item.kind === "histogram"
            ? instance.addSeries(HistogramSeries, { color: item.color, priceFormat, priceLineVisible: false })
            : instance.addSeries(LineSeries, {
                color: item.color,
                lineWidth: 2,
                lineStyle: item.dashed ? 2 : 0,
                priceFormat,
                priceLineVisible: false,
              });
        live.set(item.id, handle);
      }
      handle.setData(item.points);
    }
    instance.timeScale().fitContent();
  }, [series, precision]);

  return (
    <figure className="space-y-2" aria-labelledby={captionId}>
      <div
        ref={container}
        style={{ height }}
        className="w-full overflow-hidden rounded-md border border-border"
      />
      <figcaption id={captionId} className="sr-only">
        {summary}
      </figcaption>
      <ul className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-fg-muted" aria-hidden>
        {series.map((item) => (
          <li key={item.id} className="flex items-center gap-1.5">
            <span
              className="inline-block h-0.5 w-4"
              style={{
                background: item.dashed
                  ? `repeating-linear-gradient(90deg, ${item.color} 0 4px, transparent 4px 7px)`
                  : item.color,
              }}
            />
            {item.label}
          </li>
        ))}
      </ul>
    </figure>
  );
}
