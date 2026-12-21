# Wilsoft Quant API

FastAPI modular monolith: read-only market intelligence. Overview, setup and API table: [root README](../../README.md). Architecture: [SYSTEM_ARCHITECTURE.md](../../docs/architecture/SYSTEM_ARCHITECTURE.md).

```bash
uv sync                          # install (incl. dev tools)
cp .env.example .env             # configure (PowerShell: Copy-Item)
uv run python -m app             # http://127.0.0.1:8000  (docs: /docs)
uv run alembic upgrade head      # migrations (DIRECT_DATABASE_URL or DATABASE_URL)

uv run ruff format --check . && uv run ruff check . && uv run mypy && uv run pytest
uv run pytest -m live            # real Binance public endpoints (manual)
uv run python -m scripts.binance_feasibility
uv run python -m scripts.ingest_once --dry-run   # one ingestion cycle (drop --dry-run to store)
```

Ingestion is off by default (`INGESTION_ENABLED=false`). See the root README and [ADR 0007](../../docs/decisions/0007-in-process-ingestion-scheduler.md).

| Package | Responsibility |
|---|---|
| `app/core` | Settings (fail-closed validation), logging with redaction, error contract, middleware |
| `app/domain` | Pure domain: Decimal precision, currencies, money, market models, provider types, ingestion rules (query plan, summaries, pseudonyms, backoff, staleness, alert conditions), costs, opportunity evaluation and lifecycle, merchant score |
| `app/providers` | `MarketDataProvider` contract, mock provider, Binance P2P adapter |
| `app/services` | Provider registry, health cache, readiness, market service, container |
| `app/services/ingestion` | Scheduler loop, snapshot repository (storage, history, alerts, retention), API views |
| `app/services/opportunities` | Cost-profile loader, opportunity engine (cycle listener, lifecycle, batched persistence, retention), repository, API views |
| `cost_profiles/` | Cost-profile format example (fictitious values). Real profiles: `*.local.toml`, git-ignored (ADR 0009) |
| `app/database` | SQLAlchemy types (NUMERIC), models, session |
| `app/api`, `app/schemas` | HTTP routes and response schemas |
| `migrations/` | Alembic (reversible) |
| `scripts/` | Manual operational scripts |
