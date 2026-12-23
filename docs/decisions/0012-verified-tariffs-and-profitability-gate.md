# ADR 0012: Verified, versioned tariffs and a single profitability gate

**Date:** 2026-12-21 · **Status:** Accepted · **Supersedes:** [ADR 0009](0009-operator-cost-profiles.md)

## Context
ADR 0009 kept every cost in one operator file. Nothing recorded who checked a number, against which source, or until when it holds, and any value typed into the file produced a net profit. It also could not express what really happens to the money: whether the proceeds stay in the wallet, are moved or are withdrawn as cash, with a separate withdrawal tax.

The rule for Phase 03A: **without a complete, valid, verified and applicable cost profile, no net profit is ever reported.**

## Decision

### One gate
* `app/domain/profitability.py` is the only code that computes a net figure. `assess_cycle` returns either a `PASSED` gate with a projection, or a `BLOCKED` gate with reasons and no number. No caller can obtain a figure that skipped a check.
* The gate is applied when an opportunity is evaluated and **again at every read** (`recheck`). If the data went stale, the opportunity ended, or a tariff was revoked, replaced or expired in the meantime, the figure is withheld.
* Every present or future consumer (API, dashboard, ranking, alerts, AI) reads the gate's result. A test fails if a net figure is computed elsewhere. A database constraint rejects a net value on a row whose gate is not `PASSED` or whose data is not `LIVE`.
* All results are `PROJECTED`. `REALIZED` is reserved for reconciled trades (Phase 07), and nothing produces it.

### Tariffs and evidence
* A tariff is one charge of one provider for one service, with its brackets, currency, deduction method, effective period, source (URL, title, time read, excerpt, SHA-256) and open questions. A tariff without brackets is **unknown**, never zero. A zero charge needs an explicit evidence statement.
* Versions are numbered, immutable and identified by a SHA-256 of their content. Triggers reject `UPDATE` and `DELETE`.
* The repository ships what official pages state (`cost_profiles/tariffs/*.toml`). AGENTS.md §3 forbids hard-coded real prices in code. These are data files with provenance, which the Phase 03A brief asks for, and they have no effect until a person verifies them.

### Reviews
* Every import starts as `PENDING_VERIFICATION`. A review (`VERIFIED` or `REJECTED`) is an append-only record with reviewer, time, note, effective date and a re-verification deadline of at most 180 days.
* A review names the first characters (at least 12) of the content hash, so it applies to exactly the content that was read.
* A newer version nobody has reviewed **blocks** the tariff (`TARIFF_CHANGED`) instead of silently continuing with the old charge. Two verified versions with the same effective date block as contradictory.
* **Reviews are recorded with an operator command, not over HTTP.** The API has no authentication until Phase 10 and is GET-only. An open "approve" endpoint would let anyone who reaches the port approve a tariff. The UI shows the evidence, a checklist, the history and the exact command.

### Settlement profile
* A versioned, reviewed document states, per pair of rails, the steps the money takes (`PAY_SELLER`, `RECEIVE_PAYMENT`, `MOVE_FUNDS`, `CASH_WITHDRAWAL`) and whether the proceeds are retained or withdrawn. Each step names its tariffs. A missing charge blocks, and so does an extra one (double counting).
* It also states the operator's capital ceiling, the realistic share of an ad, the minimum counterparty history, whether unverified ad limits are accepted, and three buffers (slippage, risk, fixed). Buffers are shown as assumptions, never as charges. There are no defaults.

### Currency
Exchange fees must be in the traded asset and rail charges in the fiat. USD is not USDT: a mismatch blocks, because no verified exchange rate exists.

## Consequences
* After installation no net profit is shown anywhere. This is the intended state until an operator completes the reviews.
* The Phase 03 `CostProfile` file, `COST_PROFILE_PATH` and `GET /cost-profile` are removed. Net figures on rows stored before the gate are cleared by migration `0004`, and a downgrade does not restore the columns (the originals remain in `details`).
* Migration `0004` must be applied before the new version runs with ingestion on.
* The engine needs the database for costs. If tariffs cannot be reloaded for three refresh intervals, the loaded copy counts as unusable and the gate blocks.
* Tariffs expire by design: somebody has to check them again at least every 180 days.
* The hash proves which text was reviewed, not that the reviewer judged it correctly. The reviewer name is a statement, not an authenticated identity.
* Triggers do not stop `TRUNCATE` or a database owner who drops them. They prevent accidental and application-level rewriting.

## Revisit when
* Authentication exists (Phase 10): reviews in the UI, authenticated reviewers, possibly four-eyes approval.
* Reconciled trades exist (Phase 07): compare projected with realized costs.
* A provider publishes tariffs through a documented, verifiable interface.
