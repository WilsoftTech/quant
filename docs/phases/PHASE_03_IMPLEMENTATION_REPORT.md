# Phase 03 Implementation Report: Arbitrage and Profitability Engine

| | |
|---|---|
| Date | 2026-12-21 (approved 2026-12-20) |
| Version | 0.3.0 (API and web) |
| Plan | [PHASE_03_PLAN.md](PHASE_03_PLAN.md) |
| Readiness for Phase 04 | **READY WITH CONDITIONS** (see §9) |

## 1. Summary
After every ingestion cycle the API now evaluates every buy-then-sell cycle on the fresh USDT/UGX snapshots: on the same rail and across rails, sized within every known bound, costed from an operator cost profile and rounded so that rounding never adds profit. Qualifying cycles go through a lifecycle (`DETECTED → ACTIVE → EXPIRED | INVALIDATED`) and are stored only when something material changes. Counterparties get a reliability score and grade, by pseudonym only. Six new GET endpoints and two working UI pages (`/opportunities`, `/merchants`) expose the results with data mode, freshness, warnings and a full cost breakdown. The engine analyses only: it holds no provider reference and adds no provider traffic.

Two conditions remain. No real tariffs exist yet, so every live opportunity is **gross only** until the operator supplies a cost profile. The Binance limit unit is still undocumented.

## 2. Delivered

| Plan deliverable | What was built | Location |
|---|---|---|
| 1. Cost model and loader | `CostProfile` (P2P taker fees per leg, per-rail send/receive fee schedules with tiers, min/max, per-transaction limits and settlement minutes, rail-to-rail transfers, capital ceiling). TOML with `parse_float=Decimal`; `"UNKNOWN"` or omitted = unknown; fail closed; SHA-256 recorded. Fictitious example file. | `app/domain/costs.py`, `app/services/opportunities/cost_profile.py`, `cost_profiles/example.toml`, [ADR 0009](../decisions/0009-operator-cost-profiles.md) |
| 2. Evaluator (same-rail, cross-rail) | Pure `evaluate_cycle`: cash flows, cost lines, gross/net, return on capital, worst-case time, warnings. Any unknown cost makes the result `GROSS_ONLY` with no net figure. | `app/domain/opportunity.py`, [FINANCIAL_PRECISION.md §8](../architecture/FINANCIAL_PRECISION.md) |
| 3. Sizing | Largest quantity (floored to 2 decimals) within both ads' quantity and limits, the rail limits and the capital ceiling; must reach both minimum limits; fiat-denominated limits converted at the ad price; binding bounds reported. | `evaluate_cycle` |
| 4. Limit-unit verification | Official documentation re-read: unit still not documented. Evidence recorded; `limit_unit_verified` stays `false`; every opportunity carries `LIMIT_UNIT_UNVERIFIED`. | [Feasibility report §14](../api/BINANCE_P2P_FEASIBILITY.md) |
| 5. Merchant score | `0.5 × completion + 0.3 × feedback + 0.2 × min(orders, 100)/100`, floored to 4 digits; grades A/B/C/D; `low_history` below 20 orders; minimum counterparty score configurable. Computed on read. | `app/domain/merchant.py`, [ADR 0011](../decisions/0011-merchant-reliability-score.md) |
| 6. Lifecycle and persistence | Pure `advance()`; `OpportunityService` as an ingestion cycle listener; at most 5 open per rail pair; material-change upserts flushed on the ingestion flush schedule; `ENGINE_RESTARTED` on start-up; hourly purge of ended rows after 90 days. Migration `0003_opportunity_engine` (reversible): `cost_profiles`, `opportunities`. | `app/domain/opportunity_lifecycle.py`, `app/services/opportunities/`, `migrations/versions/0003_opportunity_engine.py`, [ADR 0010](../decisions/0010-opportunity-definition-lifecycle.md), [DATA_MODEL.md](../architecture/DATA_MODEL.md) |
| 7. API and UI | `GET /opportunities?state=active\|all`, `/opportunities/{id}`, `/opportunities/engine`, `/cost-profile`, `/merchants`, `/merchants/{advertiser_key}`. Pages: opportunity cards (net or gross-only badge, data mode, freshness, warnings, grades, expandable cost table), engine and cost-profile panels, merchants table with stored history. | `app/api/v1/routes.py`, `app/schemas/opportunities.py`, `apps/web/features/opportunities/`, `apps/web/features/merchants/` |
| 8. Reference prices (optional) | **Not built; moved to Phase 04** (plan and roadmap updated). | [PHASE_04_PLAN.md](PHASE_04_PLAN.md) |
| 9. Docs | ADRs 0009–0011; DATA_MODEL, FINANCIAL_PRECISION §6 and §8, SYSTEM_ARCHITECTURE §6a, THREAT_MODEL (threat 11, Phase 03 residual risks), feasibility §14, README, SECURITY, ROADMAP, `.env.example`, phase index. | `docs/`, root |

Also: `ingestion/service.py` gained cycle listeners (exceptions logged and swallowed, so the engine can never break ingestion). The container gained `start()`, which starts the engine before ingestion. `docker-compose.yml` mounts `services/api/cost_profiles` read-only at `/app/cost_profiles`. `*.local.toml` cost profiles are git-ignored.

### Tests added
| File | Tests | Covers |
|---|---|---|
| `tests/test_opportunity_domain.py` | 27 | Fee tiers and clamps; profile parsing, `UNKNOWN`, float rejection, the example file; merchant formula, grades, flooring; a hand-calculated net cycle; gross only without a profile or with one unknown cost; spread eaten by costs; thresholds; every size bound; fiat limits; rounding direction; cross-rail transfer; P2P fee valuation; scanning and per-rail-pair cap; lifecycle transitions and end reasons; material-change persistence; a seeded randomized invariant test (400 cycles) |
| `tests/test_opportunity_service.py` | 9 | Detect → activate; net profitable with costs; price move invalidates and a vanished ad expires; stale data hidden at read time and expired on the next cycle; unchanged opportunities not rewritten; failed flush keeps changes; restart closes old rows and records the profile; counterparty threshold; a failing listener never breaks ingestion |
| `tests/test_opportunity_api.py` | 8 | Endpoints without ingestion or storage (503), parameter validation, 404, engine status, exact Decimal thresholds and cost-profile reporting, an invalid profile stopping start-up |
| `tests/test_opportunity_database.py` | 6 | Exact NUMERIC/JSONB round trip, close-open and retention, check constraints, profile recorded once, merchant history over pseudonyms, end to end on the **recorded Binance fixtures** (stored, ranked, positive spread) |
| `tests/test_safety.py` | +1 | The engine module has no reference to any provider |
| `apps/web/tests/opportunities.test.tsx` | 6 | Idle engine, empty state, net-profitable card with exact breakdown, gross-only card never shows a net figure, simulation banner, error with retry |
| `apps/web/tests/merchants.test.tsx` | 3 | Ingestion off, table with grades and low-history flag plus detail on selection, empty state |

## 3. Live evidence
`scripts/` were not changed. A throwaway script (outside the repository) ran one real ingestion cycle in memory (no database, no cost profile, default thresholds) followed by one engine evaluation, on 2026-12-20 at about 21:07 UTC. It ran twice, so 12 public requests in total.

| Check | Result |
|---|---|
| Ingestion cycle | `SUCCESS`, 6/6 slices, data mode `LIVE` |
| Engine | 20 open opportunities, 5 per rail pair (MTN→MTN, MTN→Airtel, Airtel→Airtel, Airtel→MTN; no BANK cycle had a positive spread), all `GROSS_ONLY` as designed without a profile |
| Top cycle | Buy 479.62 USDT via MTN at 4,364.00, sell via Airtel at 4,376.02. Size bound by the buy ad's quantity. Both counterparties grade A. |
| Hand check of the top cycle | 479.62 × 4,364.00 = 2,093,061.68 → paid **2,093,062** (rounded up) ✓; 479.62 × 4,376.02 = 2,098,826.71 → received **2,098,826** (rounded down) ✓; gross **5,764** ✓; spread 12.02 / 4,364 = **0.0027543538** ✓ |
| Warnings | `LIMIT_UNIT_UNVERIFIED`, `NO_CAPITAL_CEILING`, `SEND_RAIL_LIMIT_UNKNOWN`, `RECEIVE_RAIL_LIMIT_UNKNOWN`, `TIME_UNKNOWN` on every result, as expected without a profile |

A gross spread of 0.16–0.31 % says nothing about net profit: mobile-money send and transfer charges alone may exceed it. That is exactly why these results are labelled gross only. They were **not** compared with the Binance UI.

## 4. Verification results (commands run for this report)

| Check | Result |
|---|---|
| `ruff format --check .` | 87 files already formatted |
| `ruff check .` | All checks passed |
| `mypy` (strict, tests included) | Success: no issues found in 86 source files |
| `pytest` with `TEST_DATABASE_URL` (local Docker Postgres 17, `wilsoft_quant_test`) | **245 passed**, 5 deselected (live), none skipped. Includes the Alembic upgrade/downgrade round trip through `0003`. |
| `alembic -x url=<test db> check` | No new upgrade operations detected |
| `alembic upgrade` → `current` → `check` against Neon (`DIRECT_DATABASE_URL`, 2026-12-21) | `0002_market_data_ingestion -> 0003_opportunity_engine` applied; `0003_opportunity_engine (head)`; "No new upgrade operations detected" |
| `pnpm typecheck` / `pnpm lint` / `pnpm test` | Pass / clean / **52 passed** (7 files) |
| `pnpm build` | Success, all 13 static pages generated (`/opportunities` and `/merchants` included) |
| `docker compose config -q` | Valid; the cost-profile mount resolves to `/app/cost_profiles` (read-only) |

**Not verified in this phase:**
* The UI was not checked in a real browser; it is covered by component tests and the build.
* No sample was compared with the Binance UI (§3).
* `pytest -m live`, `pip-audit` and `pnpm audit` were not re-run. No dependencies were added.

## 5. Plan acceptance criteria

| Criterion | Result |
|---|---|
| A spread that disappears after costs is never net profitable | **Met.** `test_spread_eaten_by_costs_is_not_an_opportunity`, `test_thresholds`, randomized test. |
| Rounding never increases net profit (property-based) | **Met, without `hypothesis`.** A seeded randomized test (400 cycles, stdlib `random`) asserts that paid ≥ exact, received ≤ exact, costs ≥ exact, net ≤ exact net, a qualifying cycle has a positive exact net, and adding costs never adds profit. No dependency was added. |
| Any unknown cost ⇒ gross only | **Met.** Domain, API and UI tests. Enforced by a database check constraint too. |
| Expiry within one polling interval after a leg goes stale or disappears | **Met.** A vanished ad expires on the next evaluation. A stale slice is hidden from reads at once and the opportunity expires on the next evaluation (`test_stale_data_hides_then_expires_opportunities`). |
| Sizing respects ad quantity, ad limits, rail limits, capital ceiling | **Met.** `test_size_bounds_are_reported`, `test_fiat_limits_are_converted_and_quantity_rounds_down`. Limits remain unit-unverified (§6). |
| Every opportunity links to its snapshots and cost-profile version and can be recomputed exactly | **Met differently.** Each row stores both ads exactly as observed (ids, prices, quantities, limits, observation times) in `details`, plus the cost-profile version and SHA-256. That is enough to recompute every number, **provided the operator kept the profile file** (correction 2026-12-21: only its hash was stored; Phase 03A stores the full content). There is no foreign key to snapshots, because ad rows are purged after 7 days and opportunities are kept 90 (DATA_MODEL). |
| MOCK opportunities labelled MOCK in API and UI | **Met.** `data_mode` on every opportunity and response; the UI shows the data-mode badge and a simulation banner (tested). |
| Full verification list passes | **Met** (§4). |

## 6. Deviations from the plan

| Plan | Implemented | Why |
|---|---|---|
| Limit-unit verification | Evidence re-reviewed, unit **still unverified** | Binance documents fiat units only for different, signed-endpoint fields (feasibility §14). Nothing is assumed beyond the live observation, and every opportunity is flagged. |
| Reference prices (optional) | Moved to Phase 04 | Optional in the plan; keeps Phase 03 free of new external interfaces. |
| `merchant_scores` table, ad persistence and price stability | Score from Binance's 30-day statistics, computed on read | Needs longer history than 7-day ad retention gives; no extra table or retention to manage (ADR 0011). |
| `/merchants/{key}/score`, `/cost-profiles/active` | `/merchants/{key}`, `/cost-profile`, plus `/merchants` and `/opportunities/engine` | One profile is active per process; the merchant detail includes the score. |
| `domain/merchant_score.py` | `domain/merchant.py` | Naming only. |
| "Expires when its price moves beyond the evaluated price" | A price change re-evaluates the same cycle in place: it stays open if it still qualifies (the stored row is updated), otherwise it is `INVALIDATED` | The opportunity's identity is the pair of ads, not a price. Every change is persisted. |
| Property-based testing with `hypothesis` | Seeded stdlib randomized test | Avoids an unapproved dependency (plan §8). |
| — | Web display: fiat always with 2 decimals; returns and spreads **truncated** to 2 percent digits | Half-up display rounding showed 0.2079 % as 0.21 %, overstating return. |

## 7. Safety guarantees (unchanged, extended)
* GET-only API (tested); the three mutation flags still abort start-up.
* The engine reads in-memory snapshots only; `test_opportunity_engine_cannot_reach_any_provider` asserts that it holds no provider reference.
* No real tariffs or prices in code or tests: test values are fictitious and the example profile says so.
* Pseudonyms only: merchant endpoints and the UI show `advertiser_key`, never nicknames.
* Every opportunity carries the disclaimer "Indicative analysis of public advertisements, not financial advice", and the UI adds "Wilsoft Quant never places orders."

## 8. Configuration added

| Variable | Default | Purpose |
|---|---|---|
| `COST_PROFILE_PATH` | empty | Operator cost profile; empty ⇒ gross only; invalid ⇒ start-up fails |
| `OPPORTUNITY_MIN_NET_PROFIT` | `0` | Net profit must be **above** this (fiat) |
| `OPPORTUNITY_MIN_NET_RETURN_RATIO` | `0` | Minimum net return on capital (ratio 0–1) |
| `OPPORTUNITY_MIN_COUNTERPARTY_SCORE` | `0` | Minimum score of the weaker counterparty (0–1) |
| `OPPORTUNITY_MAX_PER_RAIL_PAIR` | `5` | Open opportunities per (buy rail, sell rail), 1–20 |
| `OPPORTUNITY_RETENTION_DAYS` | `90` | Retention of ended opportunities |

The engine has no switch of its own: it runs exactly when `INGESTION_ENABLED=true`.

## 9. Readiness for Phase 04: READY WITH CONDITIONS
Phase 04 (dashboard) can build on these endpoints. Conditions and operator actions:
1. ~~Apply migration `0003` to Neon.~~ **Done 2026-12-21**, with operator approval (§4).
2. **Supply a cost profile** with sourced tariffs (Binance P2P fees for the account, MTN MoMo, Airtel Money and bank charges and limits, transfer costs). Until then no net profit is reported.
3. **Limit unit:** record a manual comparison of a few ads in the Binance UI (feasibility §14) if limits are to be treated as authoritative.
4. Binance data-usage terms: still open (ADR 0008), unchanged by this phase.
