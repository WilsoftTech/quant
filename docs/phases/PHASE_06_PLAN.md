# Phase 06 Plan: Paper Trading and Strategy Backtesting

| | |
|---|---|
| Status | **Approved by the operator on 2026-12-24.** Implemented: see the [report](PHASE_06_IMPLEMENTATION_REPORT.md). |
| Depends on | Phase 02 (recorded snapshots), Phase 03 (cost model, evaluator) |
| Ends with | `docs/phases/PHASE_06_IMPLEMENTATION_REPORT.md` |

## 1. Goal
Show whether a strategy would actually have made money, after costs, delays and failures, before any capital is risked. Everything in this phase is simulated and labelled `PAPER`.

## 2. Scope

**In scope**
* **Strategy definition:** declarative, versioned strategies (entry thresholds, size rules, rails, merchant-score floor, capital limits) built on the Phase 03 evaluator.
* **Backtesting:** deterministic replay of recorded snapshots through the same evaluator and cost profile, with a fixed random seed.
* **Execution modelling:** latency between detection and action, ad disappearance and price moves between snapshots, partial fills, counterparty cancellation and payment-window timeouts, mobile-money transfer delays and failures, capital lock-up while a cycle is open.
* **Paper trading (forward test):** the same strategy runs live against incoming snapshots and records simulated trades in a paper ledger.
* **Reports:** net P&L, return on capital, hit rate, average and worst cycle, drawdown, capital utilisation, cost breakdown, sensitivity to cost and latency assumptions.

**Out of scope**
* Real orders of any kind.
* The real accounting ledger (Phase 07). Paper books are separate and can never be mixed with real ones.

## 3. Design outline
* **Pure simulation core** in `domain/` (no I/O): given snapshots, a strategy, a cost profile and a seed, produce trades and results. Same inputs → same outputs.
* **Assumptions are parameters**, not constants: every failure probability and delay is configurable, recorded with the run, and swept in sensitivity analysis. Defaults are conservative and documented as assumptions, not facts.
* **Storage (migration `0006`):** `strategies` (versioned), `backtest_runs` (inputs, seed, data window, cost-profile version, results), `paper_trades` (simulated legs, NUMERIC, labelled `PAPER`).
* **Control surface:** strategies and runs are started from a CLI script or operator configuration, keeping the API GET-only. If interactive runs from the UI are wanted, adding the first non-GET routes needs an ADR (CSRF, local-only binding until Phase 10 authentication).
* **Data window:** ad-level history is kept 7 days (ADR 0008). Longer backtests need either a longer retention (only after the Binance terms review) or must run on summaries with explicit limitations.

## 4. Deliverables

| # | Deliverable |
|---|---|
| 1 | Strategy model and validation |
| 2 | Deterministic replay engine with execution and failure models |
| 3 | Paper-trading runner on live snapshots |
| 4 | Performance and sensitivity reports (API + UI view) |
| 5 | Migration `0006` and retention for runs and paper trades |
| 6 | ADRs (simulation assumptions; control surface), FINANCIAL_PRECISION (metrics), DATA_MODEL, report |

## 5. Safety and compliance constraints
* `PAPER` label everywhere; paper results never appear in real portfolio views.
* No code path from a strategy to a provider write.
* Results state their data window, assumptions and that past results do not predict future ones.

## 6. Acceptance criteria
- [ ] A backtest is reproducible bit for bit from its recorded inputs and seed (tested).
- [ ] With zero failure probability, zero latency and the same cost profile, the backtest matches the Phase 03 evaluator exactly (tested).
- [ ] With prices held constant, adding failures or latency costs never increases P&L (tested over seeds). On recorded prices latency may help or hurt; results report both.
- [ ] All metrics are Decimal, with documented formulas and rounding.
- [ ] A forward paper-trading run of at least several days, reported with its limitations.
- [ ] Full verification list passes.

## 7. Risks and open questions
* 7-day ad history limits backtest depth (terms review, ADR 0008).
* Snapshots are ≈ 78 s apart and show only the top 20 ads: fills between snapshots are modelled, not observed.
* Failure and delay parameters are guesses until Phase 07 reconciliation provides real execution data; calibrate then.

## 8. Cost
None beyond existing storage. Backtests run locally.
