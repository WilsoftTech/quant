# Architecture Decision Records

| ADR | Title | Status |
|---|---|---|
| [0001](0001-modular-monolith.md) | Modular monolith, no distributed infrastructure | Accepted |
| [0002](0002-provider-abstraction-no-silent-fallback.md) | Provider abstraction, read-only contract, no silent fallback | Accepted |
| [0003](0003-decimal-numeric-precision.md) | Decimal arithmetic and NUMERIC storage for financial values | Accepted |
| [0004](0004-binance-p2p-integration-surface.md) | Binance P2P integration surface: official P2P Skill public endpoints | Accepted (with conditions) |
| [0005](0005-database-driver-and-neon-pooling.md) | psycopg 3, sync engine, Neon pooled/direct URLs | Accepted |
| [0006](0006-authentication-deferred-private-deployment.md) | Authentication deferred; private deployment only | Accepted |
| [0007](0007-in-process-ingestion-scheduler.md) | In-process ingestion scheduler with a conservative polling budget | Accepted |
| [0008](0008-snapshot-storage-minimization-retention.md) | Snapshot storage with data minimization and retention | Accepted (terms review outstanding) |
| [0009](0009-operator-cost-profiles.md) | Operator cost profiles as a reviewed TOML file | Superseded by 0012 |
| [0010](0010-opportunity-definition-lifecycle.md) | Opportunity definition, lifecycle and retention | Accepted |
| [0011](0011-merchant-reliability-score.md) | Merchant reliability score from Binance's 30-day statistics | Accepted |
| [0012](0012-verified-tariffs-and-profitability-gate.md) | Verified, versioned tariffs and a single profitability gate | Accepted |
| [0013](0013-chart-library-lightweight-charts.md) | TradingView Lightweight Charts, behind a float-converting adapter | Accepted |
| [0014](0014-motion-polling-compression.md) | Framer Motion only, polling instead of a push channel, gzip for large reads | Accepted |
| [0015](0015-telegram-alert-delivery.md) | Telegram alert delivery, the first outbound write to a third party | Accepted |
| [0016](0016-simulation-execution-assumptions.md) | Deterministic simulation with execution assumptions as recorded parameters | Accepted |
| [0017](0017-simulation-control-surface.md) | Simulation control surface: operator CLI and configuration, read-only API | Accepted |
| [0018](0018-signed-read-only-account-history-and-ledger.md) | Signed read-only account history, a double-entry ledger, and encrypted personal fields | Accepted |
| [0019](0019-portfolio-valuation-conservative-bid.md) | Portfolio valuation at the conservative bid | Accepted |
| [0020](0020-ai-provider-data-sharing-and-guardrails.md) | AI providers, data sharing and guardrails (facts in, words out) | Accepted |
| [0021](0021-statistical-anomaly-detection.md) | Statistical anomaly detection with robust scores | Accepted |
| [0022](0022-authorized-merchant-ad-management.md) | Authorized merchant ad management, narrowly superseding the ad-change prohibition | **Proposed** (not in force) |
| [0023](0023-operator-confirmation-mfa.md) | Operator authentication with MFA for merchant-action confirmations (interim) | **Proposed** (not in force) |

New ADRs follow the same structure: Context → Decision → Consequences → Revisit when. Number them sequentially and never rewrite an accepted ADR; supersede it with a new one.
