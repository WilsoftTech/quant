# Phase 03 Plan: Arbitrage and Profitability Engine

| | |
|---|---|
| Status | **Approved** 2026-12-20, **implemented** 2026-12-21. See the [implementation report](PHASE_03_IMPLEMENTATION_REPORT.md) for what was delivered and every deviation from this plan. |
| Depends on | Phase 02 (snapshot history, freshness, alerts) |
| UI sections | `/opportunities`, `/merchants` (currently "Planned · Phase 03") |
| Ends with | `docs/phases/PHASE_03_IMPLEMENTATION_REPORT.md` |

## 1. Goal
Detect USDT/UGX opportunities that are **net profitable after every known cost**, explain each number, and never let missing data, rounding or stale prices make a trade look better than it is. The engine analyses; it never trades.

## 2. Scope

**In scope**
* **Cost model:** Binance P2P fees, mobile-money and bank charges (send, receive, withdraw, cross-network), transfer and wallet limits, and time cost (payment window, settlement delay) as an explicit, versioned cost profile.
* **Opportunity types** (USDT/UGX on Binance P2P only):
  1. *Same-rail spread*: buy USDT from a sell-side ad and sell it into a buy-side ad, both settled on the same payment method.
  2. *Cross-rail spread*: as above across rails (e.g. buy with MTN MoMo, sell for Airtel Money), including the cost and time of moving UGX between rails.
* **Sizing:** the executable amount is bounded by both ads' available quantity and limits, the rails' limits and a configured capital ceiling.
* **Merchant reliability scoring** per `advertiser_key` (pseudonym) from stored snapshots: 30-day order count, completion and feedback ratios, ad persistence and price stability across snapshots.
* **Limit-unit verification:** confirm the unit of `minTransAmount` / `maxTransAmount` and record the evidence. Until verified, limits cannot be the only constraint on size.
* **Opportunity lifecycle:** `DETECTED → ACTIVE → EXPIRED | INVALIDATED`, driven by snapshot freshness and ad disappearance.
* **Reference prices** (optional, `COINGECKO_ENABLED`): a separate `ReferencePriceProvider` contract for USDT/USD and USD/UGX sanity checks and outlier detection. Only interfaces verified in official documentation, recorded in `docs/api/`.
* GET endpoints and the `/opportunities` and `/merchants` UI views.

**Out of scope**
* Any execution, order placement or ad interaction (prohibited).
* Cross-exchange arbitrage (needs new providers: separate ADR, later phase).
* Notifications (Phase 05), charts and the full dashboard (Phase 04), backtesting (Phase 06).

## 3. Design outline
* **Domain (pure):** `app/domain/costs.py` (cost profile, fee schedules, rail transfers), `app/domain/opportunity.py` (evaluation of a buy leg and a sell leg into gross and net results), `app/domain/merchant_score.py`. Decimal only, computed in `financial_context()`.
* **Conservative rounding** (FINANCIAL_PRECISION.md §4): what the user pays rounds up (`ROUND_CEILING`), what the user receives rounds down (`ROUND_FLOOR`), fees round up. Rounding can only reduce profit.
* **Every result is decomposed:** gross spread, each fee and charge, net profit, net return ratio, capital required, estimated time, and the snapshot ids and cost-profile version used. An opportunity with any unknown cost is shown as **gross only** and never as net profitable.
* **Cost profiles** are operator-maintained configuration (a reviewed file loaded at startup, validated, versioned with a source and an "as of" date). No real tariffs are hard-coded in code or tests; test fixtures use clearly fictitious values. The API stays GET-only.
* **Service:** an `OpportunityService` that runs after each ingestion cycle on the in-memory latest snapshots (no extra provider calls) and persists lifecycle transitions.
* **Freshness gate:** an opportunity is only `ACTIVE` while both legs are `LIVE`; it expires when either leg goes `STALE`, the ad disappears, or its price moves beyond the evaluated price.
* **Mock data:** opportunities from `MOCK` snapshots are labelled `MOCK` end to end and can never be shown as live.

### Data (migration `0003`, reversible)

| Table | Purpose | Retention |
|---|---|---|
| `cost_profiles` | Loaded cost profile versions (source, as-of date, hash) | Keep |
| `opportunities` | One row per detected opportunity: legs (snapshot and ad ids), sizing, gross/net breakdown (NUMERIC), state, timestamps | 90 days (proposed) |
| `merchant_scores` | Daily score per `advertiser_key` with its inputs | Bounded by ad-level retention inputs; proposed 90 days |

### API (GET only)
`/api/v1/opportunities?state=active|all`, `/api/v1/opportunities/{id}` (full breakdown), `/api/v1/merchants/{advertiser_key}/score`, `/api/v1/cost-profiles/active`.

## 4. Deliverables

| # | Deliverable | Done when |
|---|---|---|
| 1 | Cost model and cost-profile loader | Validated profile, unknown costs flagged, version recorded on every opportunity |
| 2 | Opportunity evaluator (same-rail and cross-rail) | Pure, fully tested, decomposed results |
| 3 | Sizing with limits and capital ceiling | Never exceeds any bound; unverified limits flagged |
| 4 | Limit-unit verification | Evidence recorded in the feasibility report; `limit_unit_verified` updated only on evidence |
| 5 | Merchant reliability score | Documented formula, thresholds configurable, minimum-history rule |
| 6 | Opportunity lifecycle and persistence | Migration `0003`, transitions stored, expiry tested |
| 7 | API endpoints and `/opportunities`, `/merchants` views | Data mode, freshness and "gross only" states visible |
| 8 | (Optional) reference prices | Verified interface documented in `docs/api/`; outlier flags on opportunities |
| 9 | Docs | ADRs, DATA_MODEL, FINANCIAL_PRECISION (opportunity formulas), THREAT_MODEL, README, report |

## 5. Safety and compliance constraints
* No execution path. Opportunities are information only, with a visible "not financial advice / verify on Binance before acting" note.
* Pseudonyms only: merchant views never show nicknames.
* No hard-coded real prices or tariffs.
* No new provider calls for evaluation: the engine reads ingested snapshots.

## 6. Acceptance criteria
- [ ] A spread that disappears after costs is never reported as net profitable (tested with boundary cases).
- [ ] Rounding never increases net profit (property-based test over random inputs).
- [ ] An opportunity with any unknown cost is labelled gross only.
- [ ] Opportunities expire within one polling interval after either leg goes stale or disappears.
- [ ] Sizing respects ad quantity, ad limits, rail limits and the capital ceiling.
- [ ] Every opportunity links to its snapshots and cost-profile version and can be recomputed exactly.
- [ ] MOCK opportunities are labelled MOCK in the API and the UI.
- [ ] Full verification list passes (README → *Testing*), results recorded in the report.

## 7. Verification
Unit and property-based tests for the evaluator and rounding, service tests with an injected clock, DB tests for migration `0003` (round trip and `alembic check`), API tests, frontend tests, and a live run on recorded data with a sample of opportunities checked by hand against the Binance UI.

## 8. Risks and open questions
* Real costs (Binance P2P fees for this account type, MoMo/Airtel/bank tariffs and limits) must come from the operator with a source. **UNKNOWN until supplied.**
* Top 20 ads per query hides deeper liquidity: sizing is a lower bound.
* Ads can vanish between snapshots (≈ 78 s apart): opportunities are indicative, never guaranteed.
* Merchant score needs history; scores from fewer than N days must say so.
* Property-based testing would add `hypothesis` (dev dependency): needs approval.

## 9. Decisions to record (ADRs)
* Cost-profile source and format (config file vs. table, review process).
* Opportunity definition, expiry rules and retention.
* Merchant scoring formula and thresholds.
* Reference-price provider contract (if CoinGecko is adopted).

## 10. Cost
No new infrastructure. CoinGecko only on its free tier and only if approved. Slightly more storage (opportunities and scores).
