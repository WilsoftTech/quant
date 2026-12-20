# Data Model

Migrations: `services/api/migrations/versions/0001_initial_foundation.py` (Phase 01) and `0002_market_data_ingestion.py` (Phase 02). Both are reversible.
ORM: `services/api/app/database/models.py`. Parity between them is enforced by `alembic check` in CI.

All timestamps are `timestamptz`, written in UTC. Display converts to Africa/Kampala (EAT, UTC+3).

## Tables: Phase 01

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

Index: `(provider_id, checked_at)`. Retention: 30 days (`HEALTH_CHECK_RETENTION_DAYS`, purged by the ingestion retention job).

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

## Tables: Phase 02 (market-data ingestion)

Design and retention rationale: [ADR 0007](../decisions/0007-in-process-ingestion-scheduler.md), [ADR 0008](../decisions/0008-snapshot-storage-minimization-retention.md).

### `market_snapshots`
One row per ingestion query attempt (pair × user direction × payment method). Successful attempts carry a market summary; failed attempts carry only an error code.

| Column | Type | Notes |
|---|---|---|
| `id` | `bigint` PK (identity) | |
| `provider_id` | `varchar(32)` FK → `data_providers.id` | `ON DELETE RESTRICT` |
| `asset_code`, `fiat_code` | `varchar(10)`, `varchar(3)` | e.g. `USDT`, `UGX` |
| `direction` | `varchar(16)` | CHECK in (`USER_BUYS_ASSET`, `USER_SELLS_ASSET`): the **user's** side |
| `payment_method_id` | `varchar(64)` | provider identifier, e.g. `MTNMobileMoney` |
| `data_mode` | `varchar(8)` | `LIVE` / `MOCK` |
| `status` | `varchar(8)` | `OK` / `FAILED`. CHECK: `OK` ⇔ `error_code IS NULL` |
| `error_code` | `varchar(64)` null | e.g. `PROVIDER_RATE_LIMITED` (never raw provider text) |
| `observed_at` | `timestamptz` | provider response time |
| `latency_ms` | `integer` null | CHECK ≥ 0 |
| `ad_count` | `smallint` | 0–20 (the provider caps a query at 20) |
| `truncated_by_provider` | `boolean` | true when the cap was hit |
| `best_price`, `worst_price` | `NUMERIC(38,18)` null | fiat per unit; best = lowest when the user buys, highest when the user sells |
| `total_available_quantity` | `NUMERIC(38,18)` null | sum of tradable asset across the ads |
| `merchant_ad_count` | `smallint` null | ads whose advertiser is a Binance merchant |

Indexes: `ix_market_snapshots_series (provider_id, asset_code, fiat_code, direction, payment_method_id, observed_at)` for history reads, `ix_market_snapshots_observed_at` for retention. **Retention: 90 days** (`MARKET_SUMMARY_RETENTION_DAYS`).

### `advertisement_snapshots`
The ranked advertisements of a successful snapshot (best price first).

| Column | Type | Notes |
|---|---|---|
| `id` | `bigint` PK (identity) | |
| `snapshot_id` | `bigint` FK → `market_snapshots.id` | `ON DELETE CASCADE`; unique `(snapshot_id, rank)` |
| `rank` | `smallint` | 1–20 |
| `advertisement_id` | `varchar(64)` | provider ad number |
| `price` | `NUMERIC(38,18)` | CHECK > 0 |
| `available_quantity`, `min_limit`, `max_limit` | `NUMERIC(38,18)` | CHECK `max_limit >= min_limit >= 0` |
| `limit_unit` | `varchar(8)` | `ASSET` / `FIAT` |
| `limit_unit_verified` | `boolean` | `false` for Binance (unit inferred, not documented) |
| `payment_method_ids` | `varchar(64)[]` | |
| `payment_window_minutes` | `smallint` null | |
| `advertiser_key` | `varchar(32)` | CHECK `^[0-9a-f]{32}$`. Keyed HMAC pseudonym. **Nicknames are never stored.** |
| `is_merchant` | `boolean` | |
| `month_order_count` | `integer` null | 30-day orders |
| `month_completion_ratio`, `positive_feedback_ratio` | `NUMERIC(20,10)` null | fractions in [0, 1] (CHECK) |

**Retention: 7 days** (`ADVERTISEMENT_RETENTION_DAYS`, never longer than the summary retention).

### `provider_alerts`
Provider and data-quality alerts raised by ingestion.

| Column | Type | Notes |
|---|---|---|
| `id` | `bigint` PK (identity) | |
| `provider_id` | `varchar(32)` FK → `data_providers.id` | |
| `alert_type` | `varchar(32)` | `PROVIDER_UNAVAILABLE`, `PROVIDER_RATE_LIMITED`, `DATA_STALE` |
| `severity` | `varchar(16)` | `WARNING` / `CRITICAL` |
| `message` | `varchar(500)` | generated text, never raw provider output |
| `opened_at`, `resolved_at` | `timestamptz` | CHECK `resolved_at >= opened_at` |

Partial unique index `uq_provider_alerts_open (provider_id, alert_type) WHERE resolved_at IS NULL`: at most one open alert per provider and type. Index on `opened_at`. **Retention: resolved alerts 90 days** (`ALERT_RETENTION_DAYS`).

### Retention job
Runs inside the ingestion service at most hourly, right after a successful snapshot flush, deleting in batches of 5,000 rows per transaction. Measured footprint and the steady-state estimate (≈ 0.4 GB) are in ADR 0008.

## Financial column types

`app/database/types.py`. Floating-point column types are never used for money.

| Alias | PostgreSQL type | For |
|---|---|---|
| `FiatAmount` | `NUMERIC(38, 8)` | fiat amounts |
| `CryptoAmount` | `NUMERIC(38, 18)` | crypto quantities |
| `ExchangeRateValue` | `NUMERIC(38, 18)` | fiat per unit of asset |
| `RatioValue` | `NUMERIC(20, 10)` | fees, completion rates, returns (as ratios) |

## Deliberately not modelled yet

Opportunities and merchant scores (Phase 03), ledgers, accounts and portfolios (Phase 07), users and subscriptions (Phase 10). Each arrives with its own migration when its phase starts.

## Environments and isolation

| Environment | Database |
|---|---|
| Local development | Docker `db` service → `wilsoft_quant` |
| Automated tests | `wilsoft_quant_test` (created by `infra/postgres/init`). Tests refuse any database whose name does not end in `_test`. |
| CI | Throwaway Postgres service container `wilsoft_quant_test` |
| Neon (production branch) | Project `billowing-wind-85950469`, branch `production`, provisioned 2026-12-20. Pooled URL → `DATABASE_URL`, direct URL → `DIRECT_DATABASE_URL` (migrations). Migrated to `0002_market_data_ingestion` on 2026-12-20 (`alembic check`: no drift). |
