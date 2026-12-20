# Phase 02 Implementation Report: Live P2P Market-Data Collection

| | |
|---|---|
| Date | 2026-12-20 |
| Version | 0.2.0 (API and web) |
| Plan | [ROADMAP.md](../../ROADMAP.md), Phase 2 row and *Phase 02 deliverables* |
| Readiness for Phase 03 | **READY WITH CONDITIONS** (see §9) |

## 1. Summary
Phase 02 turns the Phase 01 one-shot provider calls into continuous, well-behaved collection of USDT/UGX advertisements. An in-process scheduler polls every configured payment method in both user directions, keeps the newest result per slice in memory for the UI, writes NUMERIC snapshots to PostgreSQL, evaluates freshness at read time, raises provider-health alerts on state transitions and purges old data on a fixed retention schedule. Advertiser nicknames are replaced by a keyed pseudonym before anything is stored, logged or returned. Ingestion is **off by default** and the system remains strictly read-only.

## 2. Delivered

| Deliverable | What was built | Location |
|---|---|---|
| Scheduler (in-process) | One asyncio task started in the FastAPI lifespan. Injected clock, sleep and randomness for deterministic tests. Single instance, no leader election. | `app/services/ingestion/service.py`, [ADR 0007](../decisions/0007-in-process-ingestion-scheduler.md) |
| Per-payment-method polling with backoff | Pair × `INGESTION_PAYMENT_METHODS` (`MTNMobileMoney`, `airtelmoney`, `BANK`) × 2 directions = 6 queries per cycle, `INGESTION_REQUEST_SPACING_SECONDS` apart. Retryable errors end the cycle; jittered exponential backoff up to `INGESTION_MAX_BACKOFF_SECONDS`. | `service.py`, `app/domain/ingestion.py` (`next_delay_seconds`) |
| Snapshot tables (NUMERIC) | `market_snapshots` (summary per attempt, including `FAILED`), `advertisement_snapshots` (ranked ads), `provider_alerts`. Reversible migration. | `app/database/models.py`, `migrations/versions/0002_market_data_ingestion.py`, [DATA_MODEL.md](../architecture/DATA_MODEL.md) |
| Freshness / staleness | Per-slice `freshness` computed at read time; `STALE` after `INGESTION_STALE_AFTER_SECONDS`; a failed attempt never replaces the last good result but is reported next to it. | `app/services/ingestion/views.py`, `app/schemas/ingestion.py` |
| Retention | Hourly, batched (5,000 rows per transaction): ads 7 d, summaries 90 d, health checks 30 d, resolved alerts 90 d. | `app/services/ingestion/repository.py`, [ADR 0008](../decisions/0008-snapshot-storage-minimization-retention.md) |
| Provider health alerts | `PROVIDER_UNAVAILABLE` (critical), `PROVIDER_RATE_LIMITED`, `DATA_STALE`; written and logged on transitions only; open alerts re-adopted after restart. | `app/domain/ingestion.py` (rules), `repository.py` |
| Data minimization | `advertiser_key` = first 128 bits of `HMAC-SHA256(ADVERTISER_PSEUDONYM_KEY, provider ␟ nickname)`. Nicknames are never stored, logged or returned. | `app/domain/ingestion.py`, ADR 0008 |
| Write batching | `INGESTION_FLUSH_INTERVAL_SECONDS` (0 = every cycle; e.g. 900 lets Neon scale to zero). Up to 5,000 unwritten snapshots buffered if the database is unreachable. | `service.py` |
| API | `GET /api/v1/ingestion/status`, `/markets/snapshots/latest` (memory only), `/markets/history` (1–72 h), `/alerts`. Optional `ingestion` readiness check that never blocks readiness. | `app/api/v1/routes.py`, `app/services/readiness.py` |
| Manual cycle | `uv run python -m scripts.ingest_once [--dry-run]`: one sanitized cycle without the scheduler. | `services/api/scripts/ingest_once.py` |
| Frontend | Markets page: ingestion status, open alerts, latest ads per payment method with `FreshnessBadge` and last failed attempt. Decimal strings formatted with string arithmetic (no `parseFloat`). | `apps/web/features/markets/markets-view.tsx`, `lib/format.ts`, `components/ui/badge.tsx` |
| Neon provisioning | Project `billowing-wind-85950469`, branch `production`, Postgres only. `0001` and `0002` applied (2026-12-20). | [DATA_MODEL.md](../architecture/DATA_MODEL.md) §Environments |
| Docs | ADRs 0007 and 0008; architecture, data model, precision, threat model, security, feasibility §13, README, roadmap. | `docs/`, root |

### Tests added
* `tests/test_ingestion_domain.py`: summaries, best/worst price by user direction, column-scale rounding, pseudonym determinism and format, backoff bounds, alert rules.
* `tests/test_ingestion_service.py`: spacing and pseudonymized storage, LIVE → STALE decay, mock labelled `MOCK`, rate limit aborts the cycle and backs off, one invalid slice does not stop the cycle, unavailable alert opens after the threshold and resolves on recovery, stale alert survives a restart, flush batching, failed flush retried, retention at most hourly, start/stop flush, disabled service never starts, enabled service requires storage and key.
* `tests/test_ingestion_api.py`: endpoints with ingestion off, history parameter validation, 503 without storage, readiness not blocked, system info reports `PHASE_02`.
* `tests/test_live_binance.py`: a real ingestion cycle (marked `live`, excluded by default).
* `apps/web/tests/format.test.ts`, `apps/web/tests/markets.test.tsx`: decimal formatting and the markets view states.

## 3. Live evidence
Recorded on 2026-12-20 from the developer's network ([feasibility report §13](../api/BINANCE_P2P_FEASIBILITY.md)). **Not re-run for this report.**

| Check | Result |
|---|---|
| `pytest -m live` | 5 passed, including a real ingestion cycle (6 of 6 slices) |
| API with `MARKET_DATA_PROVIDER=binance`, `INGESTION_ENABLED=true`, local Postgres, 3 cycles | 3 × `SUCCESS`, 6/6 slices each, 18 snapshots and 315 ad rows stored, no errors, no throttling, no alerts |
| Cycle duration / effective load | 12–15 s per cycle; each query repeats every ≈ 78 s; ≈ 4.6 requests/min |
| Storage footprint | 215 B per ad row, 132 B per snapshot row; steady state estimated at ≈ 0.4 GB (ADR 0008) |

## 4. Verification results (commands run on 2026-12-20 for this report)

| Check | Result |
|---|---|
| `ruff format --check .` | 71 files already formatted |
| `ruff check .` | All checks passed |
| `mypy` (strict) | No issues in 70 source files |
| `pytest` with `TEST_DATABASE_URL` (local Docker Postgres 17, `wilsoft_quant_test`) | **194 passed**, 5 deselected (live). Includes the Alembic upgrade/downgrade round trip. |
| `alembic upgrade head` → `current` → `check` against Neon (`DIRECT_DATABASE_URL`) | `0001_initial_foundation -> 0002_market_data_ingestion` applied; `0002_market_data_ingestion (head)`; "No new upgrade operations detected" |
| `pytest -m live` (real Binance, re-run) | 5 passed |
| `pip-audit --strict` / `pnpm audit --prod --audit-level high` | No known vulnerabilities / No known vulnerabilities |
| Running stack (API with `services/api/.env` → Neon, ingestion off) | `/api/v1/system/info` 0.2.0 / `PHASE_02`; `/ready` ready, database `ok`, ingestion `not_configured`; web `/markets` 200 |
| `pnpm typecheck` / `lint` / `test` | Pass / clean / **43 passed** (5 files) |
| `pnpm build` | Success, 11 static app routes. The first attempt was refused ("Another next build process is already running") while a `next dev` server was running; the retry succeeded. |

**Not run for this report:** `docker compose build`/`up` with the new migration, CI on GitHub (nothing pushed), visual check in a real browser, ingestion against Neon.

## 5. Safety guarantees (unchanged from Phase 01, extended)
* Still no trade, payment, escrow, withdrawal or ad-modification code. The three safety flags still abort startup. Only `GET` routes exist (tested).
* Ingestion uses the same public, unauthenticated `GET` endpoint (`ad-list`) as Phase 01. No new endpoint, parameter or header. No credentials sent (tested).
* No silent fallback: failed queries are stored as `FAILED`, the last good result decays to `STALE`, mock data is never substituted. Mock snapshots are stored and shown as `MOCK`.
* Polling discipline: at least 30 s per query, spaced requests, stop at the first retryable error, jittered backoff. No retries that would circumvent a limit.
* Stored data is minimized (pseudonyms, 7/90-day retention) and guarded by database constraints (positive prices, consistent counts, pseudonym format, one open alert per provider and type).

## 6. Configuration added

| Variable | Default | Purpose |
|---|---|---|
| `INGESTION_ENABLED` | `false` | Start the scheduler. Requires `DATABASE_URL` and `ADVERTISER_PSEUDONYM_KEY`. |
| `INGESTION_INTERVAL_SECONDS` | `60` (min 30) | Per-query polling interval |
| `INGESTION_REQUEST_SPACING_SECONDS` | `2` | Gap between requests in a cycle |
| `INGESTION_PAYMENT_METHODS` | `MTNMobileMoney,airtelmoney,BANK` | Provider payment-method identifiers (1–10, unique) |
| `INGESTION_ADS_PER_QUERY` | `20` | Ads requested per query (the provider caps it at 20) |
| `INGESTION_MAX_BACKOFF_SECONDS` | `900` | Backoff cap |
| `INGESTION_STALE_AFTER_SECONDS` | 3 × interval | Freshness threshold (≥ interval) |
| `INGESTION_ALERT_FAILURE_THRESHOLD` | `3` | Fully failed cycles before `PROVIDER_UNAVAILABLE` |
| `INGESTION_FLUSH_INTERVAL_SECONDS` | `0` | Write batching |
| `ADVERTISER_PSEUDONYM_KEY` | empty | HMAC key, ≥ 32 characters, server-side secret |
| `ADVERTISEMENT_RETENTION_DAYS` / `MARKET_SUMMARY_RETENTION_DAYS` | `7` / `90` | Retention (ads ≤ summaries, validated) |
| `HEALTH_CHECK_RETENTION_DAYS` / `ALERT_RETENTION_DAYS` | `30` / `90` | Retention |

All are documented inline in `services/api/.env.example`.

## 7. Operating cost
Running ingestion continuously keeps the Neon compute awake. With `INGESTION_FLUSH_INTERVAL_SECONDS=900`, the database is written once every 15 minutes and can scale to zero in between; the UI reads the newest results from memory. Expected storage ≈ 0.4 GB at steady state. Binance public endpoints and local tooling cost nothing. No paid services were added.

## 8. Known limitations and deviations
* **Single instance.** Two API processes with ingestion on would double polling and writes (ADR 0007).
* **Ad-level history is 7 days.** Longer history (Phase 06 backtesting) depends on the Binance terms review (ADR 0008).
* **Binance unknowns remain:** no published rate limits or SLA, top 20 ads per query, limit unit undocumented (`limit_unit_verified=false`), reachability from cloud egress untested, data-usage terms unresolved.
* Batched writes can lose up to one flush interval of history on a crash.
* Restarting the API pauses ingestion.

## 9. Readiness for Phase 03: READY WITH CONDITIONS
Phase 03 may start once approved, subject to:
1. **History to work with.** Run ingestion (local Postgres or Neon, both at `0002`) for at least several days before calibrating merchant scoring and cost thresholds on real data.
2. **Cost inputs from the operator.** Binance P2P fees and MTN MoMo / Airtel Money / bank charges are not documented in this repository. Phase 03 must take them from operator-maintained configuration with a recorded source and date, never hard-coded.
3. **Limit units.** Confirm the `minTransAmount` / `maxTransAmount` unit (Binance UI or signed `ads/search` schema) before limits gate opportunity sizing; until then treat them as unverified.
4. **Terms review** of Binance data usage remains open (mandatory before Phase 10, needed before extending retention).
