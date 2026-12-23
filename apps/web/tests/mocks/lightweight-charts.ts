/**
 * Stand-in for lightweight-charts under jsdom (no canvas). It records what the app hands the
 * library, so tests can check the plotted data and the chart options (e.g. attribution).
 */
import { vi } from "vitest";

export interface RecordedSeries {
  kind: string;
  options: Record<string, unknown>;
  data: unknown[];
}

export interface RecordedChart {
  options: Record<string, unknown>;
  series: RecordedSeries[];
  removed: boolean;
}

// Shared through globalThis: setup.ts and a test file may each load their own copy of this module.
const store = globalThis as typeof globalThis & { __recordedCharts?: RecordedChart[] };
store.__recordedCharts ??= [];
export const charts: RecordedChart[] = store.__recordedCharts;

export const ColorType = { Solid: "solid", VerticalGradient: "gradient" } as const;
export const TickMarkType = { Year: 0, Month: 1, DayOfMonth: 2, Time: 3, TimeWithSeconds: 4 } as const;
export const LineSeries = { type: "Line" };
export const HistogramSeries = { type: "Histogram" };

export const createChart = vi.fn((_container: HTMLElement, options: Record<string, unknown>) => {
  const chart: RecordedChart = { options, series: [], removed: false };
  charts.push(chart);
  return {
    addSeries: (definition: { type: string }, seriesOptions: Record<string, unknown>) => {
      const series: RecordedSeries = { kind: definition.type, options: seriesOptions, data: [] };
      chart.series.push(series);
      return { setData: (data: unknown[]) => void (series.data = data) };
    },
    removeSeries: vi.fn(),
    timeScale: () => ({ fitContent: vi.fn() }),
    remove: () => void (chart.removed = true),
  };
});
