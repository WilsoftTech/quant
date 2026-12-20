# System Architecture (Phase 01)

## 1. Shape: a modular monolith

```text
 Browser ──HTTPS──▶ apps/web (Next.js 16, App Router)
    │                  static shell + client components
    │ fetch (CORS: GET only, no credentials)
    ▼
 services/api (FastAPI, one process)
   ├─ api/            HTTP layer: /health, /ready, /api/v1/*   (GET only)
   ├─ core/           settings, logging + redaction, errors, middleware
   ├─ services/       provider registry, readiness, markets, health records
   ├─ providers/      MarketDataProvider contract
   │    ├─ mock.py        deterministic simulation (explicit opt-in)
   │    └─ binance/       public P2P Skill endpoints (read-only)
   ├─ domain/         pure financial model: Decimal, Money, rates, directions
   └─ database/       SQLAlchemy 2 (sync engine, psycopg 3) + Alembic
          │
          ▼
   PostgreSQL: Neon (pooled URL for app, direct URL for migrations);
               local Docker Postgres 17 for development and tests
```

There are no queues, caches, workers or separate services. Additional infrastructure needs a measured requirement and an ADR (see `docs/decisions/0001`).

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
| CoinGecko reference prices | A separate `ReferencePriceProvider` contract (not the P2P contract) |
| Telegram alerts | A notification service consuming Phase 03 opportunities |
| AI providers | A service behind an interface in `services/`, gated by `AI_ENABLED` |
| Mobile-money providers | Read-only statement/reconciliation adapters (Phase 07). No payment initiation without a new ADR and review. |

## 5. Data freshness model

`DataFreshness{state, observed_at, max_age_seconds}`. States: `LIVE`, `STALE` (live data older than `MARKET_DATA_MAX_AGE_SECONDS`), `MOCK` and `UNAVAILABLE`. Every market payload and every response `meta` carries `data_mode` (`LIVE` or `MOCK`).

## 6. Frontend

* App Router with `cacheComponents` enabled. Pages are static shells, and live system data is fetched client-side from the API (`lib/api/client.ts`) with timeouts and abort handling.
* `SystemStatusProvider` polls `/system/info` and the active provider's health every 30 s. It feeds the top bar indicators and the overview page.
* Every market-data view shows a `DataModeBadge`. Mock mode also shows a simulation banner.
* Planned sections render an explicit "Planned · Phase N" page with no data.

## 7. Runtime and deployment (current)

* Native: `uv run python -m app` (API on 127.0.0.1:8000) and `pnpm dev` (web on :3000).
* Docker Compose (local only, ports bound to 127.0.0.1): `db` (Postgres 17), one-shot `migrate`, `api`, `web`. Containers run as non-root (UID 10001) with health checks.
* Production deployment (Oracle Cloud VPS + Cloudflare Tunnel) is **not** configured. It also requires authentication (Phase 10) or a strictly private network (`PRIVATE_DEPLOYMENT_ACKNOWLEDGED=true`).

## 8. Known architectural limits

* Rate limiting and health caches are per process (in memory). Multiple replicas need a shared store.
* The client IP behind a proxy or tunnel is the proxy's IP (`proxy_headers` disabled), so rate limiting is effectively global behind Cloudflare. Revisit with trusted-proxy configuration at deployment.
* The sync DB engine runs in worker threads. That is fine at Phase 01 volume; revisit for Phase 02 ingestion throughput (ADR 0005).
