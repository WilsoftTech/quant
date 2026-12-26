# Data Model

Migrations: `services/api/migrations/versions/0001_initial_foundation.py` (Phase 01), `0002_market_data_ingestion.py` (Phase 02) and `0003_opportunity_engine.py` (Phase 03). All are reversible.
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

## Tables: Phase 03 (opportunity engine)

Design: [ADR 0012](../decisions/0012-verified-tariffs-and-profitability-gate.md) (costs, replacing ADR 0009), [ADR 0010](../decisions/0010-opportunity-definition-lifecycle.md) (opportunities), [ADR 0011](../decisions/0011-merchant-reliability-score.md) (merchant score). Formulas: FINANCIAL_PRECISION.md §8 and §9.

### `cost_profiles`
Every distinct combination of approved costs the engine has used. Inserted when first used, never updated. Since Phase 03A a row describes a settlement profile plus the tariff versions behind it. Older rows describe a TOML file.

| Column | Type | Notes |
|---|---|---|
| `id` | `bigint` PK (identity) | |
| `version` | `varchar(64)` | label of the settlement profile version |
| `content_sha256` | `varchar(64)` unique | hash of the profile and every tariff version it names |
| `source`, `as_of` | `varchar(500)`, `date` | description and date |
| `composition` | `jsonb` null | the exact versions and hashes (Phase 03A; null on older rows) |
| `first_loaded_at` | `timestamptz` | |

### `opportunities`
One row per detected opportunity, upserted (`ON CONFLICT (public_id)`) only when its state or a money-relevant value changes, on the ingestion flush schedule.

| Column | Type | Notes |
|---|---|---|
| `id` | `bigint` PK (identity) | internal |
| `public_id` | `uuid` unique | the id used by the API |
| `opportunity_key` | `varchar(300)` | `provider|buy rail|buy ad|sell rail|sell ad`: the cycle's identity while it is open |
| `provider_id` | `varchar(32)` FK → `data_providers.id` | `ON DELETE RESTRICT` |
| `data_mode` | `varchar(8)` | `LIVE` / `MOCK` (CHECK) |
| `asset_code`, `fiat_code` | `varchar(10)`, `varchar(3)` | |
| `kind` | `varchar(16)` | `SAME_RAIL` / `CROSS_RAIL` |
| `state` | `varchar(16)` | `DETECTED`, `ACTIVE`, `EXPIRED`, `INVALIDATED` |
| `profitability` | `varchar(16)` | `NET_PROFITABLE` / `GROSS_ONLY`. CHECK: `NET_PROFITABLE` ⇔ `net_profit IS NOT NULL` |
| `buy_payment_method_id`, `sell_payment_method_id` | `varchar(64)` | rails |
| `buy_advertisement_id`, `sell_advertisement_id` | `varchar(64)` | provider ad numbers |
| `buy_price`, `sell_price` | `NUMERIC(38,18)` | CHECK `buy_price > 0 AND sell_price > buy_price` |
| `quantity` | `NUMERIC(38,18)` | asset, CHECK > 0 |
| `fiat_paid`, `fiat_received`, `gross_profit`, `capital_required` | `NUMERIC(38,8)` | CHECK `gross_profit > 0` |
| `gross_spread_ratio` | `NUMERIC(20,10)` | |
| `gate_status` | `varchar(8)` | `PASSED` / `BLOCKED` (CHECK), default `BLOCKED` (Phase 03A) |
| `total_costs`, `net_profit` | `NUMERIC(38,8)` null | null unless the gate passed. CHECK: any net value requires `gate_status = 'PASSED'`, `data_mode = 'LIVE'` and a cost hash |
| `net_return_ratio` | `NUMERIC(20,10)` null | |
| `limits_verified` | `boolean` | false while the Binance limit unit is unverified |
| `cost_profile_version`, `cost_profile_sha256` | `varchar(64)` null | the approved settlement profile and the hash of the whole cost composition; null when there is none |
| `detected_at`, `activated_at`, `last_evaluated_at`, `ended_at` | `timestamptz` | CHECK open ⇔ `ended_at IS NULL`, `ended_at >= detected_at` |
| `end_reason` | `varchar(32)` null | `DATA_STALE`, `AD_GONE`, `NO_LONGER_QUALIFIES`, `ENGINE_RESTARTED`; CHECK set ⇔ ended |
| `details` | `jsonb` | the full evaluation: both legs (ad as observed, observation times, counterparty scores), cost lines, size bounds, warnings and the evaluation count. Decimals are JSON **strings**. |

Indexes: `ix_opportunities_state`, `ix_opportunities_detected_at`. **Retention: ended opportunities 90 days** (`OPPORTUNITY_RETENTION_DAYS`, purged hourly in batches by the engine, also when nothing changes). Open rows are never purged.

Why no foreign key to `advertisement_snapshots`: ad-level rows are purged after 7 days, opportunities are kept 90. The `details` document holds the exact ad values the evaluation used, and `cost_profiles.composition` names the exact settlement-profile and tariff versions behind the cost hash. Those versions are kept, so every number can be recomputed. Phase 03 rows are the exception: only the hash of their TOML file was stored, not its content.

Merchant scores are **not** stored: they are a pure function of the statistics already in `advertisement_snapshots` and are computed on read (ADR 0011).

## Tables: Phase 03A (verified costs)

Migration `0004_verified_tariffs`. Design: [ADR 0012](../decisions/0012-verified-tariffs-and-profitability-gate.md). All four tables are **append-only**: a trigger rejects `UPDATE` and `DELETE` (not `TRUNCATE`, which the test suite uses). Retention: kept. No migration inserts a tariff.

| Table | Holds | Key columns and constraints |
|---|---|---|
| `tariff_versions` | One immutable version of one charge | `tariff_key` + `version` unique; provider, service, payment method; `amount_currency`, `fee_currency`; `deduction`, `tax_inclusive`, `zero_evidence` (null = not established); effective period; source URL, title, time read, excerpt and SHA-256; `open_questions` (jsonb); `content_sha256`; who imported it |
| `tariff_brackets` | The charge per amount range | FK to the version (`RESTRICT`); `min_amount`, `max_amount`, `fixed`, `minimum`, `maximum` `NUMERIC(38,18)`; `ratio` `NUMERIC(20,10)`; CHECK non-negative, `ratio < 1`. A version **without** brackets is an unknown charge |
| `settlement_profiles` | One version of the operator's routes, limits and buffers | `version` unique; `p2p_tariffs` and `routes` (jsonb, decimals as strings); capital ceiling and buffers NUMERIC; `content_sha256` |
| `cost_reviews` | Every verification, rejection or revocation | exactly one subject (tariff or profile); `decision`, `reviewer`, `reviewed_at`, `note`; the content hash reviewed; `effective_from` and `reverify_by`, mandatory for `VERIFIED`; optional evidence hash |

The status of a tariff is not stored. It is derived from its versions, their latest reviews and the current date, so it cannot disagree with the history.

## Tables: Phase 05 (alert delivery)

Migration `0005_notification_deliveries`. Design: [ADR 0015](../decisions/0015-telegram-alert-delivery.md).

### `notification_deliveries`
One row per alert decision: sent, suppressed (and why) or failed (and why).

| Column | Type | Notes |
|---|---|---|
| `id` | `bigint` PK (identity) | |
| `dedup_key` | `varchar(200)` unique | kind, subject and qualifier: one "new" and one "ended" message per opportunity, one per provider-alert transition, one digest per local day. Inserted with `ON CONFLICT DO NOTHING`, never overwritten |
| `channel` | `varchar(16)` | `telegram` |
| `kind` | `varchar(32)` | `OPPORTUNITY_NEW`, `OPPORTUNITY_ENDED`, `PROVIDER_ALERT_OPENED`, `PROVIDER_ALERT_RESOLVED`, `DAILY_DIGEST`, `TEST` |
| `status` | `varchar(16)` | `SENT`, `SUPPRESSED`, `FAILED` |
| `reason` | `varchar(48)` | suppression reason or our error code (never Telegram's text). CHECK: null exactly when `SENT` |
| `subject` | `varchar(64)` | opportunity id, `provider:alert_type` or the digest date |
| `title` | `varchar(200)` | short label (pair and rails, or the alert type) |
| `data_mode` | `varchar(8)` | `LIVE` / `MOCK` / null |
| `payload_sha256` | `varchar(64)` | hash of the message text; the text itself is not stored |
| `attempts`, `http_status` | `smallint` | requests made; last HTTP status on failure |
| `decided_at`, `sent_at` | `timestamptz` | CHECK: `sent_at` set exactly when `SENT` |

Index on `decided_at`. Rows are written on the ingestion flush schedule. **Retention: 90 days** (`NOTIFICATION_RETENTION_DAYS`, purged at most hourly).

## Tables: Phase 06 (paper trading and backtesting)

Migration `0006_paper_trading` (reversible). Design: [ADR 0016](../decisions/0016-simulation-execution-assumptions.md), [ADR 0017](../decisions/0017-simulation-control-surface.md). Every run and trade is labelled `PAPER` by a check constraint. Paper books never mix with real ones (Phase 07).

| Table | Holds | Key columns and constraints |
|---|---|---|
| `strategies` | One immutable version of a strategy | `strategy_key` + `version` unique; `description`; `content` (jsonb, decimals as strings); `content_sha256`; who imported it and when. **Append-only** (the `reject_history_change` trigger of `0004`). Retention: kept |
| `simulation_runs` | One backtest or paper run: its inputs and results | `public_id` (uuid) unique; `kind` `BACKTEST` / `PAPER`; `result_mode` = `PAPER`; `status` `RUNNING` / `COMPLETED` / `STOPPED` / `FAILED` (CHECK: `finished_at` null exactly while running) and `end_reason`; FK to the strategy version and the provider (`RESTRICT`); `source_data_mode`; `seed`; `assumptions` (jsonb) and their hash; `stale_after_seconds`; data window; snapshots and ticks consumed; `inputs_sha256`, `results_sha256`; `cost_fingerprints` (jsonb); trade counts; `net_profit` `NUMERIC(38,8)`; `return_on_capital` `NUMERIC(20,10)`; `metrics` and `sensitivity` (jsonb). Index on `(kind, started_at)` |
| `paper_trades` | One simulated cycle of a run | FK to the run (`CASCADE`); `sequence` unique per run; `result_mode` = `PAPER`; `outcome` (`COMPLETED`, `MISSED`, `CANCELLED`, `TIMED_OUT`, `STRANDED`, `ABANDONED`) and `miss_reason` (CHECK: set exactly when `MISSED`); detection, decision and release times (CHECK: decided ≥ detected); rails; `buy_price`, `sell_price` `NUMERIC(38,18)`; `quantity` `NUMERIC(38,18)`; `fiat_paid`, `capital_required`, `net_profit` `NUMERIC(38,8)` (CHECK: net null exactly when `ABANDONED`); `details` (jsonb: the full trade, cost lines and friction). Index on `(run_id, decided_at)` |

**Retention:** finished runs and their trades, 180 days after they finished (`SIMULATION_RETENTION_DAYS`, purged at most hourly while paper trading runs). Strategies are kept.

## Tables: Phase 07 (ledger, sources, reconciliation)

Migration `0007_ledger_accounting` (reversible). Design: [ADR 0018](../decisions/0018-signed-read-only-account-history-and-ledger.md). These are the operator's **real** books, kept apart from the `PAPER` tables. Ledger amounts are `NUMERIC(38,18)` and signed (debit positive), so UGX and USDT share one column type.

The following tables are **append-only** (the `reject_history_change` trigger of `0004`):
* `ledger_accounts`, `journal_entries`, `postings`
* `trade_cycles`, `trade_cycle_entries`
* `statement_imports`, `source_records`
* `reconciliation_matches`, `reconciliation_explanations`

Every foreign key is `RESTRICT`.

| Table | Holds | Key columns and constraints |
|---|---|---|
| `ledger_accounts` | Chart of accounts | `code` unique (`assets:mtn:ugx`); `name`; `account_type` (`ASSET`, `LIABILITY`, `EQUITY`, `INCOME`, `EXPENSE`); `currency`; `role` (`GENERAL`, `EXCHANGE`, `EXCHANGE_FEE`, `CLEARING`, `CONVERSION`), with at most one non-`GENERAL` account per role and currency (partial unique index); `rails` (the payment-method identifiers this account pays and receives with); `content_sha256`; who and when. `UNIQUE(id, currency)` backs the postings' composite key |
| `journal_entries` | One immutable entry | `public_id` (uuid) and `entry_key` unique; `content_sha256`; `source` (`MANUAL`, `OPENING`, `BINANCE_ORDER`, `STATEMENT_LINE`, `RECLASSIFICATION`, `REVERSAL`); `occurred_at`, `recorded_at`; `description`; `reverses_id` (unique, not self; set exactly for `REVERSAL`; a trigger refuses the reversal of a reversal); `created_by`. Index on `(occurred_at, id)` |
| `postings` | The lines of an entry | `(entry_id, line)` unique; `amount` non-zero; FK `(account_id, currency)` → `ledger_accounts(id, currency)`, so a posting is always in its account's currency. **Deferred constraint trigger** `check_entry_balanced`: at commit, each entry has at least two postings and sums to zero per currency. Index on `account_id` |
| `trade_cycles`, `trade_cycle_entries` | A real buy-and-sell cycle and the entries it groups | `cycle_key` unique; an entry belongs to at most one cycle (`UNIQUE(entry_id)`) |
| `statement_imports` | One imported statement file | `public_id`; `source_key`; account; `file_sha256` and `mapping_sha256`, with `UNIQUE(source_key, file_sha256)` (re-importing a file stores nothing); rows read and records created; who and when |
| `source_records` | One Binance order or statement line, without personal data | `public_id` and `record_key` unique (`binance:order:{n}`, `statement:{source}:{40 hex}`); `kind`; `content_sha256` (a changed order is a conflict, never an update); import (lines only); account; `occurred_at` and `has_time` (false for date-only statements); `currency`, `amount` (orders positive, lines signed); `side`, `status`, `payment_method`; `not_posted_reason` (CHECK: set exactly when no entry exists); `details` (jsonb); `entry_id` unique |
| `source_record_personal` | Encrypted personal fields of a statement line | `record_id` (PK, FK); `memo_enc`, `counterparty_enc` (`bytea`, Fernet tokens; at least one set); `created_at`. **The only ledger table rows may be deleted from:** `purge-personal` removes rows older than `LEDGER_PERSONAL_DATA_RETENTION_DAYS` (365 by default) |
| `reconciliation_matches` | One order matched to one statement line | Both records unique (one-to-one); `delta_seconds`; the `rules` used (jsonb); who and when |
| `reconciliation_explanations` | The operator's note closing an exception | `record_id` unique; `note`; optional `reclass_entry_id` (unique); who and when |

**Retention:** the books are kept. Personal fields are deleted after their retention period. Binance counterparty nicknames are never stored.

## Tables: Phase 08 (anomalies, AI outputs)

Migration `0008_ai_intelligence` (reversible). Design: [ADR 0020](../decisions/0020-ai-provider-data-sharing-and-guardrails.md), [ADR 0021](../decisions/0021-statistical-anomaly-detection.md). Neither table holds personal data, secrets or net figures.

| Table | Holds | Key columns and constraints |
|---|---|---|
| `anomalies` | One statistical anomaly of one series in one completed hour | `public_id` (uuid) and `anomaly_key` unique (`kind:series:hour`; written with `ON CONFLICT DO NOTHING`, so re-detection is idempotent); `provider_id` (FK, `RESTRICT`), `data_mode`, `asset_code`, `fiat_code`; `kind` (`PRICE_OUTLIER`, `SPREAD_OUTLIER`, `LIQUIDITY_DROP`, `PROVIDER_INSTABILITY`, `MERCHANT_SHARE_SHIFT`); `severity` (`MEDIUM`, `HIGH`); `series`, plus `payment_method_id` and `direction`, or `buy_method` and `sell_method` exactly for `SPREAD_OUTLIER` (CHECK); `bucket_start`; `value`, `baseline_median`, `baseline_mad` (`NUMERIC(38,18)`); `score`, `threshold` (`NUMERIC(20,10)`); `baseline_points`; `detected_at`. Index on `bucket_start`. Purged after `ANOMALY_RETENTION_DAYS` (90) |
| `ai_outputs` | One commentary or answer, including refusals, rejections and failures (the audit log) | `public_id` unique; `kind` (`COMMENTARY`, `ANSWER`); `status` (`VERIFIED`, `NOT_IN_DATA`, `REJECTED`, `FAILED`); `prompt_version`; `provider` (`ollama`, `openai`), `model`, `local`; `question` (set exactly for `ANSWER`, ≤ 500 characters); `fact_sheet` (jsonb) and `fact_sheet_sha256` (CHECK: 64 hex); `output` (≤ 8000); `verification` (jsonb: invented numbers, miscitations, unknown citations, cited facts); `error_code` (set exactly for `FAILED`); tokens (non-negative), `latency_ms`; `model_called` (false for refusals without a matching fact: these do not count towards the caps); `created_at`. Indexes on `(kind, created_at)` and `created_at`. Purged after `AI_OUTPUT_RETENTION_DAYS` (90) |

The API never returns the text of a `REJECTED` or `FAILED` output.

## Tables: Phase 09 (merchant ad actions)

Migration `0009_merchant_actions` (reversible). Design: [ADR 0022](../decisions/0022-authorized-merchant-ad-management.md), [ADR 0023](../decisions/0023-operator-confirmation-mfa.md). No table holds an API key, a signature, a passphrase, a TOTP code or counterparty data.

| Table | Holds | Key columns and constraints |
|---|---|---|
| `merchant_operators` | The enrolled operator (one active) | `name`; `totp_ciphertext`, `kdf_salt` (bytea; the TOTP secret sealed under a scrypt key from the passphrase); `kdf_n` ≥ 2^14, `kdf_r`, `kdf_p`; `last_totp_step` (replay guard); `failed_attempts`, `first_failed_at`, `locked_until`; `enrolled_at`, `revoked_at`. Partial unique index: one row with `revoked_at IS NULL`. Trigger: enrolment immutable, steps only increase, no delete |
| `merchant_controls` | The kill switch (one row, `id = 1`) | `kill_switch` (inserted **true** by the migration), `changed_at`, `changed_by`, `reason`. No delete |
| `merchant_actions` | One proposed action and its state | `public_id` (uuid) unique; `kind` (`REPRICE`, `GO_OFFLINE`); `state` (ADR 0022 §10); `adv_no`, `side`, `asset_code`, `fiat_code`, `payment_method_id`; `original_status`, `current_price`, `new_price`, `reference_price` and its snapshot (`NUMERIC(38,18)`); `guardrails`, `ad_read`, `request_body` (jsonb, Decimals as exact strings); `ad_fingerprint`, `body_sha256`; `dry_run`; proposal and confirmation attribution and times, `totp_step`, `reprice_sent_at`, outcome. CHECKs: a reprice carries its price, body, hash, payment method and reference; an offline never publishes; prices positive. Unique partial indexes: one open reprice per ad, one reprice in flight. Trigger: proposal columns immutable, transitions only as frozen in the migration, no delete |
| `merchant_events` | The append-only audit log | `action_id` (nullable for kill-switch and MFA events), `at`, `event`, `state`, `actor`, `detail` (jsonb). No update or delete |

## Financial column types

`app/database/types.py`. Floating-point column types are never used for money.

| Alias | PostgreSQL type | For |
|---|---|---|
| `FiatAmount` | `NUMERIC(38, 8)` | fiat amounts |
| `CryptoAmount` | `NUMERIC(38, 18)` | crypto quantities |
| `ExchangeRateValue` | `NUMERIC(38, 18)` | fiat per unit of asset |
| `RatioValue` | `NUMERIC(20, 10)` | fees, completion rates, returns (as ratios) |

## Deliberately not modelled yet

Stored merchant scores (computed on read, ADR 0011), embeddings or a vector store (Phase 08 retrieves by keywords over a small fact sheet), lot-level cost basis (ADR 0019), users and subscriptions (Phase 10). Each arrives with its own migration when its phase starts.

## Environments and isolation

| Environment | Database |
|---|---|
| Local development | Docker `db` service → `wilsoft_quant` |
| Automated tests | `wilsoft_quant_test` (created by `infra/postgres/init`). Tests refuse any database whose name does not end in `_test`. |
| CI | Throwaway Postgres service container `wilsoft_quant_test` |
| Neon (production branch) | Project `billowing-wind-85950469`, branch `production`, provisioned 2026-12-20. Pooled URL → `DATABASE_URL`, direct URL → `DIRECT_DATABASE_URL` (migrations). Migrated to `0003_opportunity_engine` on 2026-12-21, and to `0006_paper_trading` (through `0005`) on 2026-12-24 (`alembic check`: no drift). `0007_ledger_accounting` is **not applied** to Neon yet (needs approval). |
