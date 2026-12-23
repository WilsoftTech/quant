# ADR 0013: TradingView Lightweight Charts, behind a float-converting adapter

**Date:** 2026-12-23 · **Status:** Accepted

## Context
Phase 04 needs price, spread and liquidity charts over up to 90 days, readable on a phone. The financial-precision rule (ADR 0003) forbids floating point for money, but every canvas or SVG chart library plots JavaScript numbers. The roadmap named TradingView Lightweight Charts. The alternatives considered were a general SVG library (Recharts, visx) or hand-written SVG.

## Decision
* **Library:** `lightweight-charts` **5.4.0**, pinned exactly, Apache-2.0. It is canvas-based, has no runtime dependencies, handles tens of thousands of points, and draws time axes natively. Its licence requires an attribution link to TradingView. We keep the library's own logo link (`attributionLogo: true`) and add a text link under the Markets and Analytics charts.
* **One float boundary:** `apps/web/lib/charts/adapter.ts` is the only code that converts a decimal string to a `number`, and it does so only to plot. Displayed figures (tables, stats, captions) always come from the API's decimal strings via `lib/format.ts`. A test scans `app/`, `components/`, `features/`, `hooks/` and `lib/` for `parseFloat(`, `Number(`, `parseInt(` and `.toFixed(`. It allows only the adapter and `lib/format.ts`.
* **Gaps stay gaps:** a bucket with no successful observation becomes a whitespace point, never an interpolated value. The gross spread is computed in SQL and Decimal on the server (`app/domain/market_analytics.py`), never in the chart.
* **Times in EAT:** tick and crosshair labels use `Intl` formatters fixed to Africa/Kampala.
* **Accessibility:** each chart is a `<figure>` named by a visually hidden caption that summarises it. The same data is available as a table (Markets: "Show data table"; Analytics: by-day and by-hour tables). The chart container has no `img` role, because the library's required attribution link sits inside it and an image may not contain a link (axe: `nested-interactive`). Line series are also told apart by dashing, not colour alone.
* **Tests:** jsdom has no canvas, so `tests/mocks/lightweight-charts.ts` records what the component asks the library to draw. The tests assert the series, the gaps, the colours and the attribution option on that record.

## Consequences
* Adds one client chunk of 170 KB (55.5 KB gzip), holding the library and the chart component. Only `/markets` and `/analytics` load it (measured in the production build).
* Values on the axis and crosshair are float-rounded for display by the library. They are a visual aid. The tables and stats next to them are the figures to read.
* If the library changes its attribution requirement or licence, the pin keeps us on a reviewed version until someone checks the new terms.

## Revisit when
* A chart must show a value that people act on directly. Such a value belongs in a table instead.
* We need chart types the library lacks, for example a heatmap of best hours.
