# Roadmap

Each phase starts only with explicit approval, ends with a report in `docs/phases/`, and keeps every earlier safety guarantee unless an ADR changes it.

| # | Phase | Goal | Key deliverables | Status |
|---|---|---|---|---|
| 1 | **Foundation and API feasibility** | Secure, tested base; verify live data access | Repo, FastAPI and Next.js shell, provider contract, mock and Binance adapters, Decimal domain, DB and migrations, CI, docs, Binance feasibility report | **Complete, with conditions** (see the Phase 01 report) |
| 2 | **Live market-data ingestion** | Continuous, well-behaved collection of USDT/UGX ads | Scheduler (in-process first), per-payment-method polling with backoff, advertisement snapshot tables (NUMERIC), freshness/staleness, retention, provider health alerts, Neon provisioning | **Complete: 100 %** (see below and the [Phase 02 report](docs/phases/PHASE_02_IMPLEMENTATION_REPORT.md)) |
| 3 | **Arbitrage and profitability engine** | Detect real, net-profitable opportunities | Cost model (P2P fees, mobile-money/bank charges, transfer limits, time), conservative rounding, merchant reliability scoring, limit-unit verification, opportunity lifecycle | Planned |
| 4 | **Real-time intelligence dashboard** | Operator-grade market view | Live ad tables, spread charts (TradingView Lightweight Charts), filters by payment method and merchant quality, GSAP/Framer transitions | Planned |
| 5 | **Telegram opportunity notifications** | Timely alerts | Bot integration, alert rules, rate-limited delivery, alert audit log | Planned |
| 6 | **Paper trading and strategy backtesting** | Validate strategies without capital | Simulated execution against recorded snapshots, slippage and failure modelling, performance reports | Planned |
| 7 | **Portfolio management and double-entry accounting** | Trustworthy books | Accounts, double-entry ledger with invariants, reconciliation against Binance C2C history (signed, read-only key) and mobile-money statements | Planned |
| 8 | **AI-powered market intelligence** | Assisted analysis | Provider-agnostic AI service (Ollama first), market commentary and anomaly detection; never executes actions | Planned |
| 9 | **Authorized merchant management and automation** | Merchant workflows | Only for verified merchant accounts with explicit permission: ad management with mandatory human confirmation; separate interface and security review | Planned |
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
| Neon provisioning | **100 %** | Project provisioned and connected; migration `0002` applied (2026-12-20, no drift). |

## Cross-phase prerequisites
* **Before Phase 02:** provision Neon (pooled and direct URLs); confirm the public Binance endpoints are reachable from the intended host.
  * Neon: **done 2026-12-20** (Postgres only). Project `billowing-wind-85950469`, branch `production`; migrations `0001_initial_foundation` and `0002_market_data_ingestion` applied; `/ready` reports the database `ok`. Neon Auth, AI Gateway, Functions and Realtime are not used (ADR 0006, phase plan).
* **Before Phase 02 stores history / before Phase 10:** resolve the Binance data-usage and redistribution terms.
  * Phase 02: still open. Interim mitigation in ADR 0008 (pseudonyms, 7/90-day retention, no redistribution). Must be resolved before Phase 10.
* **Before Phase 07:** read-only, IP-restricted Binance API key.
* **Before any public exposure:** authentication (Phase 10) or an access-controlled tunnel.
