# Roadmap

Each phase starts only with explicit approval, ends with a report in `docs/phases/`, and keeps every earlier safety guarantee unless an ADR changes it. Plans for the upcoming phases and all reports are indexed in [docs/phases/README.md](docs/phases/README.md).

| # | Phase | Goal | Key deliverables | Status |
|---|---|---|---|---|
| 1 | **Foundation and API feasibility** | Secure, tested base; verify live data access | Repo, FastAPI and Next.js shell, provider contract, mock and Binance adapters, Decimal domain, DB and migrations, CI, docs, Binance feasibility report | **Complete, with conditions** (see the Phase 01 report) |
| 2 | **Live market-data ingestion** | Continuous, well-behaved collection of USDT/UGX ads | Scheduler (in-process first), per-payment-method polling with backoff, advertisement snapshot tables (NUMERIC), freshness/staleness, retention, provider health alerts, Neon provisioning | **Complete: 100 %** (see below and the [Phase 02 report](docs/phases/PHASE_02_IMPLEMENTATION_REPORT.md)) |
| 3 | **Arbitrage and profitability engine** | Detect real, net-profitable opportunities | Cost model (P2P fees, mobile-money/bank charges, transfer limits, time), conservative rounding, merchant reliability scoring, limit-unit verification, opportunity lifecycle | **Implemented, with conditions** (see below and the [Phase 03 report](docs/phases/PHASE_03_IMPLEMENTATION_REPORT.md)) |
| 3A | **Verified cost profiles and profitability safety** | No net profit without complete, verified costs | Versioned tariffs with evidence, review history, settlement routes, single profitability gate, cost simulator, Cost Profiles UI | **Implemented; net profit blocked until the operator verifies tariffs** ([report](docs/phases/PHASE_03A_IMPLEMENTATION_REPORT.md), [ADR 0012](docs/decisions/0012-verified-tariffs-and-profitability-gate.md)) |
| 4 | **Real-time intelligence dashboard** | Operator-grade market view | Live ad tables, spread charts (TradingView Lightweight Charts), filters by payment method and merchant quality, GSAP/Framer transitions, optional CoinGecko reference prices (moved from Phase 03) | Planned |
| 5 | **Telegram opportunity notifications** | Timely alerts | Bot integration, alert rules, rate-limited delivery, alert audit log | Implemented |
| 6 | **Paper trading and strategy backtesting** | Validate strategies without capital | Simulated execution against recorded snapshots, slippage and failure modelling, performance reports | Implemented ([report](docs/phases/PHASE_06_IMPLEMENTATION_REPORT.md); forward run of several days outstanding) |
| 7 | **Portfolio management and double-entry accounting** | Trustworthy books | Accounts, double-entry ledger with invariants, reconciliation against Binance C2C history (signed, read-only key) and mobile-money statements | Implemented ([report](docs/phases/PHASE_07_IMPLEMENTATION_REPORT.md); live Binance sync and a month of real reconciliation outstanding: no key or statement samples yet) |
| 8 | **AI-powered market intelligence** | Assisted analysis | Provider-agnostic AI service (Ollama first), market commentary and anomaly detection; never executes actions | Implemented ([report](docs/phases/PHASE_08_IMPLEMENTATION_REPORT.md)) |
| 9 | **Authorized merchant management and automation** | Merchant workflows | Only for verified merchant accounts with explicit permission: ad management with mandatory human confirmation; separate interface and security review | Implemented mock-only ([report](docs/phases/PHASE_09_IMPLEMENTATION_REPORT.md)); real sending impossible in code until every live-send gate of [ADR 0022 §9](docs/decisions/0022-authorized-merchant-ad-management.md) is met |
| 10 | **Multi-user SaaS commercialization** | Paid product | Authentication and authorization, tenancy, subscriptions, legal review of data-redistribution rights | Planned |

## Phase 02 deliverables

| Deliverable | Completion | Where |
|---|---|---|
| Scheduler (in-process first) | **100 %** | `app/services/ingestion/service.py`, [ADR 0007](docs/decisions/0007-in-process-ingestion-scheduler.md). Off by default (`INGESTION_ENABLED`). |
| Per-payment-method polling with backoff | **100 %** | 3 payment methods × 2 directions, spaced requests, fail fast on retryable errors, jittered exponential backoff (`next_delay_seconds`). |
| Advertisement snapshot tables (NUMERIC) | **100 %** | `market_snapshots`, `advertisement_snapshots`, `provider_alerts`; migration `0002_market_data_ingestion` (reversible). |
| Freshness / staleness | **100 %** | Per-slice freshness on `/markets/snapshots/latest`, `DATA_STALE` alert, UI badges. |
| Retention | **100 %** | Hourly batched purge: ads 7 d, summaries 90 d, health checks 30 d, resolved alerts 90 d ([ADR 0008](docs/decisions/0008-snapshot-storage-minimization-retention.md)). |
| Provider health alerts | **100 %** | `PROVIDER_UNAVAILABLE`, `PROVIDER_RATE_LIMITED`, `DATA_STALE`; persisted on transitions; `/api/v1/alerts`; shown on the Markets page. |
| Neon provisioning | **100 %** | Project provisioned and connected; migrated to `0004` (2026-12-21, no drift). |

## Phase 03 deliverables

| Deliverable | State | Where |
|---|---|---|
| Cost model | **Done** | `app/domain/costs.py`, operator TOML profile ([ADR 0009](docs/decisions/0009-operator-cost-profiles.md)). Replaced in Phase 03A by verified tariffs (ADR 0012). |
| Opportunity evaluator (same-rail, cross-rail) and sizing | **Done** | `app/domain/opportunity.py`; formulas in [FINANCIAL_PRECISION.md §8](docs/architecture/FINANCIAL_PRECISION.md). |
| Conservative rounding | **Done** | Pay ↑, receive ↓, costs ↑ on exact proceeds; seeded randomized tests. |
| Merchant reliability scoring | **Done** | `app/domain/merchant.py`, [ADR 0011](docs/decisions/0011-merchant-reliability-score.md); computed on read. |
| Limit-unit verification | **Blocked by missing documentation** | Re-reviewed: still undocumented ([feasibility §14](docs/api/BINANCE_P2P_FEASIBILITY.md)). Engine flags `LIMIT_UNIT_UNVERIFIED`. |
| Opportunity lifecycle and persistence | **Done** | [ADR 0010](docs/decisions/0010-opportunity-definition-lifecycle.md), migration `0003_opportunity_engine` (reversible). Applied to Neon on 2026-12-21. |
| API and UI | **Done** | 6 GET endpoints; `/opportunities` and `/merchants` pages. |
| Reference prices (optional) | **Moved to Phase 04** | Not started. |

## Cross-phase prerequisites
* **Before Phase 02:** provision Neon (pooled and direct URLs); confirm the public Binance endpoints are reachable from the intended host.
  * Neon: **done 2026-12-20** (Postgres only). Project `billowing-wind-85950469`, branch `production`; migrations `0001_initial_foundation` and `0002_market_data_ingestion` applied, then `0003_opportunity_engine` and `0004_verified_tariffs` on 2026-12-21, `0005_notification_deliveries` and `0006_paper_trading` on 2026-12-24 (`0007_ledger_accounting` not applied yet); `/ready` reports the database `ok`. Neon Auth, AI Gateway, Functions and Realtime are not used (ADR 0006, phase plan).
* **Before Phase 02 stores history / before Phase 10:** resolve the Binance data-usage and redistribution terms.
  * Phase 02: still open. Interim mitigation in ADR 0008 (pseudonyms, 7/90-day retention, no redistribution). Must be resolved before Phase 10.
* **Before Phase 07:** read-only, IP-restricted Binance API key.
  * Phase 07: the code is built and tested against mocked responses; the key is still to be created (operator approval) and is needed for the live sync.
* **Before any public exposure:** authentication (Phase 10) or an access-controlled tunnel.
