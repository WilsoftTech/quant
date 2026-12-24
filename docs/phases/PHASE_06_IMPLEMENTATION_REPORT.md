# Phase 06 Implementation Report: Paper Trading and Strategy Backtesting

| | |
|---|---|
| Date | 2026-12-24 |
| Branch | `phase/06-paper-trading`, based on the Phase 05 commit `a827b6e` (Phases 04 and 05 not yet merged to `main`) |
| Plan | [PHASE_06_PLAN.md](PHASE_06_PLAN.md), approved by the operator on 2026-12-24 |
| Decisions | [ADR 0016](../decisions/0016-simulation-execution-assumptions.md) (simulation and execution assumptions), [ADR 0017](../decisions/0017-simulation-control-surface.md) (control surface) |
| New dependencies | None |
| Migration | `0006_paper_trading` (reversible). Applied to Neon on 2026-12-24 together with `0005`; `alembic check`: no drift |
| Production readiness | **Not claimed.** No trade can be simulated until tariffs are verified; the forward run of several days has not been done. |

## 1. Summary
A versioned strategy can now be replayed over stored snapshots, or run forward on live snapshots as ingestion collects them. In both cases the simulation models:

* the delay between detecting a cycle and acting on it
* ads that disappear and prices that move between snapshots
* partial fills, counterparty cancellations and payment-window timeouts
* transfer failures, with their delay and cost
* capital locked while a cycle is open

Each run reports net P&L, return on capital, hit rate, average, best and worst cycle, drawdown, capital utilisation and a cost breakdown. Each backtest also runs a sensitivity sweep. Everything is simulated and labelled `PAPER`, and there is no code path from a strategy to a provider.

The simulator adds no profit arithmetic of its own. Cycles come from the Phase 03 evaluator, and every net figure from the ADR 0012 gate. So until the tariffs on a route are verified, a strategy enters nothing, and every report says why.

## 2. Delivered

| # | Deliverable | Where |
|---|---|---|
| 1 | Strategy model and validation: entry thresholds, rails, merchant-score floor, capital limit, open cycles, size rule, cooldown; versioned and hashed. Execution assumptions as a validated, hashed model | `app/domain/strategy.py`, `strategies/example.toml`, `strategies/assumptions.toml` |
| 2 | Deterministic replay engine. Recorded time only, so no look-ahead. Seeded SHA-512 draws per cycle. Failure and delay models. Capital lock-up. Outcomes `COMPLETED`, `MISSED` (with a reason), `CANCELLED`, `TIMED_OUT`, `STRANDED`, `ABANDONED` | `app/domain/simulation.py`; `cycle_facts` shared with the evaluator (`app/domain/opportunity.py`); `sending_charge` and `net_after_friction` in `app/domain/profitability.py` |
| 3 | Forward paper-trading runner on ingestion cycles. Off by default, fails closed on bad configuration. Writes on the flush schedule; a restart closes the previous run | `app/services/simulation/paper.py`, `PAPER_*` settings |
| 4 | Metrics with documented formulas, sensitivity scenarios, bit-for-bit `verify`; read-only API and the `/paper-trading` view | `app/domain/performance.py`, `app/services/simulation/backtest.py`, `scripts/simulation.py`, `GET /simulation/*`, `apps/web/features/paper-trading/` |
| 5 | Migration `0006`: append-only `strategies`, `simulation_runs`, `paper_trades`, all `PAPER` by check constraint; 180-day retention of finished runs | `migrations/versions/0006_paper_trading.py`, `app/services/simulation/repository.py` |
| 6 | ADRs 0016 and 0017, FINANCIAL_PRECISION §10, DATA_MODEL, architecture §6d, README, `.env.example`, threat model row 11, indexes, this report | `docs/`, root files |

## 3. Design notes
* **One engine, two drivers.** A backtest groups stored snapshots into ingestion cycles (ticks) and advances the simulator once per tick. The paper runner advances the same simulator after each live cycle, so the two agree on the same snapshots.
* **What a step may see.** For each slice, the newest successful snapshot observed at or before the step's time, and only while it is fresh. A stale slice when an order is due makes the cycle `MISSED` (`DATA_GAP`).
* **Luck is per cycle.** Draws depend only on seed, opportunity key and detection time. Changing an assumption therefore changes outcomes only through that assumption, which is what makes the sensitivity comparisons meaningful.
* **Reproducibility evidence.** Each run stores the hashes of the snapshots it consumed and of its trades, the strategy version and content hash, the full assumptions, the seed and the cost-profile fingerprints. `verify` replays a stored backtest and compares both hashes.
* **Two routes to the net figure.** The metrics recompute net P&L as gross − costs − buffers − friction. Any mismatch raises an error rather than returning a number, as in the gate.

## 4. Tests added
101 backend tests and 9 web tests:

* **`test_simulation_domain.py` (70, with parametrized seeds).**
  * Frictionless backtest equals the evaluator exactly, over every rail pair. Reproducible bit for bit; seed and inputs change the hashes.
  * Failures and latency never increase P&L at constant prices, over seeds; more latency never helps there either.
  * An ad gone before the order is a miss; a price move is priced at the new price; no look-ahead; stale data is a gap. The sale falls back to another ad; an unsold asset is stranded and written down.
  * Cancel, timeout, partial fill and transfer failure. Capital limit and open cycles bound concurrency; size rule; thresholds, rails and cooldown.
  * No trade without verified costs or on mock data; abandoned cycles have no result. Timeline and tick grouping.
  * Metric formulas, drawdown and the equity curve, empty runs. Scenarios; frictionless is best at constant prices.
  * Strategy validation and versions, stable hashes, JSON round trip.
* **`test_simulation_api.py` (22).** Paper status without a database; stored reads need the database; run ids validated. Paper configuration fails closed; disabled by default with no listener. Example files parse and bad files are refused. **No simulation module imports a provider or an HTTP client**, and the domain modules stay pure.
* **`test_simulation_database.py` (9, PostgreSQL).** Strategies versioned and append-only; snapshots stream back exactly; a backtest is stored and reproduced from its recorded inputs. Only `PAPER` rows can be stored; retention purges finished runs and their trades. The paper runner records a forward run and reports a missing strategy; the API reads runs and trades; the CLI imports, runs, shows and verifies.
* **Web, `paper-trading.test.tsx` (9).** The `PAPER` labels and "no order is placed"; runs and the newest run's metrics. The cost breakdown, assumptions, sensitivity and limitations; equity curve and cycles; the kind filter. The runner on and why it is not running; the empty and error states; axe (structure).

One existing test changed: `test_notification_database.py` pinned the Alembic head to `0005`. It now checks that the head is at or after `0005`.

## 5. Verification (real results, 2026-12-24, Windows)

| Command | Result |
|---|---|
| `uv run ruff format --check .` | 132 files already formatted (after clearing a corrupt `.ruff_cache` that made ruff panic) |
| `uv run ruff check .` | All checks passed |
| `uv run mypy` | Success: no issues found in 131 source files |
| `uv run pytest` with `TEST_DATABASE_URL` (local `wilsoft_quant_test`) | **545 passed**, 5 deselected (`live` marker), 0 skipped: every database test ran |
| `pnpm typecheck` | pass |
| `pnpm lint` | pass |
| `pnpm test` | **130 passed** |
| `pnpm build` | success; 15 static routes, `/paper-trading` among them |

Neon (`production` branch): `alembic upgrade head` ran `0004 → 0005 → 0006`; `alembic current` reports `0006_paper_trading (head)`; `alembic check` reports no new upgrade operations.

**First backtest on Neon (2026-12-24).**

* **Setup:** strategy `mtn-same-rail-example` v1 imported by Karugaba (sha256 `0aaf45f4…`). Run `d868338a-6855-4015-8190-1742f0efa533`, 7 days (2026-12-17 20:23 to 2026-12-24 20:23 UTC), seed 1, `strategies/assumptions.toml`.
* **Result:** 0 snapshots in 0 ticks, 0 cycles, net P&L 0 UGX; every sensitivity scenario 0.
* **Why:** Neon holds **no** market snapshots (`market_snapshots` and `advertisement_snapshots` are empty), because ingestion has not stored data there. No settlement profile is verified either. The run tested the end-to-end path only, not a strategy.
* **Import note:** the first import attempt failed with a transient `OperationalError`; the retry succeeded.

Not run: a forward run on real stored data.

## 6. Acceptance criteria

| Criterion | Status |
|---|---|
| A backtest is reproducible bit for bit from its recorded inputs and seed (tested) | **Met.** Domain test, and the PostgreSQL test that stores a run and reproduces it with `verify`. |
| With zero failure probability, zero latency and the same cost profile, the backtest matches the Phase 03 evaluator exactly (tested) | **Met.** |
| With prices held constant, failures or latency never increase P&L (tested over seeds); on recorded prices both directions are reported | **Met.** Tested over seeds; the sensitivity report shows latency ×2 and ×4 next to the base and frictionless runs. |
| All metrics are Decimal, with documented formulas and rounding | **Met.** FINANCIAL_PRECISION §10. |
| A forward paper-trading run of at least several days, reported with its limitations | **Not met: blocked.** It needs ingestion running continuously (the always-on host is not provisioned), and verified tariffs. Without verified tariffs the run would record zero cycles, and its report would say so. |
| Full verification list passes | **Met** (§5). |

## 7. Known limitations
* **No cycle can be entered yet.** Every route's tariffs are unverified, so the gate blocks every net figure. This is by design (ADR 0012).
* **Assumptions are guesses.** Delays and failure rates stay unmeasured until Phase 07 reconciliation. The cost of a failed transfer is `UNKNOWN` and defaults to 0.
* **Data depth.** Ad history covers 7 days (ADR 0008), snapshots are about 78 s apart and show the top 20 ads, so fills between snapshots are modelled, not observed.
* **Retention runs only inside the paper runner.** With `PAPER_TRADING_ENABLED=false`, finished backtests are never purged. Adding the purge to the ingestion retention job or to the CLI is a small follow-up.
* **Single process, single strategy.** The forward runner runs one strategy per API instance. Cycles open at a crash are lost, and the run is closed as `STOPPED` at the next start.
* **No UI control.** Backtests start from the CLI; the API stays GET-only (ADR 0017).
* **Real-browser accessibility audit not repeated** for `/paper-trading`: jsdom axe only (structure, no contrast).

## 8. Safety posture
* **No orders, no provider writes.** Simulation code imports no provider or HTTP client (tested). The trading, withdrawal and payment-automation switches still abort startup.
* **`PAPER` everywhere.** Domain models, database check constraints, API responses and every UI view. Paper tables are separate from any future real ledger.
* **No unverified profit.** Every net figure passes through the gate; reports state their data window, assumptions and that past results do not predict future ones.
* **No new dependencies, infrastructure or cloud resources.**

## 9. Readiness for the next phase
Phase 07 (portfolio and double-entry accounting) can start independently. Before Phase 06 results mean anything:

1. Verify the tariffs and settlement profile of at least one route.
2. Run a backtest over the stored window, then a forward paper run of several days on the always-on host (approval needed), and append the results to this report.
3. Calibrate the assumptions from Phase 07 reconciliation data when it exists.
