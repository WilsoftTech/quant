# System Architecture (Phase 08)

## 1. Shape: a modular monolith

```text
 Browser ──HTTPS──▶ apps/web (Next.js 16, App Router)
    │                  static shell + client components
    │ fetch (CORS: GET only, no credentials)
    ▼
 services/api (FastAPI, one process)
   ├─ api/            HTTP layer: /health, /ready, /api/v1/*   (GET only)
   ├─ core/           settings, logging + redaction, errors, middleware
   ├─ services/       provider registry, readiness, markets, health records,
   │                  ingestion/ (in-process scheduler, repository, read models),
   │                  costs/ (tariff store, imports, reviews, simulator),
   │                  opportunities/ (engine, repository, views),
   │                  simulation/ (Phase 06), ledger/ (Phase 07: files,
   │                  repository, sync, views), ai/ (Phase 08: facts,
   │                  prompts, intelligence and anomaly services, evaluation)
   ├─ providers/      MarketDataProvider contract
   │    ├─ mock.py        deterministic simulation (explicit opt-in)
   │    ├─ binance/       public P2P Skill endpoints (read-only)
   │    └─ binance_account/  AccountHistoryProvider: two signed read-only
   │                         GETs, loaded by the operator CLI only (ADR 0018)
   │    └─ ai/            TextModel: Ollama (local, default) or OpenAI
   │                      Responses (explicit), one prompt in, text out (ADR 0020)
   ├─ domain/         pure financial model: Decimal, Money, rates, directions,
   │                  tariffs, profitability gate, opportunity evaluation and
   │                  lifecycle, merchant score, simulation, ledger,
   │                  reconciliation, portfolio valuation, robust anomaly
   │                  statistics, fact sheets and the number guard
   └─ database/       SQLAlchemy 2 (sync engine, psycopg 3) + Alembic
          │
          ▼
   PostgreSQL: Neon (pooled URL for app, direct URL for migrations);
               local Docker Postgres 17 for development and tests
```

There are no queues, caches, workers or separate services. Market-data ingestion (Phase 02) is one asyncio task inside the API process ([ADR 0007](../decisions/0007-in-process-ingestion-scheduler.md)); the opportunity engine (Phase 03) runs as a listener at the end of each ingestion cycle in the same process. Additional infrastructure needs a measured requirement and an ADR (see `docs/decisions/0001`).

## 2. Dependency direction

`api → services → providers → domain`. `database` is used by `services` only. `domain` imports nothing from the other layers and has no I/O, so every financial rule there is unit-testable.

## 3. Request lifecycle

1. `RequestContextMiddleware` assigns or validates `X-Request-ID`, stores it in a context variable for logs and error bodies, adds security headers, and writes one structured access log line (path only, never the query string).
2. `CORSMiddleware` allows the configured origins only, `GET` only, no credentials.
3. `RateLimitMiddleware` applies a fixed window per client IP (in memory). `/health` and `/ready` are exempt.
4. The route handler reads the per-process `AppContainer` (built in the FastAPI lifespan).
5. Errors are rendered by central handlers into `{"error": {code, message, request_id, details}}`. Unhandled exceptions return a generic `INTERNAL_ERROR` without internals.

## 4. Provider model

* Exactly **one active** market-data provider (`MARKET_DATA_PROVIDER`).
* `ProviderRegistry` lists all known providers with their **static capability classification**, whether enabled or not.
* **No silent fallback.** If the active live provider fails, responses carry `availability: UNAVAILABLE`, `freshness.state: UNAVAILABLE` and a structured error code. Mock data is never substituted (tested in `test_markets_supported_live_provider_failure_never_falls_back_to_mock`).
* Health probes are cached per provider (`PROVIDER_HEALTH_CACHE_SECONDS`) behind a lock (no thundering herd). Each real probe is persisted to `provider_health_checks` when a database is configured (best effort).
* Readiness reads only the *last known* provider health. It never calls providers.

### Extension points (not implemented)

| Future integration | Where it plugs in |
|---|---|
| More exchanges (OKX, Bybit P2P, …) | New `MarketDataProvider` subclass + registry entry |
| CoinGecko reference prices (deferred from Phase 04; reported as `DEFERRED` in `/system/info`) | A separate `ReferencePriceProvider` contract (not the P2P contract) |
| AI providers | A service behind an interface in `services/`, gated by `AI_ENABLED` |
| Mobile-money providers | Phase 07 imports operator-exported statements through mapped CSV files (formats UNKNOWN until samples exist). A documented read-only API would be a new `AccountHistoryProvider`-style contract. No payment initiation without a new ADR and review. |

## 5. Data freshness model

`DataFreshness{state, observed_at, max_age_seconds}`. States: `LIVE`, `STALE`, `MOCK` and `UNAVAILABLE`. Every market payload and every response `meta` carries `data_mode` (`LIVE` or `MOCK`).

* Supported-market availability (`/markets/supported`) goes `STALE` after `MARKET_DATA_MAX_AGE_SECONDS`.
* Ingested snapshots (`/markets/snapshots/latest`) go `STALE` after `INGESTION_STALE_AFTER_SECONDS` (default three polling intervals). Freshness is evaluated at read time, so a stalled scheduler shows up as `STALE` without any extra work.
* A slice that has never returned data is `UNAVAILABLE`. A failed attempt never replaces the last good result, but it is reported next to it (`last_attempt_status`, `last_error_code`).

## 6. Market-data ingestion (Phase 02)

```text
 lifespan ─▶ IngestionService.start()
               │  every INGESTION_INTERVAL_SECONDS (+ jitter, or exponential backoff)
               ▼
   for each (pair × payment method × direction), INGESTION_REQUEST_SPACING_SECONDS apart:
       active provider.get_advertisements()  ──retryable error──▶ stop the cycle, back off
               │ page                         ──other error──────▶ FAILED snapshot, continue
               ▼
   domain.ingestion: summarize · round to column scales only if needed · pseudonymize advertisers
               ▼
   in-memory latest per slice  ─────────▶ GET /markets/snapshots/latest  (no DB access)
   buffer ─▶ flush (every cycle or INGESTION_FLUSH_INTERVAL_SECONDS) ─▶ market_snapshots,
                                                                     advertisement_snapshots
           └▶ hourly retention purge (7 d ads, 90 d summaries, 30 d health checks, 90 d alerts)
   alert rules (unavailable / rate limited / stale) ─▶ provider_alerts + logs (transitions only)
```

* **Off by default** (`INGESTION_ENABLED=false`): continuous writes keep a serverless database awake. Enabling it requires `DATABASE_URL` and `ADVERTISER_PSEUDONYM_KEY`.
* **Read paths:** `/ingestion/status` and `/markets/snapshots/latest` read memory only. `/markets/history`, `/markets/history/aggregate`, `/analytics/summary` and `/alerts` read the database.
* **Readiness** reports an optional `ingestion` check (last cycle outcome). It never blocks readiness.
* **Single instance:** one API process while ingestion runs (no leader election).
* **Privacy:** advertiser nicknames are replaced by keyed pseudonyms before anything is stored, logged or returned ([ADR 0008](../decisions/0008-snapshot-storage-minimization-retention.md)).

## 6a. Opportunity engine (Phase 03)

```text
 IngestionService.run_cycle() ─▶ cycle listeners ─▶ OpportunityService.on_cycle()
               │ in-memory latest slices only (no provider call, no DB read)
               ▼
   fresh slices ─▶ domain.opportunity.find_opportunities (every buy ad × sell ad, every rail pair)
               │       evaluate_cycle: size, cash flows, profitability gate (§6b), warnings
               │       qualifies: thresholds + counterparty score (domain.merchant)
               ▼
   domain.opportunity_lifecycle.advance ─▶ DETECTED / ACTIVE / EXPIRED / INVALIDATED
               │ open set in memory ─────────────▶ GET /opportunities, /opportunities/engine
               ▼
   material changes buffered ─▶ flush on INGESTION_FLUSH_INTERVAL_SECONDS ─▶ opportunities
                                └▶ hourly purge of ended rows (OPPORTUNITY_RETENTION_DAYS)
```

* **Starts with ingestion:** the engine is enabled exactly when ingestion is. It adds no provider traffic.
* **Costs:** verified tariffs and the approved settlement profile, loaded from the database (§6b). Without them every result is gross only.
* **Start-up:** rows left open by a previous process are closed with `ENGINE_RESTARTED`; the in-memory state starts empty.
* **Isolation:** a failing engine never breaks ingestion. Listener exceptions are logged and swallowed, and a failed flush keeps changes buffered (capped at 2,000).
* **Reads:** `/opportunities?state=active` and `/opportunities/engine` read memory and re-check freshness at read time. `/opportunities?state=all`, `/opportunities/{id}` (fallback for ended ones) and `/merchants/{key}` read the database. `/merchants` reads memory. Every read passes the profitability gate again.
* Definition, lifecycle and retention: [ADR 0010](../decisions/0010-opportunity-definition-lifecycle.md). Merchant score: [ADR 0011](../decisions/0011-merchant-reliability-score.md). Formulas: FINANCIAL_PRECISION.md §8.

## 6b. Costs and the profitability gate (Phase 03A)

```text
 cost_profiles/tariffs/*.toml ──import──▶ tariff_versions, tariff_brackets  (PENDING_VERIFICATION)
 operator's *.local.toml ───────import──▶ settlement_profiles               (PENDING_VERIFICATION)
 operator command verify / reject ──────▶ cost_reviews                      (append-only)
                                              │
                       CostService (reloads periodically; too old ⇒ unusable)
                                              ▼
                       CostBook ─▶ ResolvedCosts (as of today)
                                              ▼
   market facts ─▶ domain.profitability.assess_cycle ─▶ BLOCKED + reasons   (no number)
                                              │      └▶ PASSED + projection
                                              ▼
                       opportunities ─▶ recheck at every read ─▶ API ─▶ UI
```

* **Single gate:** only `domain/profitability.py` computes net figures. New consumers (alerts, AI) must use `OpportunityService`, which applies it.
* **Writes** happen only through `scripts/cost_profiles.py`, run by the operator. The API stays GET-only.
* **Reads:** `/cost-profiles` (summary and per-pair status), `/cost-profiles/tariffs/{key}` (brackets, evidence, history), `/cost-profiles/simulation` (costs only, never a profit).
* Design: [ADR 0012](../decisions/0012-verified-tariffs-and-profitability-gate.md). Formulas: FINANCIAL_PRECISION.md §9.

## 6b. Aggregation and analytics (Phase 04)

```text
market_snapshots (NUMERIC summaries, 90 d)
   └▶ ingestion repository: date_bin(span, observed_at, origin = 2000-01-01 00:00 EAT)
        avg / min / max of best price and liquidity in SQL, NUMERIC; count of samples and failures
   └▶ app/domain/market_analytics.py (pure, Decimal)
        spread_series: best sell avg − best buy avg per bucket; only where both sides have a value
        market_analytics: rail stats, daily spread, by-hour spread, daily uptime (EAT days)
```

* `GET /markets/history/aggregate?buy_method&sell_method&bucket=5m|1h|1d&hours` returns both sides and the gross spread per bucket. Each bucket size has a maximum window, checked before storage is touched (422): 5m up to 72 h, 1h up to 30 days, 1d up to 90 days. That caps a response at 864 buckets per side.
* `GET /analytics/summary?days=1..30` builds every statistic from hourly buckets, plus provider alerts opened in the window.
* Buckets are aligned to midnight in `APP_TIMEZONE` (EAT), so daily and hourly statistics match the clock people read. Price averages are weighted by observations that had a price (`priced`); an empty book is a successful observation without one. Liquidity averages are weighted by every successful observation (an empty book counts as zero). Averages are rounded to 8 places (ROUND_HALF_EVEN), ratios to 10.
* `/analytics/summary` carries `freshness`, the age of its newest successful observation, separately from `generated_at`: a report computed now from data that stopped arriving yesterday is marked `STALE`.
* Spreads are **gross** (before any fee, tax or settlement charge) and never interpolated across a gap. They are context, not a profit figure. Net figures come only from the opportunity engine and its gate (ADR 0012).
* Large responses are gzip-compressed (ADR 0014).
* Measured on 76,032 synthetic rows (local Postgres, median of 3, uncompressed): the 5m/72 h cross-rail aggregate takes 327 ms and is 528 KB (45 KB gzip); 1h/30 d 158 ms; 1d/90 d 71 ms; analytics 7 d 124 ms; 30 d 410 ms.

## 6c. Alert delivery (Phase 05)

```text
IngestionService ──alert transition──▶ AlertService.on_provider_alert ─┐
OpportunityService ──changes (present())─▶ AlertService.on_opportunity_changes ─┤ rules (domain/notification.py)
                                                                                ▼
          suppressed ─▶ audit row          queued (≤ 100) ─▶ worker task ─▶ TelegramChannel.sendMessage
                                                               │ cap, spacing, retries, expiry
                                                               ▼
                                     notification_deliveries (sent / suppressed / failed, 90 d)
```

* The hooks only decide and queue; they never wait for Telegram. A failing hook is caught by the caller, so ingestion and the engine continue (tested).
* Only `NET_PROFITABLE` opportunities with a passed gate can be announced, once they are ACTIVE by default. Rules, quiet hours, the hourly cap and Telegram's per-chat limits are applied in that order; every outcome is recorded ([ADR 0015](../decisions/0015-telegram-alert-delivery.md)).
* `GET /notifications/status` reports the rules in effect, the limits and the counters, and says only whether credentials are configured. `GET /notifications/deliveries?status=` lists decisions newest first (stored rows plus those waiting for the next flush; a read never forces a write).
* Outbound only, to `api.telegram.org`. Nothing from Telegram reaches the system.

## 6d. Paper trading and backtesting (Phase 06)

```text
stored snapshots ──(CLI: scripts.simulation backtest)──┐
                                                       ▼
IngestionService ──cycle──▶ PaperTradingService ──▶ Simulator (domain/simulation.py, pure)
                                                       │ evaluator + profitability gate (Phase 03/03A)
                                                       │ execution assumptions + seeded draws
                                                       ▼
                                strategies · simulation_runs · paper_trades (all PAPER)
```

* One pure engine for backtests and the forward run. A step uses only what was recorded by then. Every net figure comes from the gate, less the friction the assumptions state ([ADR 0016](../decisions/0016-simulation-execution-assumptions.md)).
* Control is the operator CLI and configuration; the API stays GET-only (`/simulation/*`) ([ADR 0017](../decisions/0017-simulation-control-surface.md)). No simulation module imports a provider or an HTTP client (tested).
* The paper runner writes on the ingestion flush schedule. A restart closes the previous run as `STOPPED` and starts a new one.

## 6e. Ledger, reconciliation and portfolio (Phase 07)

```text
operator CLI (scripts.ledger) ─┬─ binance check-key / sync ──▶ BinanceAccountHistory ──signed GET──▶ Binance SAPI
                               │        (key checked before every fetch: read-only, IP-restricted)
                               ├─ statement import (mapped CSV) ──▶ parse_statement (strict)
                               ├─ accounts / entries / cycle / explain / reverse
                               ▼
                     LedgerRepository ──▶ ledger_accounts · journal_entries · postings (append-only,
                          │                balanced per currency at commit) · source_records ·
                          │                source_record_personal (Fernet) · reconciliation_*
                          ▼
API (GET only): /ledger/trial-balance · /ledger/entries · /ledger/cycles · /reconciliation · /portfolio
```

* **One rule per source.** Each Binance order or statement line becomes exactly one entry, under a stable key, so a repeated fetch or import creates nothing ([ADR 0018](../decisions/0018-signed-read-only-account-history-and-ledger.md)).
  * The fiat side of an order waits in a clearing account until a statement line moves it.
  * Reconciliation pairs orders with lines (exact amount, opposite direction, rail, time window) and lists everything else as an exception.
* **Signed requests run in the CLI process only.** The API process never imports `providers.binance_account` (tested). It holds no encryption key, so it can never return a personal field.
* **The portfolio** values holdings at the conservative bid of the running ingestion service's latest live snapshots ([ADR 0019](../decisions/0019-portfolio-valuation-conservative-bid.md)). Without them the value is `UNKNOWN`. Every ledger response is labelled `books: REAL`. The `PAPER` tables are separate.
* **Writes take a transaction-level advisory lock**, so two CLI runs cannot interleave.

## 6f. AI intelligence and anomalies (Phase 08)

```text
ingestion cycle ──listener──▶ AnomalyService (once per completed hour; no model)
                                 └─ hourly aggregates (SQL) ─▶ detect_anomalies (domain) ─▶ anomalies
                ──listener──▶ IntelligenceService.on_cycle ─▶ background task, when commentary is due
operator CLI (scripts.ai ask / commentary / eval) ──▶ IntelligenceService
     FactSource ─▶ FactSheet [F1..Fn] (aggregates, gross spreads, opportunities, anomalies)
          │  select_facts (keywords; no match → "not in the data", no model call)
          ▼
     TextModel.complete ──▶ verify_output (numbers ⊆ cited facts) ──▶ ai_outputs (every call)
API (GET only): /ai/status · /ai/outputs · /ai/outputs/{id} · /ai/anomalies
```

* **Facts in, words out** ([ADR 0020](../decisions/0020-ai-provider-data-sharing-and-guardrails.md)). The model sees only the fact sheet: no ad rows, pseudonyms, ledger or net figures. A text is shown only if every number in it matches a fact cited in the same sentence. Otherwise it is stored as `REJECTED`, and its text is never served.
* **No actions.** `services/ai` imports no alerting, simulation, ledger, cost or market-data provider code (tested). Questions come only from the CLI.
* **Off by default and contained.** With `AI_ENABLED=false`, no client or model exists and no listener is registered. Model calls run in a background task with a timeout, one at a time, under daily caps counted from storage, so they never delay ingestion.
* **Anomalies are statistics** ([ADR 0021](../decisions/0021-statistical-anomaly-detection.md)): median/MAD scores against a 7-day hourly baseline, deterministic, idempotent per hour, and independent of `AI_ENABLED`.

## 6g. Merchant ad actions (Phase 09, mock-only)

```text
operator CLI (scripts.merchant) ──▶ MerchantWorkflow ──▶ MerchantAds ──▶ MerchantSignedClient ──▶ /sapi/v1/c2c/agent/ads/*
     passphrase + TOTP + retyped price     │                (3 typed writes)    (2 write paths; writes_allowed() = False
                                           ▼                                    while LIVE_SEND_GATES_MET is False)
                    MerchantRepository: merchant_actions (state machine, triggers) · merchant_events (append-only)
                                        merchant_controls (kill switch, on by default) · market_snapshots (LIVE reference)
API, schedulers, Telegram, AI, frontend: no import of the merchant packages (tested)
```

* **Offline-first** ([ADR 0022](../decisions/0022-authorized-merchant-ad-management.md) §3): an ad's price is changed only while it is offline, read back exactly, and re-checked against fresh LIVE market data before it goes online. Any failed or uncertain step leaves it offline; an uncertain write is never retried.
* **Closed module.** `app/providers/binance_merchant/` is the only package besides the Phase 07 account-history client that signs requests, and the only one that may POST. It has no generic request method and refuses any body that changes more than the price.
* **Mock-only.** Every test runs against a fake Binance account; `LIVE_SEND_GATES_MET` keeps real sending impossible.

## 7. Frontend

* App Router with `cacheComponents` enabled. Pages are static shells, and live system data is fetched client-side from the API (`lib/api/client.ts`) with timeouts and abort handling.
* `SystemStatusProvider` polls `/system/info` and the active provider's health every 30 s. It feeds the top bar indicators and the overview page.
* Every market-data view shows a `DataModeBadge`. Mock mode also shows a simulation banner.
* The markets page polls `/ingestion/status` and `/markets/snapshots/latest` every 15 s (memory reads). Each slice shows a `FreshnessBadge`, the last failed attempt if any, and active alerts. Decimal strings are formatted with string arithmetic (`lib/format.ts`), never `parseFloat`.
* `/opportunities` polls `/opportunities/engine` and `/opportunities?state=active` every 15 s; each card shows projected net, or that net is withheld and why, data mode, freshness, warnings and an expandable cost breakdown. `/merchants` polls `/ingestion/status` and `/merchants` every 30 s and loads a counterparty's stored history on selection.
* `/settings/cost-profiles` shows every tariff with its brackets, source, status, history and the review commands, plus a cost simulator.
* **Phase 04.** Markets adds filters and sorting on the ad tables (in the browser, on the current snapshot), merchant grades (`/merchants`, every 5 min) and history charts (`/markets/history/aggregate`, every 60 s, six ranges from 6 h to 90 d) with a stale marker and a data table. Opportunities adds an Active / Recent toggle and a detail drawer with a freshness countdown and links to the underlying snapshot (`/markets#slice-<method>`) and counterparty (`/merchants#<pseudonym>`). `/analytics` polls `/analytics/summary` every 5 min. Charts use Lightweight Charts behind `lib/charts/adapter.ts`, the only place a decimal string becomes a number ([ADR 0013](../decisions/0013-chart-library-lightweight-charts.md)).
* **Phase 05.** `/alerts` polls `/notifications/status`, `/notifications/deliveries` and `/alerts?state=all` every 30 s: rules in effect, delivery counters, every decision with its reason, and provider alerts.
* **Phase 06.** `/paper-trading` polls `/simulation/paper` and `/simulation/runs` every 60 s and loads the picked run (refreshed while it runs): metrics, equity curve, cost breakdown, assumptions, sensitivity, cycles and limitations, all labelled `PAPER`.
* **Phase 07.** `/portfolio` polls `/portfolio` every 60 s: capital (or *Incomplete*), holdings with shares, the valuation with its price source and depth warning, clearing, realised results and costs. `/transactions` (every 60 s) shows the trial balance, open reconciliation exceptions, trade cycles and the journal with an account filter. Both are labelled *Real books*, and neither shows personal data.
* **Phase 08.** `/ai` polls `/ai/status`, `/ai/outputs` and `/ai/anomalies` every 60 s. It shows whether prompts go to a local or a cloud host, the anomalies (labelled *Statistical · no AI*), and commentary and answers labelled *AI-generated · not financial advice*, each with its cited facts and source records. It has no input: questions are asked from the CLI.
* Planned sections render an explicit "Planned · Phase N" page with no data.

## 8. Runtime and deployment (current)

* Native: `uv run python -m app` (API on 127.0.0.1:8000) and `pnpm dev` (web on :3000).
* Database: Neon project `billowing-wind-85950469`, branch `production` (pooled URL for the app, direct URL for Alembic). Local Docker Postgres for development and tests.
* Docker Compose (local only, ports bound to 127.0.0.1): `db` (Postgres 17), one-shot `migrate`, `api`, `web`. Containers run as non-root (UID 10001) with health checks.
* Production deployment (Oracle Cloud VPS + Cloudflare Tunnel) is **not** configured. It also requires authentication (Phase 10) or a strictly private network (`PRIVATE_DEPLOYMENT_ACKNOWLEDGED=true`).

## 9. Known architectural limits

* Rate limiting and health caches are per process (in memory). Multiple replicas need a shared store.
* The client IP behind a proxy or tunnel is the proxy's IP (`proxy_headers` disabled), so rate limiting is effectively global behind Cloudflare. Revisit with trusted-proxy configuration at deployment.
* The sync DB engine runs in worker threads. Phase 02 ingestion writes about 6 snapshots (≈ 105 ad rows) per ≈ 78 s cycle in one transaction, far below what this design handles; revisit only on measured need (ADR 0005).
* The paper runner is per process too: one strategy per API instance (ADR 0017).
* Alert delivery is per process too: its queue, limits and dedup memory are not shared (ADR 0015).
* Ingestion is single-instance and in-process (ADR 0007). Running several API processes with ingestion on would duplicate polling and writes, and each process would run its own opportunity engine, closing the other's open rows at start-up.
* The engine evaluates every buy ad against every sell ad: with 3 rails and 20 ads per slice that is at most 3 × 3 × 20 × 20 = 3,600 pure-Decimal evaluations per cycle. Measured with all 3,600 profitable before costs: about 0.4 s blocked and 0.55 s with verified costs, once per cycle on the event loop (other requests wait that long).
