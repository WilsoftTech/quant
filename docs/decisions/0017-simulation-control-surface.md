# ADR 0017: Simulation control surface: operator CLI and configuration, read-only API

**Date:** 2026-12-24 · **Status:** Accepted

## Context
Strategies must be stored and backtests started somewhere. The API is GET-only (AGENTS.md §5), unauthenticated, and meant for private deployment only (ADR 0006). Adding the first state-changing routes would need CSRF protection, local-only binding and authentication before any exposure (Phase 10). Paper trading must never acquire a path to a provider write.

## Decision
* **The operator CLI** (`uv run python -m scripts.simulation`) controls stored state:
  * `strategy import <file> --by <name>`: store a `[strategy]` TOML file as the key's next version. Importing content equal to the latest version stores nothing.
  * `strategy list` and `strategy show <key> [--version]`
  * `backtest <key> [--from --to | --days ≤ 31] [--seed] [--assumptions <file>] [--no-sensitivity] --by <name>`: replay stored snapshots and store the run with its metrics and sensitivity.
  * `runs`, `show <run id>`, and `verify <run id>` (replay from recorded inputs and seed, and compare the hashes).

  It uses the API's settings (`DATABASE_URL`). It reads snapshots and verified costs, and writes only strategies, runs and paper trades. It never calls a provider.
* **Forward paper trading is configuration.** It is enabled with `PAPER_TRADING_ENABLED=true` and `PAPER_STRATEGY_KEY` (plus optional `PAPER_STRATEGY_VERSION`, `PAPER_SEED` and `PAPER_ASSUMPTIONS_FILE`). Startup aborts unless ingestion is on, a database is configured and a key is set. The runner subscribes to ingestion cycles and advances the same simulator a backtest uses. It writes on the ingestion flush schedule, so a serverless database is not woken more often.
  * A process start begins a new run, and runs a previous process left `RUNNING` are closed as `STOPPED` (`ENGINE_RESTARTED`).
  * A clean stop records the cycles still open as `ABANDONED`.
* **Strategies are append-only.** The `strategies` table reuses the `reject_history_change` trigger of migration `0004`. A run references the exact version and its content hash.
* **The API stays GET-only.** Its simulation routes are read-only:
  * `GET /simulation/paper`
  * `GET /simulation/strategies`
  * `GET /simulation/runs?kind=&limit=`
  * `GET /simulation/runs/{id}`
  * `GET /simulation/runs/{id}/cycles?limit=`

  `/paper-trading` in the web app shows them. Every response and view is labelled `PAPER`.
* **No path to a provider write.** A test checks that the simulation modules import nothing from providers or any HTTP client. Another checks that the domain modules stay pure.

## Consequences
* Starting a backtest from the UI is not possible. The operator runs the CLI, and the UI shows the result.
* Changing the paper strategy needs a restart with new settings. That also starts a new run, so no run mixes two strategies.
* Paper results live in their own tables and never appear in portfolio views. Phase 07's real ledger stays separate.
* Cycles open at a crash are lost, as queued alerts are (ADR 0015). The run is closed as `STOPPED` at the next start.

## Revisit when
* Interactive runs from the UI are wanted. The first non-GET routes need their own ADR (CSRF, local-only binding) and, before any exposure, Phase 10 authentication.
* More than one paper strategy must run at once.
