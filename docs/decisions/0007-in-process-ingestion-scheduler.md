# ADR 0007: In-process ingestion scheduler with a conservative polling budget

**Date:** 2026-12-20 · **Status:** Accepted

## Context
Phase 02 must collect USDT/UGX advertisements continuously. The Binance public P2P Skill endpoints have no published rate limits or SLA (feasibility report §7), return at most 20 ads per query, and filter by one payment method per request. ADR 0001 forbids new infrastructure (queues, workers, schedulers) without a measured need. The database is Neon on a usage-billed plan: a process that writes every minute keeps the compute awake around the clock.

## Decision
* **Scheduler:** one asyncio task inside the API process (`app/services/ingestion/service.py`), started in the FastAPI lifespan. No separate worker, queue or cron service.
* **Off by default:** `INGESTION_ENABLED=false`. Enabling it requires `DATABASE_URL` and `ADVERTISER_PSEUDONYM_KEY` (validated at startup).
* **Query plan:** every combination of configured pair × `INGESTION_PAYMENT_METHODS` (default `MTNMobileMoney, airtelmoney, BANK`) × both user directions = 6 queries per cycle, 20 ads each.
* **Polling budget:** each query runs at most once per `INGESTION_INTERVAL_SECONDS` (default 60, minimum 30). The delay between cycles is never shorter than the interval (jitter only stretches it, up to 10 %). Requests in a cycle are sequential and `INGESTION_REQUEST_SPACING_SECONDS` apart (default 2 s): no bursts. Measured on 2026-12-20 (live Binance, 3 cycles): one cycle takes 12–15 s, each query repeats every ≈ 78 s, ≈ 4.6 requests per minute in total.
* **Fail fast:** a retryable provider error (HTTP 429/418 rate limit, 403 block, timeout, 5xx) ends the cycle immediately; the remaining queries are not sent. A non-retryable error for one query (invalid payload) is recorded and the cycle continues.
* **Backoff:** a fully failed or rate-limited cycle increments a backoff level. The next delay is `interval × 2^level`, capped at `INGESTION_MAX_BACKOFF_SECONDS` (default 900) and jittered down by up to 20 % (never above the cap, never below the interval). A successful, unthrottled cycle resets it.
* **No substitution:** a failed query is stored as a `FAILED` snapshot with its error code. The last good result stays visible but decays to `STALE`; mock data is never used in place of a live provider (ADR 0002).
* **Write batching:** snapshots are buffered in memory and written every cycle (`INGESTION_FLUSH_INTERVAL_SECONDS=0`) or in batches (for example 900 s) so a serverless database can scale to zero between writes. The newest result per query is always served from memory, so the UI never wakes the database. Up to 5,000 unwritten snapshots are kept if the database is unreachable; older ones are dropped and counted.
* **Alerts:** after every cycle, pure rules decide which alerts should be open: `PROVIDER_UNAVAILABLE` (critical, after `INGESTION_ALERT_FAILURE_THRESHOLD` fully failed cycles), `PROVIDER_RATE_LIMITED` (warning) and `DATA_STALE` (warning, a slice has no data newer than `INGESTION_STALE_AFTER_SECONDS`, default 3 intervals). Only transitions are written (`provider_alerts`) and logged; open alerts are re-adopted after a restart. Delivery to Telegram is Phase 05.
* **Single instance:** run the API with one process while ingestion is on. There is no leader election.

## Consequences
* Zero new infrastructure; the scheduler is unit-tested with an injected clock, sleep and randomness.
* Load on Binance is low and self-limiting. A throttled or blocked provider sees at most one request per cycle until it recovers.
* Restarting the API pauses ingestion; batched mode can lose up to one flush interval of history on a crash.
* Multiple replicas would poll and write in parallel. Deployment must stay single-instance until this is revisited.

## Revisit when
* Ingestion must run in more than one process or host (leader election via a Postgres advisory lock or a dedicated worker).
* Binance publishes rate limits, or the signed `ads/search` (paging) becomes available.
* Measured API latency suffers from the in-process loop.
