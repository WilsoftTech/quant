# ADR 0021: Statistical anomaly detection with robust scores

**Date:** 2026-12-26 · **Status:** Accepted

## Context
Phase 08 should flag unusual market behaviour: price and spread outliers, sudden liquidity drops, provider instability and unusual merchant behaviour. The flags must be deterministic and testable, and must not depend on a model (PHASE_08_PLAN.md §2). Hourly aggregates already exist in SQL (Phase 04, `bucketed_history`). P2P books are noisy and have occasional extreme ads, so mean and standard deviation would be pulled by the very outliers they are meant to detect.

## Decision
* **Robust score.** For each series, the value of the **target hour** is compared with the same series over the preceding baseline (`ANOMALY_BASELINE_DAYS`, default 7 days of hourly buckets): `score = 0.6745 × (value − median) / max(MAD, 0.1 % of |median|, 0.01)`. The floor stops a perfectly flat baseline from turning a 1 UGX move into an infinite score.
* **Detectors.**

  | Detector | Measured on | Flags |
  |---|---|---|
  | `PRICE_OUTLIER` | average best price per rail and direction | both ways |
  | `SPREAD_OUTLIER` | gross spread per rail pair | both ways |
  | `LIQUIDITY_DROP` | average visible quantity | downwards only |
  | `PROVIDER_INSTABILITY` | share of failed polls | upwards only, and only with at least 2 failures in the hour |
  | `MERCHANT_SHARE_SHIFT` | share of ads placed by merchants | both ways |
* **Thresholds.** `|score| ≥ ANOMALY_THRESHOLD` (default 3.5, the usual cut-off for this score) is `MEDIUM`. Twice the threshold is `HIGH`. A series needs at least 24 baseline hours to be judged.
* **When.** On ingestion cycles, once per completed hour, after `INGESTION_FLUSH_INTERVAL_SECONDS` plus 2 minutes, so the hour's snapshots are stored. Each anomaly has a key (`kind:series:hour`) and is written once: re-detection is idempotent. `python -m scripts.ai detect --hours N` covers stored history. Kept for `ANOMALY_RETENTION_DAYS`.
* **Meaning.** An anomaly says "this hour is unusual for this series". It is gross market data, never a trading signal, and it triggers nothing. It is shown in `/ai` labelled *Statistical · no AI*, and AI commentary may cite it.

## Consequences
* Ad history is kept for 7 days and hourly summaries for 90, so a 7-day baseline is available from summaries alone.
* Hourly resolution misses spikes shorter than an hour that average out. The 5-minute buckets could be used later, with a correspondingly longer warm-up.
* The 3.5 threshold and the floors are conventions, not calibrated. They are configurable, and the report says so.

## Revisit when
* A few weeks of live anomalies exist: compare the flags with what the operator saw, and tune the threshold and floors.
* Seasonality (time of day, weekends) produces regular false flags: compare against the same hour of previous days instead.
