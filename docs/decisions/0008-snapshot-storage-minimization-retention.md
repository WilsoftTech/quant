# ADR 0008: Snapshot storage with data minimization and retention

**Date:** 2026-12-20 · **Status:** Accepted (terms review outstanding)

## Context
Phase 03 needs price history and per-advertiser behaviour (merchant reliability). Advertisement data comes from Binance's public P2P endpoints. Their terms on storing or redistributing that data have **not** been reviewed (feasibility report §8). Advertiser nicknames are public on Binance but are third-party personal data. Neon bills storage, and keeping ad-level rows for months would grow without bound.

## Decision
* **Two levels of history:**
  * `market_snapshots`: one row per query attempt (pair, direction, payment method): status, error code, best/worst price, ad count, liquidity, merchant count. Kept **90 days** (`MARKET_SUMMARY_RETENTION_DAYS`).
  * `advertisement_snapshots`: the ranked ads of each successful snapshot. Kept **7 days** (`ADVERTISEMENT_RETENTION_DAYS`). It cannot outlive its summary (validated).
* **No nicknames:** advertiser nicknames are replaced by `advertiser_key`, the first 128 bits of `HMAC-SHA256(ADVERTISER_PSEUDONYM_KEY, provider_id ␟ nickname)`. The key is a server-side secret (≥ 32 characters). Nicknames are never stored, logged or returned by the API. The pseudonym is stable, so the same advertiser can be followed across snapshots without storing who they are.
* **Precision:** NUMERIC columns only (prices `NUMERIC(38,18)`, quantities `NUMERIC(38,18)`, ratios `NUMERIC(20,10)`). Values are rounded (half-even) only when they exceed the column scale; values that fit keep the provider's scale exactly.
* **Retention job:** runs at most hourly after a successful flush, in batched transactions of 5,000 rows. It also purges `provider_health_checks` after 30 days and resolved alerts after 90 days.
* **Failures are history too:** failed attempts are stored as `FAILED` rows (no prices), so availability can be analysed later.

## Measured footprint (2026-12-20, live Binance, local Postgres)
3 cycles: 18 market snapshots and 315 ad rows (17.5 ads per snapshot). Average tuple size: 215 bytes per ad row and 132 bytes per snapshot row (`pg_column_size`). At 6 queries every ≈ 78 s (≈ 6,700 snapshots a day), that is ≈ 117,000 ad rows a day. Estimated steady state with index and page overhead (≈ 290 bytes per ad row, ≈ 260 bytes per snapshot row): **≈ 240 MB** of ad rows (7 days) plus **≈ 160 MB** of summaries (90 days), about **0.4 GB** in total. This is an estimate from a short run; measure again on Neon after a week.

## Consequences
* Phase 03 has 7 days of ad-level detail and 90 days of market summaries.
* Rotating the pseudonym key breaks advertiser continuity (old and new keys produce different pseudonyms). Treat the key like a database credential: back it up, rotate only deliberately.
* Storage stays bounded at a few hundred MB.

## Outstanding (not decided here)
The Binance data-usage and redistribution terms must be reviewed before retention is extended, before history is exposed to anyone other than the operator, and in any case before Phase 10. Until then, history is for the operator's own analysis only.

## Revisit when
* The terms review concludes, or Phase 03 shows it needs longer ad-level history.
* Storage measurements on Neon differ materially from the estimate above.
