# ADR 0010: Opportunity definition, lifecycle and retention

**Date:** 2026-12-20 · **Status:** Accepted

## Context
Phase 03 turns the ingested Binance P2P snapshots into opportunities. The definition has to be precise enough to test, conservative enough that rounding, stale data or missing costs never make a trade look better than it is, and cheap enough that a serverless database (Neon) is not written on every cycle. The engine must not add provider requests.

## Decision
* **Opportunity = one cycle on one provider:** buy the asset from one advertisement on rail A (a `USER_BUYS_ASSET` slice) and sell it into one advertisement on rail B (a `USER_SELLS_ASSET` slice). `SAME_RAIL` when A = B; `CROSS_RAIL` otherwise, which adds the cost and time of moving the proceeds from B back to A. Identity while open: `provider|A|buy ad|B|sell ad`.
* **Inputs:** only the in-memory latest snapshots of the ingestion service, evaluated in a listener that runs after every ingestion cycle. Only `LIVE` (or `MOCK` in simulation) slices take part; a stale slice never creates or sustains an opportunity.
* **Size:** the largest quantity, floored to the venue's asset scale (2 for Binance P2P), that every **known** bound allows: both ads' available quantity and maximum limits, the send limit of A, the receive limit of B and the capital ceiling. It must also reach both ads' minimum limits. Unknown bounds produce warnings, not guesses.
* **Money:** conservative boundary rounding (FINANCIAL_PRECISION.md §8). Profitability is `NET_PROFITABLE` (all costs known, net profit > 0), `GROSS_ONLY` (some cost unknown, no net figure) or `NOT_PROFITABLE` (never reported).
* **Qualification:** both counterparties must reach `OPPORTUNITY_MIN_COUNTERPARTY_SCORE`; a net-profitable cycle must have net profit **above** `OPPORTUNITY_MIN_NET_PROFIT` and a net return of at least `OPPORTUNITY_MIN_NET_RETURN_RATIO`; a gross-only cycle needs a positive gross profit (it is shown, clearly labelled, so the operator can see what the missing costs hide).
* **Ranking and cap:** net-profitable first, then by profit (net, else gross). At most `OPPORTUNITY_MAX_PER_RAIL_PAIR` (default 5) are open per (A, B) pair. An open opportunity is never displaced by a better newcomer, so ids stay stable.
* **Lifecycle:** `DETECTED` (first seen) → `ACTIVE` (seen again on the next evaluation) → `EXPIRED` or `INVALIDATED`. `EXPIRED` means the data went away: a leg's slice became stale (`DATA_STALE`), an ad vanished (`AD_GONE`) or the process restarted (`ENGINE_RESTARTED`, applied at start-up to rows left open). `INVALIDATED` (`NO_LONGER_QUALIFIES`) means the data is current but the cycle no longer clears its costs or thresholds. An ended opportunity never reopens; if the cycle qualifies again it is a new opportunity. Reads also re-check freshness, so a slice that goes stale between cycles is not served as active.
* **Persistence:** a row is upserted only when its state or a money-relevant value (prices, size, cash flows, costs, profitability, size bounds) changes. Writes are buffered and flushed on `INGESTION_FLUSH_INTERVAL_SECONDS` (forced at shutdown); the buffer is capped at 2,000 changes. The full evaluation is stored as JSONB so each number can be recomputed with the recorded cost-profile hash.
* **Retention:** ended opportunities are purged after `OPPORTUNITY_RETENTION_DAYS` (default 90), at most hourly, in batches. Open ones are never purged.

## Consequences
* An opportunity reflects at most the top 20 ads per query; sizes are lower bounds on depth.
* Ads can change between snapshots (≈ 78 s apart with the default settings), so every opportunity is indicative and the UI says "verify on Binance before acting".
* Database writes scale with market changes, not with cycles.

## Revisit when
* Cross-provider opportunities are added (new providers: separate ADR).
* Phase 06 backtesting shows that the cap or the qualification rules hide useful cycles.
