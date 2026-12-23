# Phase 04 Plan: Premium Real-Time Trading Dashboard

| | |
|---|---|
| Status | **Approved 2026-12-23 and implemented**: see the [implementation report](PHASE_04_IMPLEMENTATION_REPORT.md). Reference prices (deliverable 10) deferred. |
| Depends on | Phase 02 (snapshots, history), Phase 03 (opportunities, merchant scores) |
| UI sections | `/markets`, `/opportunities`, `/merchants` (functional since Phase 03, to be upgraded), `/analytics` (currently "Planned · Phase 04") |
| Ends with | `docs/phases/PHASE_04_IMPLEMENTATION_REPORT.md` |

## 1. Goal
An operator-grade view of the USDT/UGX P2P market: fast to read, honest about data age and mode, and usable on a phone. The dashboard displays analysis; it has no action buttons that touch Binance.

## 2. Scope

**In scope**
* **Live ad tables** per payment method and direction: rank, price, quantity, limits (with unit-verification state), merchant score, payment window. Sorting and filters by payment method, merchant quality, minimum size.
* **Spread and price charts** from `/markets/history`: best buy vs. best sell per rail, spread over time, liquidity. TradingView Lightweight Charts (as in the roadmap).
* **Opportunity board:** active opportunities with the full cost breakdown, time to expiry and a link to the underlying snapshots.
* **Merchant panel:** score, inputs and history per pseudonym.
* **Analytics page:** daily spread statistics, best hours, rail comparison, provider uptime from `market_snapshots` and alerts.
* **Real-time updates:** keep polling (15 s) unless measurements show it is insufficient; any push channel (SSE over GET) needs an ADR.
* **Motion:** subtle transitions with one animation library (the roadmap lists GSAP/Framer; choose one), always honouring `prefers-reduced-motion`.
* **Quality bar:** WCAG 2.2 AA (DESIGN.md §6), real-browser checks on desktop and mobile, performance budgets.
* **Reference prices** (moved from Phase 03, optional, `COINGECKO_ENABLED`): a separate `ReferencePriceProvider` contract for USDT/USD and USD/UGX sanity checks and outlier flags on ads and opportunities. Only interfaces verified in official documentation, recorded in `docs/api/`; free tier only, with approval.

**Out of scope**
* Trading, ordering or "open on Binance and pre-fill" actions.
* Authentication (Phase 10); public deployment.
* Alerts delivery (Phase 05).

## 3. Design outline
* Data still flows through `lib/api/client.ts`; components never call providers.
* Every number on screen comes from the API as a decimal string and is formatted with `lib/format.ts` (no `parseFloat` in financial paths). Charts are the one exception that needs numbers: conversion happens only inside the chart adapter, for plotting, and is never fed back into calculations or displayed values.
* Every market widget shows a `DataModeBadge` and a `FreshnessBadge`; stale or mock data is visually distinct (not colour alone).
* New read endpoints if needed (all GET): aggregated history (`/markets/history/aggregate?bucket=5m|1h`), analytics summaries. Aggregation happens in SQL with NUMERIC.
* Design tokens and components follow DESIGN.md; extend it rather than adding one-off styles.

## 4. Deliverables

| # | Deliverable |
|---|---|
| 1 | Ad tables with filters, sorting and empty/loading/error/stale states |
| 2 | Spread, price and liquidity charts with time-range selection |
| 3 | Opportunity board and detail drawer |
| 4 | Merchant panel |
| 5 | Analytics page |
| 6 | Aggregation endpoints (if needed) with tests |
| 7 | Accessibility audit (axe plus keyboard and screen-reader pass) and fixes |
| 8 | Real-browser verification on desktop and a mobile viewport, screenshots in the report |
| 9 | DESIGN.md, SYSTEM_ARCHITECTURE.md, README updates; ADRs for chart library, animation library and any push channel |
| 10 | (Optional) reference prices: verified CoinGecko interface documented in `docs/api/`, `ReferencePriceProvider` contract, outlier flags, ADR |

## 5. Safety and compliance constraints
* No controls that act on Binance or on funds.
* Pseudonyms only; no nicknames or ad remarks.
* Disclaimer that data is indicative and may be stale.
* No secrets or private configuration in client bundles (`NEXT_PUBLIC_*` only for public values).

## 6. Acceptance criteria
- [ ] Every market and opportunity view shows data mode and freshness; stale and mock states are tested.
- [ ] No displayed financial value is computed with floating point (tested).
- [ ] Charts render 72 h of history without visible lag on a mid-range phone (budget recorded in the report).
- [ ] Lighthouse/axe: no critical accessibility violations; full keyboard navigation; reduced-motion respected.
- [ ] Verified in a real browser (desktop and mobile viewport).
- [ ] Full verification list passes.

## 7. Risks and open questions
* New dependencies (chart library, animation library): need approval and licence check.
* Polling load on the API grows with open tabs; memory-served endpoints keep the database asleep, history endpoints do not. Measure before adding caching.
* Charts on 7-day ad history and 90-day summaries only (ADR 0008).

## 8. Cost
None beyond Phase 03. No new infrastructure. CoinGecko only on its free tier and only if approved.
