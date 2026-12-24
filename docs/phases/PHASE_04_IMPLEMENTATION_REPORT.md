# Phase 04 Implementation Report: Premium Real-Time Trading Dashboard

| | |
|---|---|
| Date | 2026-12-23 |
| Branch | `phase/04-dashboard`, based on `main` after PR #5 |
| Plan | [PHASE_04_PLAN.md](PHASE_04_PLAN.md) |
| Decisions | [ADR 0013](../decisions/0013-chart-library-lightweight-charts.md) (charts), [ADR 0014](../decisions/0014-motion-polling-compression.md) (motion, polling, gzip) |
| New dependencies | `lightweight-charts` 5.4.0 (Apache-2.0, runtime); `axe-core` ^4.14.1 (MPL-2.0, dev only). Both approved at phase start. |
| Deferred | CoinGecko reference prices (optional deliverable 10), by operator decision |
| Production readiness | **Not claimed** |

## 1. Summary
The dashboard now covers the market from snapshot to statistics:

* **Markets:** filterable ad tables and price, spread and liquidity charts from 6 hours to 90 days.
* **Opportunities:** a board with a detail drawer.
* **Merchants:** deep-linkable counterparty history.
* **Analytics:** an analytics page.

Every figure on screen is still a decimal string from the API. Charts are the one place a value becomes a number, only for plotting, and a test enforces that boundary.

Spreads on charts and in analytics are **gross**: before any fee, tax or settlement charge. They are labelled that way on every view. Net profit still comes only from the opportunity engine and its gate (ADR 0012), and it remains withheld until the tariffs are verified.

A real-browser audit (headless Chrome, axe with every rule on) found problems the unit tests could not see:

* colour contrast
* scroll regions unreachable by keyboard
* a chart role containing a link
* sideways overflow on phones
* a cost breakdown whose amounts were cut off in the mobile drawer

All of them are fixed. The final pass reports **zero axe violations on every audited page at 1440 px and at 390 px**. `/settings/cost-profiles` was not audited.

## 2. Delivered

| # | Deliverable | Where |
|---|---|---|
| 1 | Ad tables: filter by payment method, minimum available and merchants only; sort by price, availability, completion or 30-day orders (missing values last); merchant grade and payment window columns; "N hidden by filters"; validation message for a bad minimum | `features/markets/markets-view.tsx` |
| 2 | Price, spread (red below zero) and liquidity charts; any buy rail against any sell rail; ranges 6 h, 24 h, 72 h (5-minute buckets), 7 d, 30 d (hourly) and 90 d (daily); stale marker; data table; TradingView attribution | `features/markets/market-charts.tsx`, `components/charts/time-series-chart.tsx`, `lib/charts/adapter.ts` |
| 3 | Opportunity board: Active / Recent (stored) toggle; detail drawer with both legs, cost breakdown or the reasons net is withheld, freshness countdown, links to the underlying snapshot and the counterparty | `features/opportunities/opportunities-view.tsx`, `components/ui/drawer.tsx` |
| 4 | Merchant panel: selection kept in the URL (`/merchants#<pseudonym>`) so other pages can link to it | `features/merchants/merchants-view.tsx` |
| 5 | Analytics: rail comparison, daily gross spread (chart and table), best hours of day (EAT), provider uptime and alerts; 1, 7, 14 or 30 days | `features/analytics/analytics-view.tsx` |
| 6 | Aggregation endpoints, aggregated in SQL with NUMERIC: `GET /markets/history/aggregate`, `GET /analytics/summary`; gzip for large responses | `app/domain/market_analytics.py`, `app/services/ingestion/repository.py`, `app/api/v1/routes.py`, `app/main.py` |
| 7 | Accessibility audit and fixes (§4) | see §4 |
| 8 | Real-browser verification, desktop and 390 px, with screenshots (§5) | `docs/phases/assets/phase-04/` |
| 9 | DESIGN.md, SYSTEM_ARCHITECTURE.md (§6b), FINANCIAL_PRECISION.md, README, ADR 0013 and 0014 | |
| 10 | CoinGecko reference prices | **Deferred.** `/system/info` reports it as `DEFERRED`, and Settings shows "Deferred" and "Not scheduled in any phase yet". |

`CURRENT_PHASE` is `PHASE_04`. No real-time push channel was added: polling matches the ingestion cycle (ADR 0014).

## 3. Design notes
* **Buckets** are aligned to midnight EAT (`date_bin` with a Kampala origin), so "hour of day" and "day" mean what an operator in Uganda reads on the clock.
* **Window limits** are per bucket size (5m ≤ 72 h, 1h ≤ 30 d, 1d ≤ 90 d). They are checked before storage is touched, so a large request is a 422, not a slow query. The largest response is 864 buckets per side.
* **Gaps** (no successful observation in a bucket) stay gaps in charts and tables, and a spread is only computed where both sides have a value.
* **Stale history:** the chart is marked stale when its newest bucket is older than one bucket span plus 10 minutes, against a clock that keeps running while old data stays on screen.
* **Gaps on the time axis:** intervals the API omits are filled with gap points, because the chart library spaces points by index, not elapsed time. A line is not drawn across a gap: the segment leaving the last point before it is transparent.

## 4. Accessibility

**Unit tests:** axe-core in jsdom on Markets (data table open), Opportunities (drawer open) and Analytics. jsdom has no layout, so contrast and scrolling are excluded there. Two structural tests pin what the browser audit found:

* every scrolling wrapper is a named, focusable region
* no chart sits inside an `img` role

**Real browser:** headless Chrome 159 through the DevTools protocol, axe-core 4.14 with all rules enabled, on Overview, Markets, Opportunities (and its drawer), Merchants, Analytics and Settings, at 1440 × 900 and 390 × 844.

| Finding (first pass) | Impact | Fix |
|---|---|---|
| `fg-subtle` text `#64748B` at 3.9:1 on panels (109 nodes on Markets alone) | serious | Token raised to `#8090A5` (≥ 4.8:1 on every background) |
| `info` and `negative` badge text at 4.37:1 and 4.41:1 on their tinted backgrounds | serious | `#6AA0F9`, `#F46C6C` (≥ 4.55:1 on every background, tint included; first raised to `#4A8CF7`/`#F05656`, which still failed on `surface`, see §11); chart colours updated to match |
| TradingView link distinguished from text by colour only | serious | Underlined |
| Chart container had `role="img"` but holds the library's attribution link | serious | Chart is a `<figure>` named by its caption; no `img` role |
| Six table wrappers scroll but cannot be reached by keyboard | serious | `scrollRegion(label)`: focusable, named region with the focus ring |
| Pages wider than a 390 px screen (Overview +108 px, Merchants +300 px, every page +7 px) | layout | `min-w-0` on panels and grid columns; wordmark hidden below 400 px (the logo stays) |
| Mobile drawer: cost breakdown table 28 rem wide, amounts scrolled out of view | usability | Table fits the drawer: labels wrap, amounts stay on one line |

**Final pass:** **0 violations of any impact** on every audited page and in the open drawer, at both widths. No audited page scrolls sideways.

**Keyboard (real browser):**

* The skip link comes first.
* Tab order runs through the navigation, the rail selects, the range buttons, the chart attribution links, "Show data table", the filters and then the tables. Every stop showed a visible focus ring.
* The drawer opens with Enter, keeps focus inside across 25 Tab presses, closes with Escape and returns focus to its button.

**Reduced motion:** with `prefers-reduced-motion: reduce` emulated, Framer Motion reports the preference and skips its animations. That notice was the only console output, and no request failed.

**Not done:** a pass with a real screen reader (NVDA or VoiceOver). The names, roles, captions and live regions it would announce are tested, but how they sound to a listener has not been checked.

## 5. Real-browser verification and performance

Method: `node verify.mjs` (session scratch script, not committed) launches headless Chrome with a temporary profile and drives it over CDP. It visits every page against the local stack:

* API with the mock provider, ingestion every 30 s and gzip
* `pnpm dev`
* local Postgres

The mock engine detected no opportunity (its synthetic prices never cross), so for the drawer check alone, `/opportunities?state=active` was answered with the unit-test fixture through CDP request interception. Everything else is real API data. The Claude browser extension was not connected, so no one watched the screen live; the screenshots are the visual record.

| Screenshot | Shows |
|---|---|
| [desktop-markets-72h](assets/phase-04/desktop-markets-72h.png) | Charts at 72 h, filters, ad tables with grades. The jump at the right edge is where the seeded synthetic history (§7) meets the live mock feed. |
| [desktop-opportunities-drawer](assets/phase-04/desktop-opportunities-drawer.png) | Detail drawer (fixture data) |
| [mobile-opportunities-drawer](assets/phase-04/mobile-opportunities-drawer.png) | Same drawer at 390 px, after the breakdown fix |
| [desktop-analytics](assets/phase-04/desktop-analytics.png), [mobile-analytics](assets/phase-04/mobile-analytics.png) | Analytics, 7 days |
| [desktop-merchants-deeplink](assets/phase-04/desktop-merchants-deeplink.png) | `/merchants#<pseudonym>` opens that counterparty's history |

**72 h chart budget** (deliverable and acceptance criterion 3). Proxy for a mid-range phone: 390 × 844 at device scale 2, CPU throttled 4×, network 150 ms RTT and 1.6 Mbit/s down. Measured from the click on "72 h" until the three charts are drawn, across four runs:

| Metric | Budget | Measured |
|---|---|---|
| Click to charts rendered | ≤ 1.5 s | 0.95–1.12 s |
| Longest main-thread task | ≤ 300 ms | 207–258 ms |
| Frame rate after render | 60 fps | 60–61 fps |
| Response size (cross-rail 5m/72 h) | — | 528 KB raw, 45 KB gzip |

This is a throttled desktop, not a physical phone. A check on a real mid-range Android device is still open.

**Endpoint timing** (local Postgres, 76,032 synthetic rows, median of 3):

| Endpoint | Time |
|---|---|
| aggregate 5m / 72 h | 327 ms |
| aggregate 1h / 30 d | 158 ms |
| aggregate 1d / 90 d | 71 ms |
| analytics 7 d | 124 ms |
| analytics 30 d | 410 ms |

**Bundle:** the chart chunk is 170 KB (55.5 KB gzip), loaded only by `/markets` and `/analytics`.

## 6. Verification (real results, 2026-12-24 after the PR #6 review, Windows)

| Command | Result |
|---|---|
| `uv run ruff format --check .` | 103 files already formatted |
| `uv run ruff check .` | All checks passed |
| `uv run mypy` | Success: no issues found in 102 source files |
| `uv run pytest` with `TEST_DATABASE_URL` (local `wilsoft_quant_test`) | **368 passed**, 5 deselected (`live` marker), 0 skipped: every database test ran |
| `pnpm typecheck` | pass |
| `pnpm lint` | pass |
| `pnpm test` | **114 passed** (11 files) |
| `pnpm build` | success; 14 static routes including `/analytics` |

### Test coverage added
* **Domain:**
  * spread only where both sides have a value
  * sample-weighted averages
  * daily, by-hour and uptime statistics in EAT
  * ratio rounding
* **API:**
  * aggregate and analytics endpoints return 503 without storage
  * parameter limits return 422 before storage is touched
  * gzip on large responses only, with the request ID and security headers kept
  * phase and CoinGecko status
* **Database:** `bucketed_history` aggregates NUMERIC values in SQL; the end-to-end test calls both endpoints against real rows.
* **Web:**
  * filters and sorting (missing values last)
  * grade column
  * charts: series, gaps, red below zero, attribution
  * range switching and ignoring stale responses
  * stale marker and data table
  * 503 state
  * drawer: open, Escape, focus restore, links
  * countdown and recent view
  * merchant deep link
  * analytics
  * axe
  * the no-float scan
  * decimal comparison and the chart adapter

## 7. Synthetic data in the development database (removed)
To measure charts and endpoints at realistic volume, the local development database `wilsoft_quant` (Docker, port 5433) was seeded with **76,032 synthetic `mock` market snapshots** covering 90 days. While the stack ran, mock ingestion added 264 more, plus 540 ad rows.

AGENTS.md forbids destructive operations outside isolated `*_test` databases, so the rows were deleted only after the operator approved it (2026-12-23):

```sql
DELETE FROM market_snapshots WHERE provider_id = 'mock';  -- DELETE 76296; ad rows cascade
```

Afterwards the database holds only the 18 Binance snapshots and their 315 ad rows from 2026-12-20, which predate this work. Neon was not used.

## 8. Acceptance criteria

| Criterion | Status |
|---|---|
| Every market and opportunity view shows data mode and freshness; stale and mock states tested | **Met.** Mode badges and simulation banners on every view; freshness or "last updated"/"generated" on each; stale history and stale snapshots tested. |
| No displayed financial value computed with floating point (tested) | **Met.** Source scan test plus decimal-string formatting; one documented plotting exception (ADR 0013). |
| 72 h charts render without visible lag on a mid-range phone (budget recorded) | **Met on a throttled proxy** (§5); a physical device is still to check. |
| No critical accessibility violations; full keyboard navigation; reduced motion respected | **Met** on the audited pages: no violations of any impact in a real browser. `/settings/cost-profiles` not audited; screen-reader listening pass outstanding. |
| Verified in a real browser, desktop and mobile viewport | **Met** with headless Chrome at 1440 px and 390 px; screenshots attached. |
| Full verification list passes | **Met** (§6). |

## 9. Known limitations
* Spreads in charts and analytics are gross. They say where prices diverge, not what a trade would earn.
* Ad filters apply to the snapshot in the browser (top 20 ads per slice). They cannot reveal ads Binance did not return.
* Analytics covers up to 30 days, and charts up to 90 days, because market summaries are kept 90 days (ADR 0008).
* Each open Markets tab reads history from the database once a minute. That is fine privately; measure before any wider use (ADR 0014).
* `/settings/cost-profiles` was not part of the real-browser audit. Its tables use the new scroll regions, but its evidence hash block (`<code>` with horizontal scroll) is not a focusable region and was not checked on a phone.
* Not verified: physical phone, screen reader, Safari or Firefox.

## 10. Safety posture
Unchanged. All new endpoints are GET and read only. No control touches Binance or funds. Counterparties appear only as pseudonyms. Mock data is labelled everywhere it appears. No new secrets, no `NEXT_PUBLIC_*` additions, no cloud resources.

## 11. Review of Phase 04 (PR #6)
CodeRabbit raised 17 findings (2 major, 15 minor). All were valid, and all were fixed. Each web fix has a test that fails on the code before the fix (16 tests failed when the source changes were set aside).

| Finding | Fix |
|---|---|
| **Major:** rail price averages counted empty books (successful, no price) in their weight | Storage now counts priced observations (`priced`); the price average uses that count, uptime and liquidity still use every successful observation |
| **Major:** "Recent (stored)" was hidden while the engine is idle, although stored history does not need it | Toggle always shown; Active explains that nothing is active while idle |
| Badge text on `surface` still below 4.5:1 after composing the 12 % tint | `info` `#6AA0F9`, `negative` `#F46C6C`; checked over every background token |
| Lines were joined across missing buckets (the library drops gap points) | Segment leaving the last point before a gap is transparent |
| Intervals with no stored data collapsed on the time axis | Gap points fill the grid at the bucket size (markets and analytics) |
| History staleness compared against the last response, so failed refreshes kept old data "fresh" | Live clock (`useNow`, every 30 s) |
| Headline paired an older spread with the newest bucket's time | Shows the spread's own time when the newest bucket has none |
| Negative spread ratios were shown raw (`-0.0022988506`) | `formatRatioAsPercent` keeps the sign (`-0.23 %`) |
| `/markets#slice-…` did not scroll: the target appears only after the feed loads | Scroll once when it renders, never on later polls |
| Merchant selection ignored hash changes without a reload | Follows `hashchange` and `popstate`; an invalid key clears it |
| An error from another view or window showed (or hid the list) while the selected one loaded | `useApiResource` scopes status and error to the current loader; Opportunities shows an error with Retry for the selected view |
| The no-float scan missed `Number (x)` and similar spacing | Whitespace-tolerant pattern with paired positive and negative cases |
| Analytics showed only when the report was generated, not how old its data is | `freshness` (newest successful observation) in the response, badge, stale warning and footer |
| Database test assumed one 5-minute bucket per cycle (flaky at a boundary) | Accepts one or more buckets |
| ADR 0014 understated Markets polling (6/min) | About 14/min, itemised |
| Accessibility claims said "every page" although `/settings/cost-profiles` was not audited | Limited to the audited pages in the report and DESIGN.md |

The real-browser audit (§4, §5) was not repeated after these changes. The colour change was verified by computing contrast over every background, not in a browser.

