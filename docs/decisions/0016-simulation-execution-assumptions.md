# ADR 0016: Deterministic simulation with execution assumptions as recorded parameters

**Date:** 2026-12-24 · **Status:** Accepted

## Context
Phase 06 must show whether a strategy would have made money after costs, delays and failures, before any capital is risked. The only market history is what ingestion recorded. That is the top 20 ads of each slice, about every 78 s, with ad-level rows kept 7 days (ADR 0008). Fills between snapshots cannot be observed. Execution facts are unknown until Phase 07 reconciliation provides real data: how long an order takes, how often a counterparty cancels, what a failed mobile-money transfer costs.

A simulation that computed its own profit would compete with the profitability gate (ADR 0012) and could show a profit the gate would withhold. A simulation that used global randomness, or data from after the moment it models, could not be reproduced or trusted.

## Decision
* **One pure engine** (`domain/simulation.py`, no I/O) runs backtests and forward paper trading alike. Given the same snapshots, strategy, assumptions, costs and seed, it produces the same trades bit for bit. A run stores a SHA-256 of the snapshots it consumed (`inputs_sha256`) and of its trades (`results_sha256`). `scripts.simulation verify` replays a stored backtest and compares both hashes.
* **No new arithmetic.** Cycles are found and sized by the Phase 03 evaluator, and every net figure comes from the profitability gate (`assess_cycle`). The simulator only decides when, and at which recorded prices, a cycle is priced. It then subtracts the friction stated in the assumptions (`net_after_friction`). Without verified costs the gate blocks, and the strategy enters nothing.
* **Recorded time only.** A step due at `t` uses, for each slice, the newest successful snapshot observed at or before `t`, and only while that snapshot is fresh (`INGESTION_STALE_AFTER`). Nothing observed after `t` is used (tested).
* **Timeline of a cycle.**
  1. **Detected** at `t0`.
  2. **Buy** at `t1 = t0 + detection_latency_seconds`. The cycle is re-evaluated on the market at `t1`. If an ad has gone, the data is stale, the cycle no longer qualifies or capital is short, it is `MISSED`.
  3. **Sell** at `t2 = t1 + buy_completion_seconds`, into the original sell ad, else the best ad on the same rail that takes the size. Unsold attempts are retried on later snapshots until `max_hold_seconds`. After that the asset is `STRANDED` and written down to zero.
  4. **Capital** is locked from the buy until the cycle's worst-case time (payment windows plus route time; `cycle_minutes_when_unknown` if unknown) has passed, or later after a failure.
* **Failure model.** Each cycle draws five uniforms from SHA-512 of `seed | opportunity key | detection time`. There is no global random state, so a cycle meets the same luck whatever other cycles did, and runs with different assumptions face the same draws.
  * **Cancel** (`cancel_probability`): the counterparty cancels before payment. Nothing is paid; capital stays locked for the cycle time.
  * **Timeout** (`timeout_probability`): the payment window runs out after payment. The sending charge is lost, and the payment is refunded after `refund_delay_seconds`.
  * **Partial fill** (`partial_fill_probability`): a fill of `partial_fill_min_ratio` up to the full size, re-priced through the gate. If the smaller size no longer passes, the cycle is missed (`PARTIAL_UNSELLABLE`).
  * **Transfer failure** (`transfer_failure_probability`): capital is locked `transfer_failure_delay_seconds` longer and costs `transfer_failure_cost`. That charge is `UNKNOWN` and set to 0 by default: the operator must set it.
  * **Cost stress** (`cost_stress_ratio`): an extra cost as a share of capital. Used for sensitivity only.
* **Assumptions are parameters.** `ExecutionAssumptions` is a validated, hashed model. Every run stores the full set and its hash. A TOML `[assumptions]` table overrides the defaults.
* **Defaults** (`ExecutionAssumptions.conservative()`, `strategies/assumptions.toml`). These are guesses, not measurements:

  | Assumption | Default |
  |---|---|
  | Detection latency | 30 s |
  | Buy completion | 600 s |
  | Hold limit | 3600 s |
  | Cycle time when unknown | 60 min |
  | Cancel | 5 % |
  | Timeout | 2 % |
  | Partial fill | 10 % (at least 50 %) |
  | Transfer failure | 2 % (+3600 s, cost 0 = `UNKNOWN`) |

* **Sensitivity.** Each backtest also runs one-at-a-time scenarios around its base: frictionless, base, latency ×2 and ×4, no failures, failures ×2 (capped at 0.99), and two cost-stress levels. The results are stored with the run.
* **Outcomes.** A cycle ends as one of:
  * `COMPLETED`
  * `MISSED` (with a reason)
  * `CANCELLED`
  * `TIMED_OUT`
  * `STRANDED`
  * `ABANDONED`: still open when the run ended. It has no result and is excluded from P&L.

  Every trade and run is labelled `PAPER`, and check constraints in migration `0006` refuse anything else.

## Consequences
* With zero latency, zero failures and the same costs, a backtest equals the Phase 03 evaluator exactly (tested). With prices held constant, failures and latency never increase P&L (tested over seeds). On recorded prices latency can help or hurt, and the sensitivity report shows both.
* Results are only as good as the assumptions. Until Phase 07 measures real execution, they are scenarios, not forecasts, and every report says so.
* Fills between snapshots are modelled, not observed. The top-20 cut-off hides deeper liquidity, and a sale falls back only to visible ads.
* Backtests are limited to the 7 days of ad history (ADR 0008). Snapshots whose ads were purged are skipped and counted.
* No trade can be entered until the tariffs on a route are verified. That is the ADR 0012 gate working as intended.

## Revisit when
* Phase 07 reconciliation provides real execution times and failure rates: calibrate the defaults from them.
* The real cost of a failed transfer is verified: set `transfer_failure_cost`.
* Retention is extended after the Binance terms review, allowing longer backtests.
* Order-book depth beyond the top 20 becomes observable.
