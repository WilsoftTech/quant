# Phase 03A Implementation Report: Verified Cost Profiles and Profitability Safety

| | |
|---|---|
| Date | 2026-12-21 |
| Version | 0.3.1 (API and web) |
| Branch | `phase/03a-verified-cost-profiles`, based on `phase/03-arbitrage-engine` |
| Design | [ADR 0012](../decisions/0012-verified-tariffs-and-profitability-gate.md) (supersedes ADR 0009) |
| Net profit reporting | **BLOCKED, by design**, until the operator completes §6 |
| Production readiness | **Not claimed** |

## 1. Summary
**No net profit is reported without a complete, valid, verified and applicable cost profile.** One module computes net figures. It returns either a projection or the reasons there is none, and it is applied again at every read. Tariffs, settlement profiles and reviews are immutable, versioned records with sources and content hashes.

17 tariffs were transcribed from official pages. **None is verified, and 10 have no usable charge** because the provider does not publish it in full. The system therefore shows gross figures and the reasons net is withheld. That is the correct result with the evidence available today.

## 2. What the Phase 03 audit found

| Finding | Resolution |
|---|---|
| Any number typed into the TOML profile produced a net profit. No reviewer, evidence, expiry or history. | Reviewed, hashed, expiring versions |
| The gate ran only at evaluation: a net figure stayed visible after its costs changed | Applied again at every read |
| Exchange fees were a fiat estimate, although Binance takes USDT | Charged in the asset, reducing what can be sold |
| No withdrawal, withdrawal tax or cash-versus-wallet distinction | Explicit settlement routes |
| MOCK data could show a net profit | Blocked by the gate and by a database constraint |

Provider abstraction, Decimal arithmetic, ingestion and the read-only API are unchanged.

## 3. Implemented

| Area | What | Where |
|---|---|---|
| Domain | Tariffs, brackets, routes, reviews, version selection | `app/domain/costs.py` |
| Gate | Checks, projection, re-check, simulator | `app/domain/profitability.py` |
| Services | Store, imports, evidence hashing, reviews, API views | `app/services/costs/` |
| Operator command | `import`, `list`, `show`, `evidence`, `verify`, `reject` | `scripts/cost_profiles.py` |
| Database | 4 append-only tables, `gate_status`, constraints; reversible | `migrations/versions/0004_verified_tariffs.py` |
| Tariffs | 17 tariffs with provenance | `cost_profiles/tariffs/` |
| API (GET) | `/cost-profiles`, `/cost-profiles/tariffs/{key}`, `/cost-profiles/simulation`; `/cost-profile` removed | `app/api/v1/routes.py` |
| UI | Settings > Cost Profiles: brackets, evidence, status, history, review steps, simulator, warnings. Opportunities show why net is withheld. | `apps/web/features/cost-profiles/` |

`COST_PROFILE_PATH` was removed. No variable or dependency was added.

### Differences from the brief
* **Reviews are recorded by command, not by a button in the UI.** The API has no authentication until Phase 10, so an approve endpoint would let anyone who reaches the port approve a tariff. The UI gives the evidence, a checklist and the exact command.
* **Realized P&L is reserved, not implemented.** Nothing observes completed trades before Phase 07. Every figure is labelled projected.

## 4. Tariff evidence (read 2026-12-21, all `PENDING_VERIFICATION`)

| Charge | Official source states | Recorded as |
|---|---|---|
| MTN send, wallet to bank, agent withdrawal | Full bracket tables, no effective date | Brackets, open question on the date |
| MTN withdrawal tax | Per-band amounts matching 0.5 % up to 4,000,000. The 4,000,001–5,000,000 row lists 35,000, but 0.5 % of 5,000,000 is 25,000. | 0.5 % up to 4,000,000; the contradictory band is left out |
| MTN receive | Not stated | Unknown |
| Airtel receive | Free (page dated 2026-04-14) | Zero, with evidence |
| Airtel send, to bank, withdrawal, tax | Headline figures only, no brackets | Unknown. Not inferred from MTN. |
| Binance taker, buy and sell | A range, 0.06 to 0.08 USDT (announcement 2025-09-22). The account rate is shown only after login. | Unknown |
| Binance maker, buy and sell | 0.10 % (announcement 2023-03-13) | Recorded, marked historical. The engine does not use it. |
| Bank send, receive, to wallet | No bank named | Unknown |

The current withdrawal-tax law was **not** confirmed: the 2025 Excise Duty amendment was not read.

## 5. Verification (real results, 2026-12-21, Windows)

| Check | Result |
|---|---|
| `ruff format --check .`, `ruff check .` | Clean |
| `mypy` (strict) | No issues in 99 files |
| `pytest`, without database | **315 passed** (311 before the PR #5 fixes) |
| `pytest -m database`, throwaway local PostgreSQL 17 databases | **38 passed** (12 + 6 + 20), including migration round trip and model parity. After the PR #5 fixes: **41 passed** in one run against local `wilsoft_quant_test` |
| `pnpm typecheck`, `lint`, `test`, `build` | Pass, clean, **71 passed**, 14 pages built. After the PR #5 fixes: pass, clean, **74 passed**, build succeeds |
| `alembic upgrade head`, `current`, `check` on Neon `production` (operator approval) | `0003` → `0004_verified_tariffs (head)`, no drift. No opportunities were stored, so no net figure was cleared. |
| `docker compose config -q` | Valid |
| Headless Chrome, real tariffs, mock market data | Desktop and 390 px render; no console errors |

One database test failed once in the final run. It read the history before the engine's first write had finished, a timing fault in the test that dates from Phase 03. The test now waits for the row. That file then passed 8 of 8 runs under parallel load.

**Not verified:**
* `pytest -m live` (5 tests) and the dependency audits were not run. No dependency changed.
* A blocked or passed opportunity was not seen in a browser, because the mock market has no positive spread. Component and API tests cover both.
* The Docker images were not rebuilt.

### Review of Phase 03 (PR #4)
CodeRabbit's 23 findings on PR #4 were read after it had been merged. Two no longer applied after Phase 03A: fees that fall as the amount rises, and a wrong path in the example profile. The other 21 are fixed on this branch: 17 in code, tests or settings documentation, 4 in the data model and phase plans. The most important:
* A clock set back could store an end before the detection and block every later save.
* Opportunities of a previous process stayed open when the database was down at start-up.
* An ended opportunity could be shown as open until the next save, and newer snapshots could make an old result look fresh.
* Retention stopped while nothing changed.
* Stale merchants were listed as current, and simulated merchant history could be labelled live.
* Rounding could exceed a fiat limit or the capital ceiling by less than 1 UGX.

Each behavioural fix in the engine has a test that fails on the previous code. The merchant-history fix is covered by a database test.

### Review of Phase 03A (PR #5)
CodeRabbit raised 10 findings on PR #5 (3 major, 7 minor). All 10 were confirmed in the code and fixed on this branch. Each code fix has a test, and each test was seen to fail on the previous code.
* **Profile and tariff keys could collide.** The CLI and `add_review` look up a tariff first, so a profile named like a tariff could never be reviewed, and append-only storage gives no way to rename it. An import is now refused when the other kind already uses the key, in either order. CodeRabbit's re-review then found that two imports at the same moment could both pass that check. Every import now takes one shared transaction-scoped advisory lock and holds it until commit.
* **Overlapping reloads could undo a revocation.** A reload that started earlier but finished later could put back the approved copy. Reloads now run one at a time, reading and installing the book together.
* **The sell order was undersized.** A percentage sell fee left more than step rounding unsold (200 received at 10 %: 180 sold instead of 181.81), and this could block a reachable sell minimum. The engine now sells the largest amount, in venue steps, that still covers its own fee, bracket by bracket. A balance with no published fee still blocks.
* **The capital ceiling was dropped.** While a tariff was unverified, the approved profile's ceiling no longer bounded the payment, and the result reported `NO_CAPITAL_CEILING`. It now bounds the payment. Net figures stay blocked.
* **The cost simulator priced later charges on the wrong amounts.** Later rail charges were priced on gross proceeds, and the sell fee on the full quantity, so the charges did not add up to the total. With a complete plan, each charge now shows the amount and charge from the projection's own ledger.
* **A zero `maximum` was not treated as free.** Such a bracket charges nothing, yet it could be verified without the source's statement that the service is free. Now it cannot.
* **Interface fixes.** A minimum-only charge was labelled "Free". A simulator result stayed visible after its inputs were edited. The revision history did not reload after a review.
* **Documentation.** The threat model now says the flush interval is not a revocation deadline. While reloads fail, the old copy stays usable for up to three intervals (45 minutes at 900 s).

### Required test coverage

| Requirement | Test file |
|---|---|
| Fixed and percentage fees, boundaries, 0.5 % tax once, unknown versus zero, MTN transcription | `test_costs.py`, `test_profitability.py` |
| Withdrawn versus retained, multi-leg, USDT fees, maker/taker, rounding, insufficient balance | `test_profitability.py` |
| USD, USDT and UGX mismatch; expired, missing, contradictory and changed tariffs; mock and stale data | `test_costs.py`, `test_profitability.py` |
| Reproducibility after a tariff change, append-only history, tampered rows, constraints, command line | `test_cost_database.py` |
| Gate in every API read; only one module computes net; no reviews over HTTP | `test_safety.py`, `test_opportunity_api.py` |
| Invariant: incomplete evidence never yields a net figure (seeded randomized) | `test_profitability.py` |

## 6. Operator input required
The shortest path to a first net figure is **buy with MTN, sell to MTN, keep the money in the wallet**:

1. **Binance taker rates** for buy and sell orders from your account's P2P fee page, and how each fee is deducted. Import them as a new version.
2. **MTN receive charge:** official evidence, including if it is free.
3. **MTN send tariff:** compare the brackets with the source, find the effective date, then verify.
4. **Settlement profile:** copy `cost_profiles/example.toml`, state your routes, capital, buffers and whether you accept the undocumented ad-limit unit, then import and verify it.

Other routes also need the full Airtel tariff guide, a named bank with its tariff, and confirmation of the withdrawal tax from the Uganda Revenue Authority (including the band above 4,000,000).

Migration `0004` is applied to Neon (2026-12-21). The tariffs are **not** imported there yet: run `scripts.cost_profiles import` for each file. Any other database needs the migration before this version runs with ingestion on.

## 7. Known limitations
* A verification proves which text was approved, not that the judgement was right. The reviewer name is not authenticated.
* Provider pages are not monitored. A tariff change is noticed on import or when the verification lapses (at most 180 days).
* A revocation reaches the engine at the next successful reload. A reload is due after one interval (at least 60 s, or 15 minutes with `INGESTION_FLUSH_INTERVAL_SECONDS=900`) and runs with the next ingestion cycle. While reloads fail, the old copy stays usable for up to three intervals (45 minutes at 900 s). Restarting applies a revocation at once. See the threat model.
* Triggers block `UPDATE` and `DELETE`, not `TRUNCATE` or a database owner.
* Migration `0004` clears net figures stored by Phase 03. A downgrade does not restore the columns; the originals remain in `details`.
* Worst case (3,600 combinations, all profitable before costs), one evaluation takes about 0.4 s blocked or 0.55 s with verified costs, and other requests wait that long.
* At 390 px every page, including those from earlier phases, scrolls 7 px sideways because of the top-bar badges. Left alone as outside this feature.

## 8. Safety posture
Live trading, withdrawals, payment automation and ad management remain absent, and their flags still abort start-up. The API is GET-only. The only new writes are cost records, made by an operator command.
