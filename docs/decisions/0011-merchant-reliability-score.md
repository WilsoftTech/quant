# ADR 0011: Merchant reliability score from Binance's 30-day statistics

**Date:** 2026-12-20 · **Status:** Accepted

## Context
A spread is worthless if the counterparty does not complete the order. Binance P2P advertisements carry three counterparty statistics: 30-day order count (`monthOrderCount`), 30-day completion rate (`monthFinishRate`, a fraction) and positive-feedback rate (`positiveRate`, a fraction). The plan also mentioned ad persistence and price stability across snapshots, but those need history that ad-level retention (7 days) and the young database do not yet provide reliably.

## Decision
* **Formula** (`app/domain/merchant.py`, Decimal, floored to 4 digits):
  `score = 0.5 × completion + 0.3 × positive feedback + 0.2 × min(orders, 100) / 100`.
  A statistic Binance does not report counts as 0 and marks the score `incomplete`.
* **Grades:** A ≥ 0.95, B ≥ 0.85, C ≥ 0.70, otherwise D.
* **Minimum history:** fewer than 20 orders in 30 days marks the score `low_history`; opportunities with such a counterparty carry the `LOW_HISTORY_COUNTERPARTY` warning.
* **Use:** `OPPORTUNITY_MIN_COUNTERPARTY_SCORE` (default 0, i.e. off) filters opportunities on the weaker of the two counterparties.
* **Storage:** scores are not stored. They are a pure function of statistics already in `advertisement_snapshots` and are computed on read (current scores from the latest snapshots, observation history from the last 7 days). Counterparties appear only as pseudonyms (`advertiser_key`, ADR 0008).

## Consequences
* The score is transparent and reproducible from public data, but it trusts Binance's statistics and says nothing about payment fraud (Phase 07 reconciliation addresses that).
* No `merchant_scores` table and no extra retention to manage.

## Revisit when
* Enough history exists to add ad persistence and price stability (Phase 06 can test whether they predict completed trades).
* The operator's own trade outcomes (Phase 07) can calibrate the weights.
