# Wilsoft Quant

**Market Intelligence. Precision Trading.** A P2P cryptocurrency market-intelligence platform by Wilsoft Labs, starting with **USDT/UGX** on Binance P2P (MTN MoMo, Airtel Money, bank transfer).

> **Status: Phase 02 (live market-data ingestion) complete.** The system is **read-only**: it cannot place trades, move funds or release escrow. There is **no authentication yet**, so run it only on localhost or a protected private network. See [ROADMAP.md](ROADMAP.md).

## Contents
[Overview](#overview) · [Architecture](#architecture) · [Prerequisites](#prerequisites) · [Installation](#installation) · [Environment](#environment-setup) · [Local development](#local-development) · [Docker](#docker) · [Testing](#testing) · [API](#api) · [Limitations](#current-limitations) · [Troubleshooting](#troubleshooting)

## Overview

| Area | State after Phase 02 |
|---|---|
| Backend | FastAPI: health/readiness, system info, provider registry, provider health, supported markets, ingestion status, latest snapshots, market history, alerts |
| Market data | Mock provider (explicit opt-in, labelled *simulation*) and Binance P2P provider (public endpoints verified live 2026-12-20) |
| Ingestion | In-process scheduler (off by default): polls every payment method in both directions, spaced requests, jittered exponential backoff, freshness/staleness, provider alerts, hourly retention ([ADR 0007](docs/decisions/0007-in-process-ingestion-scheduler.md)) |
| Storage | NUMERIC snapshot summaries (90 days) and ad-level rows (7 days); advertiser nicknames replaced by an HMAC pseudonym ([ADR 0008](docs/decisions/0008-snapshot-storage-minimization-retention.md)) |
| Financial core | Decimal-only money, quantity and rate types; documented rounding policy |
| Database | SQLAlchemy 2 + Alembic (`0002`); Neon provisioned (Postgres only); local Postgres via Docker |
| Frontend | Next.js terminal shell: overview, markets (ingestion status, alerts, live ad feed per payment method), settings; planned sections clearly marked |
| Docs | Architecture, precision, data model, threat model, Binance feasibility report, ADRs 0001–0008, phase reports |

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
The Markets page then shows ingestion status, open alerts and the latest ads per payment method. Run only **one** API instance with ingestion on. On Neon, polling keeps the compute awake (cost): set `INGESTION_FLUSH_INTERVAL_SECONDS=900` or keep ingestion off when not needed. One manual cycle without the scheduler: `uv run python -m scripts.ingest_once --dry-run` (drop `--dry-run` to store).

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
| GET | `/api/v1/alerts?state=active\|all&limit=50` | Provider and data-quality alerts, newest first. 503 without a database. |

Success: `{"data": …, "meta": {"request_id", "generated_at", "data_mode"}}`. Error: `{"error": {"code", "message", "request_id", "details"}}`. Decimals are strings. Every response has an `X-Request-ID`. Interactive docs: http://127.0.0.1:8000/docs (disabled in production).

## Current limitations
* Read-only by design. No arbitrage engine, notifications or accounting yet (see the roadmap).
* Ingestion runs in the API process: one instance only (ADR 0007). Ad-level history covers 7 days; the snapshots are not yet used for calculations (Phase 03).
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
| Docker build fails pulling base images (EOF) | Registry/network issue. Retry later or configure a registry mirror. |

## Security
See [SECURITY.md](SECURITY.md) and [docs/security/THREAT_MODEL.md](docs/security/THREAT_MODEL.md).
