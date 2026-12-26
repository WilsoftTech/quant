# Wilsoft Quant

**Market Intelligence. Precision Trading.** A P2P cryptocurrency market-intelligence platform by Wilsoft Labs, starting with **USDT/UGX** on Binance P2P (MTN MoMo, Airtel Money, bank transfer).

> **Status: Phase 08 (AI market intelligence) implemented**, on top of Phases 01–07. No net profit is shown until you have verified every charge on a route. The system is **read-only**: it analyses opportunities but cannot place trades, move funds or release escrow. Opportunities are indicative, not financial advice. There is **no authentication yet**, so run it only on localhost or a protected private network. See [ROADMAP.md](ROADMAP.md).

## Contents
[Overview](#overview) · [Architecture](#architecture) · [Prerequisites](#prerequisites) · [Installation](#installation) · [Environment](#environment-setup) · [Local development](#local-development) · [Ledger](#ledger-statements-and-reconciliation-real-books) · [Backups](#backups-and-point-in-time-restore) · [Docker](#docker) · [Testing](#testing) · [API](#api) · [Limitations](#current-limitations) · [Troubleshooting](#troubleshooting)

## Overview

| Area | State after Phase 09 |
|---|---|
| Backend | FastAPI: health/readiness, system info, provider registry, provider health, supported markets, ingestion status, latest snapshots, market history and bucketed aggregates (SQL, NUMERIC), analytics summary, alerts, notification status and deliveries, opportunities, paper-trading runs and strategies, cost profiles and cost simulation, merchants, ledger (trial balance, journal, trade cycles), reconciliation, portfolio, AI status, outputs and anomalies; gzip for large responses |
| Market data | Mock provider (explicit opt-in, labelled *simulation*) and Binance P2P provider (public endpoints verified live 2026-12-20) |
| Ingestion | In-process scheduler (off by default): polls every payment method in both directions, spaced requests, jittered exponential backoff, freshness/staleness, provider alerts, hourly retention ([ADR 0007](docs/decisions/0007-in-process-ingestion-scheduler.md)) |
| Storage | NUMERIC snapshot summaries (90 days) and ad-level rows (7 days); advertiser nicknames replaced by an HMAC pseudonym ([ADR 0008](docs/decisions/0008-snapshot-storage-minimization-retention.md)); opportunities (ended ones 90 days) ; append-only tariffs, reviews and settlement profiles |
| Opportunity engine | Same-rail and cross-rail buy-then-sell cycles after every ingestion cycle: sizing within every known bound, conservative rounding, thresholds, lifecycle `DETECTED → ACTIVE → EXPIRED / INVALIDATED`, merchant reliability score ([ADR 0010](docs/decisions/0010-opportunity-definition-lifecycle.md), [0011](docs/decisions/0011-merchant-reliability-score.md)) |
| Costs | Versioned tariffs with source evidence and review history; explicit settlement routes; one profitability gate that withholds net profit unless every charge is verified, in force and applicable ([ADR 0012](docs/decisions/0012-verified-tariffs-and-profitability-gate.md)) |
| Alerts | Telegram `sendMessage` to one chat, outbound only (off by default): net-profitable opportunities (verified costs only, once confirmed) and provider alerts; dedup, Telegram-safe spacing, hourly cap, bounded retries, quiet hours, daily digest; every decision audited ([ADR 0015](docs/decisions/0015-telegram-alert-delivery.md)) |
| Paper trading | Deterministic backtests of versioned strategies over stored snapshots, with modelled latency, cancellations, timeouts, partial fills and transfer failures; metrics, sensitivity and bit-for-bit verification; optional forward paper run on live snapshots (off by default). Every result labelled `PAPER`; nothing is ever ordered ([ADR 0016](docs/decisions/0016-simulation-execution-assumptions.md), [0017](docs/decisions/0017-simulation-control-surface.md)) |
| Accounting | The operator's real books (`REAL`, separate from `PAPER`): double-entry ledger balanced per currency in the domain and at commit, append-only with reversals; Binance P2P order history through a signed, read-only key checked before every fetch; mapped CSV statement imports with encrypted personal fields; reconciliation with an exceptions queue; portfolio valued at the conservative bid. Every write is an operator CLI command ([ADR 0018](docs/decisions/0018-signed-read-only-account-history-and-ledger.md), [0019](docs/decisions/0019-portfolio-valuation-conservative-bid.md)) |
| AI intelligence | Off by default. Statistical anomaly detection (robust median/MAD scores, no model) on hourly aggregates. Commentary and CLI questions from a numbered fact sheet, through local Ollama or, by explicit choice, OpenAI. A number guard rejects any number that the cited facts do not contain. Daily caps, a kill switch and an audit of every call. No action is ever taken ([ADR 0020](docs/decisions/0020-ai-provider-data-sharing-and-guardrails.md), [0021](docs/decisions/0021-statistical-anomaly-detection.md)) |
| Merchant ads | **Mock-only; no real write can be sent.** Operator CLI for the operator's own ads: reprice a fixed-price ad offline-first (offline → reprice → exact read-back → guardrails re-checked on fresh LIVE data → publish → post-publish check, fail-safe Offline), and emergency Offline. Each action needs the passphrase, a TOTP code and, for a reprice, the price typed again. Kill switch (on by default), daily cap, dry run by default, audited state machine enforced by the database. Real sending stays off in code until every live-send gate is met ([ADR 0022](docs/decisions/0022-authorized-merchant-ad-management.md), [0023](docs/decisions/0023-operator-confirmation-mfa.md)) |
| Financial core | Decimal-only money, quantity and rate types; documented rounding policy |
| Database | SQLAlchemy 2 + Alembic (`0009`); Neon provisioned (Postgres only, at `0008` since 2026-12-26; `0009` not applied there yet); local Postgres via Docker |
| Frontend | Next.js terminal shell: overview; markets (ingestion status, alerts, filterable ad tables with merchant grades, price/spread/liquidity charts from 6 h to 90 d); opportunities (active and recent, detail drawer with cost breakdown, freshness countdown and links to the snapshot and counterparty); merchants (scores, stored history, deep links); analytics (rail comparison, daily and by-hour gross spread, provider uptime); alerts (rules in effect, deliveries, suppressions, failures); paper trading (runs, metrics, equity curve, cost breakdown, sensitivity, cycles, limitations); portfolio (capital, holdings, valuation source, realised results, costs); transactions (trial balance, reconciliation exceptions, trade cycles, journal); AI (anomalies, commentary and answers with their facts and sources, labelled *AI-generated*); settings with cost profiles and cost simulator. Accessibility audited with axe in a real browser ([ADR 0013](docs/decisions/0013-chart-library-lightweight-charts.md), [0014](docs/decisions/0014-motion-polling-compression.md)) |
| Docs | Architecture, precision (incl. opportunity formulas), data model, threat model, Binance feasibility report, ADRs 0001–0023, Binance C2C merchant-ads record, Telegram Bot API, Binance C2C order-history, Ollama and OpenAI Responses verification, phase plans and reports |

## Architecture

```text
apps/web (Next.js 16)  ──GET──▶  services/api (FastAPI modular monolith)  ──▶  Binance P2P (read-only)
                                        │
                                        └──▶ PostgreSQL (Neon / local Docker)
```

Details: [docs/architecture/SYSTEM_ARCHITECTURE.md](docs/architecture/SYSTEM_ARCHITECTURE.md). Decisions: [docs/decisions](docs/decisions/README.md).

```text
apps/web/            Next.js app (app/, components/, features/, hooks/, lib/, types/, tests/)
services/api/        FastAPI app (app/{api,core,database,domain,providers,schemas,services}), migrations/, tests/, scripts/
docs/                api/, architecture/, security/, decisions/, phases/
infra/postgres/      local database init script (creates the isolated test DB)
.github/workflows/   CI
```

## Prerequisites

| Tool | Version used | Notes |
|---|---|---|
| Python | 3.13 (3.12+ supported) | |
| [uv](https://docs.astral.sh/uv/) | 0.14 | Python dependency manager (lockfile `services/api/uv.lock`) |
| Node.js | 24.15+ (24.22 used) | Vitest 5 / jsdom 31 require Node 24.15+ |
| pnpm | 10.x | lockfile `apps/web/pnpm-lock.yaml` |
| Docker Desktop / Engine | 28.x | optional for native dev; needed for local Postgres and the Compose stack |

Install uv with `pip install uv` or the official installer. If `uv` is not on your `PATH` after a `pip --user` install, use `py -3.13 -m uv …` (Windows) or `python3 -m uv …` in place of `uv …`.

## Installation

```bash
git clone <repo> wilsoft-quant && cd wilsoft-quant

# Backend
cd services/api
uv sync                 # creates .venv from uv.lock (includes dev tools)
cd ../..

# Frontend
cd apps/web
pnpm install --frozen-lockfile
cd ../..
```

## Environment setup

| File | Copy from | Purpose |
|---|---|---|
| `.env` | `.env.example` | Docker Compose only: `LOCAL_POSTGRES_PASSWORD` |
| `services/api/.env` | `services/api/.env.example` | API settings (all variables documented inline) |
| `apps/web/.env.local` | `apps/web/.env.example` | Public build-time settings (`NEXT_PUBLIC_*`, never secrets) |

**PowerShell**
```powershell
Copy-Item .env.example .env
Copy-Item services/api/.env.example services/api/.env
Copy-Item apps/web/.env.example apps/web/.env.local
# Set LOCAL_POSTGRES_PASSWORD in .env, e.g. generate one:
py -3.13 -c "import secrets; print(secrets.token_urlsafe(24))"
```

**Linux / macOS**
```bash
cp .env.example .env
cp services/api/.env.example services/api/.env
cp apps/web/.env.example apps/web/.env.local
python3 -c "import secrets; print(secrets.token_urlsafe(24))"   # paste into .env
```

Key API settings:

| Variable | Default (example) | Meaning |
|---|---|---|
| `MARKET_DATA_PROVIDER` | `mock` | `mock` or `binance`. Exactly one is active. |
| `MOCK_DATA_ENABLED` | `true` | Must be `true` to use mock. Forbidden in production. |
| `BINANCE_ENABLED` | `false` | Set `true` (with `MARKET_DATA_PROVIDER=binance`) for live public P2P data. No API key needed. |
| `DATABASE_URL` / `DIRECT_DATABASE_URL` | empty | Neon pooled / direct URLs. Optional in development; required for ingestion. |
| `INGESTION_ENABLED` | `false` | Background polling and storage of snapshots. Needs a database and `ADVERTISER_PSEUDONYM_KEY`. |
| `INGESTION_INTERVAL_SECONDS` | `60` | Each (direction, payment method) query runs at most once per interval (minimum 30). |
| `INGESTION_FLUSH_INTERVAL_SECONDS` | `0` | `0` writes every cycle; e.g. `900` batches writes so Neon can scale to zero. |
| `ADVERTISER_PSEUDONYM_KEY` | empty | HMAC key (≥ 32 characters). Nicknames are never stored. |
| `ADVERTISEMENT_RETENTION_DAYS` / `MARKET_SUMMARY_RETENTION_DAYS` | `7` / `90` | Retention of ad-level rows / snapshot summaries. |
| `OPPORTUNITY_MIN_NET_PROFIT` / `OPPORTUNITY_MIN_NET_RETURN_RATIO` / `OPPORTUNITY_MIN_COUNTERPARTY_SCORE` | `0` / `0` / `0` | Thresholds (fiat, ratio, score 0–1). The score applies to every opportunity, the net thresholds only when net profit is known. |
| `OPPORTUNITY_MAX_PER_RAIL_PAIR` / `OPPORTUNITY_RETENTION_DAYS` | `5` / `90` | Open opportunities per (buy rail, sell rail) / retention of ended ones. |
| `TELEGRAM_ALERTS_ENABLED` / `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | `false` / empty / empty | Alert delivery to one Telegram chat. On, it needs the token (from @BotFather, a secret) and a chat id. |
| `ALERT_MIN_NET_RETURN_RATIO` / `ALERT_MIN_NET_PROFIT` / `ALERT_MIN_SIZE` / `ALERT_MIN_MERCHANT_SCORE` / `ALERT_RAILS` | `0` / `0` / `0` / `0` / all | Alert rules on top of the gate: only net-profitable opportunities are ever announced. |
| `ALERT_QUIET_HOURS_START` / `_END`, `ALERT_DAILY_DIGEST_ENABLED` / `_HOUR`, `TELEGRAM_MAX_MESSAGES_PER_HOUR` | none, `false` / `8`, `20` | Quiet window (local time), daily digest, hourly cap. |
| `PAPER_TRADING_ENABLED` / `PAPER_STRATEGY_KEY` / `PAPER_STRATEGY_VERSION` | `false` / empty / latest | Forward paper trading of one stored strategy on incoming snapshots (simulated only). On, it needs ingestion, a database and a key. |
| `PAPER_SEED` / `PAPER_ASSUMPTIONS_FILE` / `SIMULATION_RETENTION_DAYS` | `1` / defaults / `180` | Seed and execution assumptions (TOML `[assumptions]`) of the paper run; retention of finished runs. |
| `BINANCE_ACCOUNT_HISTORY_ENABLED` / `BINANCE_API_KEY` / `BINANCE_API_SECRET` | `false` / empty / empty | Signed, read-only order-history sync from the ledger CLI. On, it needs a key with **Enable Reading only**, IP-restricted (checked before every fetch). The API process never uses it. |
| `BINANCE_RECV_WINDOW_MS` | `5000` | `recvWindow` of signed requests (1,000–60,000). |
| `LEDGER_ENCRYPTION_KEYS` | empty | Comma-separated Fernet keys (`scripts.ledger key generate`); the first encrypts, all decrypt. Needed to import statements with personal fields. Set it for the CLI only, never for the API. |
| `LEDGER_PERSONAL_DATA_RETENTION_DAYS` / `LEDGER_CONFIG_FILE` | `365` / empty | When `purge-personal` deletes encrypted personal fields; the ledger TOML whose `[reconciliation]` rules the API reports. |
| `ANOMALY_DETECTION_ENABLED` / `ANOMALY_BASELINE_DAYS` / `ANOMALY_THRESHOLD` / `ANOMALY_RETENTION_DAYS` | `false` / `7` / `3.5` / `90` | Statistical anomaly detection once per completed hour. Needs ingestion and a database. No model involved. |
| `MERCHANT_ACTIONS_ENABLED` / `MERCHANT_DRY_RUN` | `false` / `true` | Phase 09 merchant ad actions from `scripts.merchant` only. On, it needs a database, live Binance data and a separate `BINANCE_MERCHANT_API_KEY`. Real writes are impossible in this build whatever these say (ADR 0022 §9–§10). |
| `AI_ENABLED` / `AI_PROVIDER` / `AI_MODEL` | `false` / `ollama` / empty | AI commentary and answers. On, it needs a database and a model. `openai` sends aggregated facts to OpenAI and needs `OPENAI_API_KEY`. |
| `OLLAMA_BASE_URL` / `OPENAI_API_KEY` | `http://localhost:11434` / empty | Ollama must be on a loopback or private address; `:cloud` models are refused. The OpenAI key is a secret. |
| `AI_MAX_REQUESTS_PER_DAY` / `AI_MAX_TOKENS_PER_DAY` / `AI_REQUEST_TIMEOUT_SECONDS` / `AI_MAX_OUTPUT_TOKENS` | `50` / `200000` / `60` / `1200` | Daily caps (local midnight) and per-call limits. |
| `AI_COMMENTARY_INTERVAL_HOURS` / `AI_WINDOW_HOURS` / `AI_OUTPUT_RETENTION_DAYS` | `0` (off) / `24` / `90` | Scheduled commentary (needs ingestion), the facts' time window, retention of outputs. |
| `LIVE_TRADING_ENABLED`, `WITHDRAWALS_ENABLED`, `PAYMENT_AUTOMATION_ENABLED` | `false` | **Setting any to `true` aborts startup.** |

The API validates configuration at startup and refuses unsafe combinations (mock or debug in production, wildcard CORS, non-Binance hosts, missing database in production, …).

## Local development

Run the API and web app in two terminals.

**API**: http://127.0.0.1:8000 (docs at `/docs`)
```powershell
cd services/api
uv run python -m app
```

**Web**: http://localhost:3000
```powershell
cd apps/web
pnpm dev
```

**Optional local database**
```powershell
docker compose up -d db
# then, in services/api/.env (port 5433 on localhost):
#   DATABASE_URL=postgresql://wilsoft:<LOCAL_POSTGRES_PASSWORD>@127.0.0.1:5433/wilsoft_quant
#   DIRECT_DATABASE_URL=<same>
cd services/api
uv run alembic upgrade head
```

**Switch to live Binance P2P data** (read-only public endpoints): in `services/api/.env` set `MARKET_DATA_PROVIDER=binance`, `BINANCE_ENABLED=true`, `MOCK_DATA_ENABLED=false`, then restart the API.

**Turn on ingestion** (needs a migrated database):
```powershell
cd services/api
uv run alembic upgrade head
uv run python -c "import secrets; print(secrets.token_urlsafe(48))"   # paste as ADVERTISER_PSEUDONYM_KEY
# in services/api/.env: INGESTION_ENABLED=true, ADVERTISER_PSEUDONYM_KEY=<value>
uv run python -m app
```
The Markets page then shows ingestion status, open alerts and the latest ads per payment method; the Opportunities and Merchants pages fill after the first cycle. Run only **one** API instance with ingestion on. On Neon, polling keeps the compute awake (cost): set `INGESTION_FLUSH_INTERVAL_SECONDS=900` or keep ingestion off when not needed. One manual cycle without the scheduler: `uv run python -m scripts.ingest_once --dry-run` (drop `--dry-run` to store).

### Cost profiles (net profitability)
Net profit stays withheld until every charge on a route has been verified by a person. The commands use `DATABASE_URL`; run them in `services/api` after `alembic upgrade head`.

```powershell
# 1. Load the published tariffs. They start as PENDING_VERIFICATION.
uv run python -m scripts.cost_profiles import cost_profiles/tariffs/mtn_ug.toml --by "Your Name"   # repeat per file
uv run python -m scripts.cost_profiles list

# 2. Compare one with its source (Settings > Cost Profiles shows it too), then record the decision.
uv run python -m scripts.cost_profiles show mtn-ug-wallet-send
uv run python -m scripts.cost_profiles verify mtn-ug-wallet-send --version 1 --sha256 <first 12+ characters> --reviewer "Your Name" --effective-from YYYY-MM-DD --reverify-days 90 --note "What you compared"

# 3. Describe your own routes, limits and buffers, import the file, and verify it the same way.
Copy-Item cost_profiles/example.toml cost_profiles/mine.local.toml
```
A charge shown as unknown needs a corrected file with evidence, imported as a new version. A new version blocks the tariff until it is reviewed. `reject` also revokes an earlier verification.

### Paper trading and backtests
Everything here is simulated and labelled `PAPER`: no order is ever placed. A strategy can only enter cycles whose net figure passed the gate, so nothing is traded until a route's tariffs are verified. Run in `services/api` after `alembic upgrade head`:

```powershell
uv run python -m scripts.simulation strategy import strategies/example.toml --by "Your Name"   # adapt the limits first
uv run python -m scripts.simulation backtest mtn-same-rail-example --days 7 --seed 1 --assumptions strategies/assumptions.toml --by "Your Name"
uv run python -m scripts.simulation runs
uv run python -m scripts.simulation show <run id>
uv run python -m scripts.simulation verify <run id>   # replays it and compares the hashes
```
The Paper Trading page shows the runs. A forward run starts with the API when `PAPER_TRADING_ENABLED=true` and `PAPER_STRATEGY_KEY` are set (ingestion on).

### Ledger, statements and reconciliation (real books)
These are your real books, labelled `REAL`. Nothing here moves money. Keep your own configuration, statements and keys out of git: `services/api/ledger/` ignores everything except the `*.example.toml` files. Run in `services/api` after `alembic upgrade head`:

```powershell
uv run python -m scripts.ledger key generate                    # put the key in LEDGER_ENCRYPTION_KEYS (CLI env only) and back it up
copy ledger\ledger.example.toml ledger\ledger.toml              # adapt accounts, rails and the statement column mapping
uv run python -m scripts.ledger accounts import ledger/ledger.toml --by "Your Name"
uv run python -m scripts.ledger entries post ledger/opening.toml --by "Your Name"     # opening balances (see opening.example.toml)
uv run python -m scripts.ledger statement import ledger/statements/mtn-2026-12.csv --source mtn-momo --config ledger/ledger.toml --by "Your Name"
uv run python -m scripts.ledger binance check-key               # needs BINANCE_ACCOUNT_HISTORY_ENABLED=true and the key
uv run python -m scripts.ledger binance sync --days 30 --by "Your Name"
uv run python -m scripts.ledger reconcile --config ledger/ledger.toml --by "Your Name"
uv run python -m scripts.ledger report --config ledger/ledger.toml   # matches, open exceptions, explanations
uv run python -m scripts.ledger explain <record id> --note "Own top-up" --reclassify-to equity:owner:ugx --by "Your Name"
uv run python -m scripts.ledger cycle create 2026-12-25-a --entry binance:order:<n> --entry binance:order:<m> --description "MTN buy, Airtel sell" --by "Your Name"
uv run python -m scripts.ledger trial-balance                   # zero per currency, always
uv run python -m scripts.ledger purge-personal                  # after LEDGER_PERSONAL_DATA_RETENTION_DAYS
```

* **Corrections.** Entries never change: `entries reverse <key> --reason … --by …` posts the reversal, then you post the correct entry.
* **Statement formats are not known yet.** The example mapping's column names are placeholders. Map the headers of your own export, and check the first import with `report` and `trial-balance`.
* **Undocumented Binance semantics.** Maker orders are stored but not posted, and they appear as exceptions. Commissions carry a warning. See [docs/api/BINANCE_C2C_ORDER_HISTORY.md](docs/api/BINANCE_C2C_ORDER_HISTORY.md).
* The Portfolio and Transactions pages show the result.

### AI market intelligence
Off by default. Anomalies are statistics, not AI. Commentary and answers come from a model and are labelled *AI-generated*. A model only sees the fact sheet (`facts` prints it). Its output is shown only when every number matches a cited fact. Run in `services/api`:

```powershell
uv run python -m scripts.ai facts                  # the fact sheet a model would see (no model call)
uv run python -m scripts.ai detect --hours 48      # anomalies over stored history (no model)
uv run python -m scripts.ai commentary             # needs AI_ENABLED=true and a model
uv run python -m scripts.ai ask "Which rail had the widest spread?"
uv run python -m scripts.ai outputs                # recent outputs, rejected ones included
uv run python -m scripts.ai show <output id>
uv run python -m scripts.ai usage                  # calls and tokens today against the caps
uv run python -m scripts.ai eval                   # the evaluation set against the configured model (not stored)
```

* **Local (default).** Install [Ollama](https://ollama.com), `ollama pull <model>`, and set `AI_MODEL` to it. Set `OLLAMA_NO_CLOUD=1` for the Ollama server so that it never forwards to Ollama's cloud.
* **OpenAI (explicit).** Set `AI_PROVIDER=openai`, `OPENAI_API_KEY` and a model, e.g. `gpt-6-luna`. Aggregated market facts (no personal data, no net figures) then leave the host. See [docs/api/OPENAI_RESPONSES_API.md](docs/api/OPENAI_RESPONSES_API.md).
* Questions are asked only from the CLI. The `/ai` page and the API are read-only.

### Merchant ad actions (Phase 09, mock-only)
Operator-confirmed changes to **your own** ads only. Dry run is the default, and this build cannot send a real write: `LIVE_SEND_GATES_MET` stays `False` until every gate of [ADR 0022 §9](docs/decisions/0022-authorized-merchant-ad-management.md) is met. The Binance app is always the first emergency path.

```bash
cd services/api
uv run python -m scripts.merchant mfa enroll --by "Your Name"       # passphrase + authenticator app
uv run python -m scripts.merchant kill-switch status                 # on after the migration
# Before any reprice: set MERCHANT_STATUS_ONLINE_CODE / _OFFLINE_CODE from a verified read
# (ADR 0022 §9 gate 4; unset, every action is refused), then clear the switch (passphrase + code):
uv run python -m scripts.merchant kill-switch off --reason "checked" --by "Your Name"
uv run python -m scripts.merchant ads                                # your ads (read only)
uv run python -m scripts.merchant propose reprice <advNo> --price 4310.50 --payment-method MTNMobileMoney --by "Your Name"
uv run python -m scripts.merchant confirm <action id> --by "Your Name"   # passphrase, code, price typed again
uv run python -m scripts.merchant propose offline <advNo> --by "Your Name" # emergency; also sets the kill switch
uv run python -m scripts.merchant actions                            # the audited history
```

### Backups and point-in-time restore
Real books make backups mandatory before you rely on them.

* **Neon.** Point-in-time restore is limited by your plan's restore window. Check that window in the Neon console, and confirm that it covers at least the time between your exports. Branching from a past point in time is the restore test: run it once and record it. The ledger needs no special handling: it is ordinary tables.
* **Local export.** For an offline copy, run `pg_dump --format=custom --no-owner "$DIRECT_DATABASE_URL" > wilsoft-YYYYMMDD.dump`. Store it encrypted, outside the repository. Restore only into a scratch or `_test` database first.
* **Keys.** `LEDGER_ENCRYPTION_KEYS` is not in the database. Without it, personal fields cannot be decrypted (the books stay intact). Back the keys up separately from the dumps.

## Docker

```bash
cp .env.example .env    # set LOCAL_POSTGRES_PASSWORD
docker compose up --build
```

Services: `db` (Postgres 17), `migrate` (one-shot `alembic upgrade head`), `api` (:8000) and `web` (:3000). All ports bind to `127.0.0.1`. Containers run as non-root with health checks. Stop with `docker compose down` (add `-v` to delete the local database volume).

> Verified in Phase 01: all images build, the migration applies, and `api`/`web` reach healthy. See the [Phase 01 report](docs/phases/PHASE_01_IMPLEMENTATION_REPORT.md).

## Testing

**Backend** (`services/api`):
```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy                    # strict
uv run pytest                  # unit + API tests; DB tests skip without TEST_DATABASE_URL
```

Database tests (isolated DB; the name must end in `_test`):
```powershell
docker compose up -d db
$env:TEST_DATABASE_URL = "postgresql://wilsoft:<password>@127.0.0.1:5433/wilsoft_quant_test"
uv run pytest
```
```bash
TEST_DATABASE_URL=postgresql://wilsoft:<password>@127.0.0.1:5433/wilsoft_quant_test uv run pytest
```

Live Binance feasibility (real network calls, excluded from CI):
```bash
uv run pytest -m live
uv run python -m scripts.binance_feasibility --payment-method MTNMobileMoney
```

Telegram test message (real network call, manual, needs `TELEGRAM_ALERTS_ENABLED=true` with a token and chat id):
```bash
uv run python -m scripts.telegram_test   # prints the result code and message id, never the token
```

AI evaluation against the configured model (real model calls, manual, counts against the daily caps):
```bash
uv run python -m scripts.ai eval   # exit code 0 only when every threshold is met
```

**Frontend** (`apps/web`):
```bash
pnpm typecheck && pnpm lint && pnpm test && pnpm build
```

CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs all of the above (except live tests), plus a migration round trip and dependency audits (`pip-audit`, `pnpm audit`).

## API

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Liveness (no dependencies) |
| GET | `/ready` | Readiness. 503 if a mandatory dependency fails. Providers are reported but optional. |
| GET | `/api/v1/system/info` | Version, environment, data mode, active provider, safety posture |
| GET | `/api/v1/providers` | Providers and their verified capability classification |
| GET | `/api/v1/providers/{provider_id}/health` | Provider health (cached per `PROVIDER_HEALTH_CACHE_SECONDS`) |
| GET | `/api/v1/markets/supported` | Configured markets, payment methods, freshness, availability |
| GET | `/api/v1/ingestion/status` | Scheduler state, last cycle, backoff, freshness counts, open alerts, retention |
| GET | `/api/v1/markets/snapshots/latest` | Newest snapshot per (direction, payment method) with its ads, freshness-labelled. Empty when ingestion is off. |
| GET | `/api/v1/markets/history?direction=USER_BUYS_ASSET&payment_method=MTNMobileMoney&hours=24` | Stored summaries for one slice (1–72 h). 503 without a database. |
| GET | `/api/v1/markets/history/aggregate?buy_method=MTNMobileMoney&sell_method=airtelmoney&bucket=5m&hours=72` | Both sides averaged per bucket (`5m` ≤ 72 h, `1h` ≤ 720 h, `1d` ≤ 2160 h) and the gross spread where both have a value. 503 without a database. |
| GET | `/api/v1/analytics/summary?days=7` | Rail comparison, daily and by-hour gross spread per rail pair, daily provider uptime (1–30 days, EAT). 503 without a database. |
| GET | `/api/v1/alerts?state=active\|all&limit=50` | Provider and data-quality alerts, newest first. 503 without a database. |
| GET | `/api/v1/notifications/status` | Alert rules in effect, delivery limits and counters. Never returns the token or chat id. |
| GET | `/api/v1/notifications/deliveries?status=SENT\|SUPPRESSED\|FAILED&limit=50` | Alert decisions, newest first (the audit log; this process's memory without a database) |
| GET | `/api/v1/simulation/paper` | The forward paper runner: strategy, open cycles, results so far (PAPER) |
| GET | `/api/v1/simulation/strategies` | Stored strategy versions. 503 without a database. |
| GET | `/api/v1/simulation/runs?kind=all\|BACKTEST\|PAPER&limit=50` | Backtests and paper runs, newest first. 503 without a database. |
| GET | `/api/v1/simulation/runs/{id}` | One run: assumptions, metrics, sensitivity, equity curve, limitations |
| GET | `/api/v1/simulation/runs/{id}/cycles?limit=200` | The simulated cycles of a run, in order |
| GET | `/api/v1/opportunities?state=active\|all&limit=50` | Active opportunities (memory, freshness re-checked) or recent history (database; 503 without one) |
| GET | `/api/v1/opportunities/{id}` | One opportunity with its full cost breakdown, size bounds and warnings |
| GET | `/api/v1/opportunities/engine` | Engine state, thresholds and counters |
| GET | `/api/v1/cost-profiles` | Tariffs with status, settlement profile and what blocks each rail pair. 503 without a database. |
| GET | `/api/v1/cost-profiles/tariffs/{key}` | Every version of a tariff: brackets, evidence, reviews |
| GET | `/api/v1/cost-profiles/simulation` | Costs of a route or a single tariff at given prices. Never returns a profit. |
| GET | `/api/v1/merchants` | Counterparties in the newest snapshots with reliability score and grade (pseudonyms only) |
| GET | `/api/v1/merchants/{advertiser_key}` | Stored observation history of one pseudonym (database; 503 without one) |
| GET | `/api/v1/ledger/trial-balance` | Accounts with balances, and the sum per currency (zero when balanced). Real books; 503 without a database. |
| GET | `/api/v1/ledger/entries?account=assets:mtn:ugx&limit=50` | Journal entries with their postings, newest first, optionally for one account |
| GET | `/api/v1/ledger/cycles` | Trade cycles with their state, realised result, residual and costs |
| GET | `/api/v1/reconciliation` | Matches, open exceptions and explanations under the configured rules (no personal data) |
| GET | `/api/v1/portfolio` | Holdings, capital at the conservative bid with its price source, clearing, realised results, costs |
| GET | `/api/v1/ai/status` | AI on or off, provider, model, local or cloud and its host, caps and today's usage, detector settings |
| GET | `/api/v1/ai/outputs?kind=COMMENTARY\|ANSWER&include_rejected=false&limit=20` | Stored commentary and answers with their cited facts and sources. Rejected or failed outputs never return text. 503 without a database. |
| GET | `/api/v1/ai/outputs/{id}` | One output with every fact of its sheet |
| GET | `/api/v1/ai/anomalies?hours=24&limit=50` | Statistical anomalies, newest first (1–720 h). 503 without a database. |

Success: `{"data": …, "meta": {"request_id", "generated_at", "data_mode"}}`. Error: `{"error": {"code", "message", "request_id", "details"}}`. Decimals are strings. Every response has an `X-Request-ID`. Interactive docs: http://127.0.0.1:8000/docs (disabled in production).

## Current limitations
* Read-only by design. Opportunities are analysis only. The ledger reconciles nothing real yet: no Binance key and no statement samples exist, so the signed adapter is tested against mocked responses only and the statement mappings are placeholders. Telegram alerts are informational and outbound only, and no opportunity alert can go out until a route's tariffs are verified. Chart and analytics spreads are gross, before any cost.
* Paper results rest on execution assumptions that are guesses until Phase 07 reconciliation, cover at most the 7 days of ad history, and model fills between snapshots instead of observing them. Past results do not predict future ones.
* AI text can be wrong without a number: the guard checks numbers and citations, not meaning. Numbers written as words are not caught (the prompt forbids them). The evaluation passed with OpenAI `gpt-6-luna` (18 cases); no local model has been tested. Anomaly thresholds are conventions, not calibrated on this market.
* CoinGecko reference prices were deferred from Phase 04 and are not implemented.
* No net profit is shown until every charge on a route is verified. The shipped tariffs are unverified, and 10 of 17 charges are not published in full by the provider. The Binance limit unit is still undocumented, so every opportunity carries a `LIMIT_UNIT_UNVERIFIED` warning (feasibility report §14).
* Ingestion runs in the API process: one instance only (ADR 0007). Ad-level history covers 7 days. The opportunity engine runs only while ingestion is on.
* No authentication: do not expose publicly.
* Binance public endpoints: no published rate limits or SLA, top 20 ads per query, limit units undocumented, commercial terms unresolved ([feasibility report](docs/api/BINANCE_P2P_FEASIBILITY.md)).
* Binance data-usage terms for stored history are still under review; storage is minimized meanwhile (ADR 0008). Tests use local Postgres.
* In-memory rate limiting and caches are per process.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Configuration error - refusing to start` | Read the listed reasons. Common: `MARKET_DATA_PROVIDER=mock` without `MOCK_DATA_ENABLED=true`. |
| Web shows "Backend unreachable" | Start the API. Check `NEXT_PUBLIC_API_BASE_URL` and that `CORS_ALLOWED_ORIGINS` contains the web origin. Restart `pnpm dev` after editing `.env.local` (values are inlined at build). |
| `uv: command not found` | Use `py -3.13 -m uv …` / `python3 -m uv …`, or add the Python user Scripts directory to `PATH`. |
| `docker compose` asks for `LOCAL_POSTGRES_PASSWORD` | Create the root `.env` from `.env.example` and set it. |
| `/ready` returns 503 with `database: failed` | The database URL is set but unreachable. Check the host/port (local: 5433) and that `docker compose up -d db` is healthy. |
| Database tests fail with "Refusing to run destructive tests" | `TEST_DATABASE_URL` must point at a database whose name ends in `_test`. |
| Provider shows `PROVIDER_RATE_LIMITED` / `PROVIDER_UNAVAILABLE` | Binance throttled or blocked the request. Wait. Never lower the cache windows to "fix" it. |
| `INGESTION_ENABLED=true requires …` at startup | Ingestion needs `DATABASE_URL` and an `ADVERTISER_PSEUDONYM_KEY` of at least 32 characters. |
| Markets page shows "Ingestion is off" | Expected by default. See *Turn on ingestion* above. |
| Snapshots show **Stale** / `DATA_STALE` alert | No successful cycle within `INGESTION_STALE_AFTER_SECONDS`. Check `/api/v1/ingestion/status` for the last error and the backoff delay. |
| `binance check-key` reports a problem | The key has a permission besides reading, or no IP restriction. Edit it in the Binance app (Enable Reading only, restrict to your IP), then retry. |
| `statement import` says personal fields need keys | Set `LEDGER_ENCRYPTION_KEYS` in the CLI environment (`scripts.ledger key generate`). |
| Net profit is "withheld" | Expected until every charge is verified. Open Settings > Cost Profiles: it lists what blocks each route. |
| `/api/v1/cost-profiles` returns 503 | No database, or migration `0004` is missing: `uv run alembic upgrade head`. |
| Docker build fails pulling base images (EOF) | Registry/network issue. Retry later or configure a registry mirror. |

## Security
See [SECURITY.md](SECURITY.md) and [docs/security/THREAT_MODEL.md](docs/security/THREAT_MODEL.md).
