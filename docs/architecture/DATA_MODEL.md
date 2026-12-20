# Data Model

Migration: `services/api/migrations/versions/0001_initial_foundation.py` (reversible).
ORM: `services/api/app/database/models.py`. Parity between them is enforced by `alembic check` in CI.

All timestamps are `timestamptz`, written in UTC. Display converts to Africa/Kampala (EAT, UTC+3).

## Tables (Phase 01)

### `data_providers`
Reference registry of market-data providers. Seeded with `mock` (MOCK) and `binance` (LIVE).

| Column | Type | Notes |
|---|---|---|
| `id` | `varchar(32)` PK | e.g. `binance` |
| `display_name` | `varchar(128)` | |
| `data_mode` | `varchar(8)` | CHECK in (`LIVE`, `MOCK`) |
| `created_at` | `timestamptz` | default `now()` |

### `provider_health_checks`
One row per real (non-cached) provider health probe. Written best-effort by the API.

| Column | Type | Notes |
|---|---|---|
| `id` | `bigint` PK (identity) | |
| `provider_id` | `varchar(32)` FK → `data_providers.id` | `ON DELETE RESTRICT` |
| `status` | `varchar(16)` | CHECK in (`HEALTHY`, `DEGRADED`, `UNAVAILABLE`, `DISABLED`, `UNKNOWN`) |
| `data_mode` | `varchar(8)` | |
| `checked_at` | `timestamptz` | |
| `latency_ms` | `integer` null | CHECK ≥ 0 |
| `error_code` | `varchar(64)` null | e.g. `PROVIDER_TIMEOUT` (never raw provider messages) |

Index: `(provider_id, checked_at)`. Retention policy: to be defined in Phase 02 (e.g. 30 days).

### `trading_pairs`
Reference data for supported pairs. Seeded with `USDT/UGX`.

| Column | Type | Notes |
|---|---|---|
| `id` | `integer` PK (identity) | |
| `asset_code` | `varchar(10)` | CHECK `^[A-Z0-9]{2,10}$` |
| `fiat_code` | `varchar(3)` | CHECK `^[A-Z]{3}$` (ISO 4217) |
| `is_active` | `boolean` | default true |
| `created_at` | `timestamptz` | |

Unique `(asset_code, fiat_code)`.

## Financial column types (defined, used from Phase 02)

`app/database/types.py`. Floating-point column types are never used for money.

| Alias | PostgreSQL type | For |
|---|---|---|
| `FiatAmount` | `NUMERIC(38, 8)` | fiat amounts |
| `CryptoAmount` | `NUMERIC(38, 18)` | crypto quantities |
| `ExchangeRateValue` | `NUMERIC(38, 18)` | fiat per unit of asset |
| `RatioValue` | `NUMERIC(20, 10)` | fees, completion rates, returns (as ratios) |

## Deliberately not modelled yet

Advertisement snapshots and market history (Phase 02), opportunities (Phase 03), ledgers, accounts and portfolios (Phase 07), users and subscriptions (Phase 10). Each arrives with its own migration when its phase starts.

## Environments and isolation

| Environment | Database |
|---|---|
| Local development | Docker `db` service → `wilsoft_quant` |
| Automated tests | `wilsoft_quant_test` (created by `infra/postgres/init`). Tests refuse any database whose name does not end in `_test`. |
| CI | Throwaway Postgres service container `wilsoft_quant_test` |
| Neon (staging/production) | Not yet provisioned. Use the pooled URL for `DATABASE_URL` and the direct URL for `DIRECT_DATABASE_URL`. |
