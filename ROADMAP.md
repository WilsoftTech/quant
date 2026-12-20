# Roadmap

Each phase starts only with explicit approval, ends with a report in `docs/phases/`, and keeps every earlier safety guarantee unless an ADR changes it.

| # | Phase | Goal | Key deliverables | Status |
|---|---|---|---|---|
| 1 | **Foundation and API feasibility** | Secure, tested base; verify live data access | Repo, FastAPI and Next.js shell, provider contract, mock and Binance adapters, Decimal domain, DB and migrations, CI, docs, Binance feasibility report | **Complete, with conditions** (see the Phase 01 report) |
| 2 | **Live market-data ingestion** | Continuous, well-behaved collection of USDT/UGX ads | Scheduler (in-process first), per-payment-method polling with backoff, advertisement snapshot tables (NUMERIC), freshness/staleness, retention, provider health alerts, Neon provisioning | Planned |
| 3 | **Arbitrage and profitability engine** | Detect real, net-profitable opportunities | Cost model (P2P fees, mobile-money/bank charges, transfer limits, time), conservative rounding, merchant reliability scoring, limit-unit verification, opportunity lifecycle | Planned |
| 4 | **Real-time intelligence dashboard** | Operator-grade market view | Live ad tables, spread charts (TradingView Lightweight Charts), filters by payment method and merchant quality, GSAP/Framer transitions | Planned |
| 5 | **Telegram opportunity notifications** | Timely alerts | Bot integration, alert rules, rate-limited delivery, alert audit log | Planned |
| 6 | **Paper trading and strategy backtesting** | Validate strategies without capital | Simulated execution against recorded snapshots, slippage and failure modelling, performance reports | Planned |
| 7 | **Portfolio management and double-entry accounting** | Trustworthy books | Accounts, double-entry ledger with invariants, reconciliation against Binance C2C history (signed, read-only key) and mobile-money statements | Planned |
| 8 | **AI-powered market intelligence** | Assisted analysis | Provider-agnostic AI service (Ollama first), market commentary and anomaly detection; never executes actions | Planned |
| 9 | **Authorized merchant management and automation** | Merchant workflows | Only for verified merchant accounts with explicit permission: ad management with mandatory human confirmation; separate interface and security review | Planned |
| 10 | **Multi-user SaaS commercialization** | Paid product | Authentication and authorization, tenancy, subscriptions, legal review of data-redistribution rights | Planned |

## Cross-phase prerequisites
* **Before Phase 02:** provision Neon (pooled and direct URLs); confirm the public Binance endpoints are reachable from the intended host.
  * Neon: **done 2026-12-20** (Postgres only). Project `billowing-wind-85950469`, branch `production`; migration `0001_initial_foundation` applied; `/ready` reports the database `ok`. Neon Auth, AI Gateway, Functions and Realtime are not used (ADR 0006, phase plan).
* **Before Phase 02 stores history / before Phase 10:** resolve the Binance data-usage and redistribution terms.
* **Before Phase 07:** read-only, IP-restricted Binance API key.
* **Before any public exposure:** authentication (Phase 10) or an access-controlled tunnel.
