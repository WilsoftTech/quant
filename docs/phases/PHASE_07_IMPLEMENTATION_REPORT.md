# Phase 07 Implementation Report: Portfolio Management and Double-Entry Accounting

| | |
|---|---|
| Date | 2026-12-25 |
| Branch | `phase/07-accounting`, based on the Phase 06 branch at `6c2b4ac` (Phases 04 to 06 not yet merged to `main`) |
| Plan | [PHASE_07_PLAN.md](PHASE_07_PLAN.md), approved by the operator on 2026-12-25, together with the AGENTS.md §3 amendment, the two dependencies, the generic statement importer and the valuation policy |
| Decisions | [ADR 0018](../decisions/0018-signed-read-only-account-history-and-ledger.md) (signed read-only account history, ledger, encryption), [ADR 0019](../decisions/0019-portfolio-valuation-conservative-bid.md) (valuation at the conservative bid) |
| New dependencies | `cryptography>=46` (51.0.1, column encryption), `hypothesis>=6.140` (6.179.0, development only: property-based tests) |
| Migration | `0007_ledger_accounting` (reversible). Applied to the local test database, and to Neon on 2026-12-26 (`alembic check`: no drift) |
| Production readiness | **Not claimed.** The signed adapter is tested against mocked responses only, and no real statement has been imported. |

## 1. Summary
The operator's real books now exist. They are labelled `REAL` and kept apart from the `PAPER` tables.

* **One rule per source.** Every Binance P2P order and every statement line becomes exactly one journal entry, under a stable key. Fetching or importing again creates nothing new.
* **Balanced twice.** Entries balance per currency in the pure domain and again in PostgreSQL at commit. They can be neither edited nor deleted: a correction is a reversing entry.
* **Clearing and reconciliation.** The fiat side of an order waits in a clearing account until the matching statement line moves it. Reconciliation pairs orders with lines, and everything else becomes an exception that the operator explains.
* **The portfolio** shows balances, capital at the conservative bid with its price source, realised results of closed trade cycles, and costs.

**The first signed requests in the codebase:** two documented read-only Binance GETs, sent from the operator CLI only. Before every fetch, the key itself must prove that it can only read and that it is IP-restricted.

Statement formats are **UNKNOWN**, because no samples exist. The importer is therefore a strict, mapped CSV reader, and its example mappings are placeholders. The two personal fields kept (memo, counterparty) are encrypted.

## 2. Delivered

| # | Deliverable | Where |
|---|---|---|
| 1 | Ledger domain: accounts with roles and rails, signed postings, entries balanced per currency, reversals (once, never of a reversal), trial balance, trade-cycle results; exact 80-digit arithmetic for ledger sums. Property-based tests | `app/domain/ledger.py` |
| 2 | Database enforcement: deferred balance trigger, composite currency key, reversal-once and no-reversal-of-reversal, append-only triggers on nine tables | `migrations/versions/0007_ledger_accounting.py`, `app/database/models.py` |
| 3 | Binance read-only adapter: `AccountHistoryProvider`; a signed client for two paths, GET only; key permission check before every fetch; 30-day windows, paging, 180-day limit. ADR 0018, AGENTS.md §3 amendment, narrowed safety tests | `app/providers/account_history.py`, `app/providers/binance_account/`, `app/services/ledger/sync.py`, `tests/test_safety.py` |
| 4 | Statement importer: a mapped CSV per source (amount, or credit and debit; fees; statuses; date-only formats; thousands separators), strict and capped, idempotent by file hash and record key. Real formats UNKNOWN, so the example mappings are placeholders | `app/services/ledger/files.py`, `ledger/ledger.example.toml` |
| 5 | Reconciliation: one-to-one deterministic matching (exact amount, opposite direction, rail, time window), stored matches, an exceptions queue, explanations with an optional reclassifying entry, a report | `app/domain/reconciliation.py`, `app/services/ledger/repository.py` |
| 6 | Portfolio and transactions views: read-only API (`/ledger/trial-balance`, `/ledger/entries`, `/ledger/cycles`, `/reconciliation`, `/portfolio`) and the `/portfolio` and `/transactions` pages | `app/api/v1/routes.py`, `app/services/ledger/views.py`, `apps/web/features/portfolio/`, `apps/web/features/transactions/` |
| 7 | Encryption of personal fields: Fernet in a separate table, keys rotatable, CLI-only, retention purge. Key management and backup / point-in-time restore notes | `app/core/protection.py`, README → *Ledger* and *Backups*, `.env.example` |
| 8 | Docs: ADRs 0018 and 0019; AGENTS.md §3; BINANCE_C2C_ORDER_HISTORY.md and feasibility §15; DATA_MODEL; FINANCIAL_PRECISION §11; SYSTEM_ARCHITECTURE §6e; THREAT_MODEL rows 1, 5, 9, 10, 14 and 15 with Phase 07 residual risks; SECURITY.md; README; ROADMAP; indexes; this report | `docs/`, root files |

The operator CLI is `uv run python -m scripts.ledger`. Every write to the books goes through it, and the API stays GET-only.

## 3. Design notes
* **Clearing makes reconciliation visible.** A P2P BUY posts its fiat as owed to the clearing account, and the MoMo payment out of the wallet settles it. The clearing balance is therefore exactly the fiat still waiting for a matching line, and the portfolio shows it separately from capital.
* **Conversion accounts, not exchange rates.** An order touches two currencies through one conversion account per currency. Each currency balances on its own, and no rate is ever applied inside an entry. A trade cycle's realised result is minus its conversion, income and expense postings. It is reported only once every asset unit bought has been sold.
* **Undocumented means not posted.** Binance does not document `tradeType` for maker orders, or whether `amount` includes the commission. Maker orders are stored but not posted: they become exceptions. Orders with a commission carry `COMMISSION_BASIS_UNVERIFIED`. The open questions are in [BINANCE_C2C_ORDER_HISTORY.md](../api/BINANCE_C2C_ORDER_HISTORY.md) §5.
* **Exactness at 38 digits.** Ledger amounts can have 38 digits, more than the 34 of `financial_context()`. Writing this report showed that unary minus and `abs()` round to the current context, which is 28 digits by default. The ledger now negates with `copy_negate()` and sums in an 80-digit context that traps `Inexact`. A test pushes a 38-digit order through its entry, its reversal and the sums.
* **No simulated prices on real books.** The valuation uses `LIVE` snapshots only. A `MOCK` snapshot leaves the holding `UNKNOWN`, which is tested.
* **Personal data never leaves the CLI.** The API process has no encryption key and never loads the signed client (tested). Its responses report only `has_personal_data`.

## 4. Tests added
**115 backend tests** (545 → 660) and **8 web tests** (130 → 138).

* **`test_ledger_domain.py` (50).**
  * Balanced entries, non-zero postings, scale and size bounds, one currency per account, unique codes and roles.
  * Reversals cancel exactly, happen once and are never reversed again. Unknown accounts are refused.
  * **Hypothesis:** the trial balance is zero per currency after any sequence of entries and reversals, and changing any single posting of a balanced entry makes it unbuildable.
  * Order posting rules for BUY, SELL and commission. Maker, missing role, unsupported currency and incomplete orders are not posted. Statement-line entries and fees.
  * Stable record keys that ignore personal fields. Cycle results, closed and open. The key permission check (fail closed, `ipRestrict` typed).
  * Reconciliation: one to one, deterministic, direction, rail, window, date-only lines, already matched. Hypothesis: every record is accounted for exactly once.
  * Valuation: lowest fresh rail bid, rounded down, unknown without a fresh price, **never at MOCK prices**. 38-digit exactness.
* **`test_ledger_files.py` (14).** Chart and entry files, statement mappings (single and split amounts, fees, statuses, date-only, separators, parentheses), size and row caps, duplicate transaction ids. **Errors never quote a cell value.**
* **`test_binance_account.py` (15).** Binance's published HMAC vector. The two paths and GET only; parameters, header, no redirects. Error mapping (418/429, 403, 5xx, -1021/-1022/-2014/-2015). Windows, paging and history bounds; exact milliseconds. Sync refuses an unsafe key before fetching. Signatures and keys are redacted from logs.
* **`test_ledger_api.py` (8).** The routes return 503 without a database. GET-only is enforced for every route by `test_safety.py`. The portfolio is valued at the conservative bid with a `LIVE` data mode. No capital without fresh prices. Reconciliation rules come from `LEDGER_CONFIG_FILE` and fail closed.
* **`test_ledger_database.py` (18, PostgreSQL).**
  * The database refuses an unbalanced entry at commit, a posting in another currency, any `UPDATE` or `DELETE`, a second reversal and the reversal of a reversal.
  * Chart, entries, order history and statements are idempotent. A changed order is a conflict.
  * Personal fields are encrypted at rest and purged on schedule.
  * The rest of the path: reconcile, explain (with reclassification), report and cycles. The API reads the books without personal data.
  * The CLI runs the whole path, and **no personal field or key appears in any log record or output**.
* **`test_safety.py` (changed and added).** Market-data providers never sign or write. Signing happens in the account-history module only, and its client reads two paths with GET only. The API process never loads it. The account-history contract has no mutation method, and the ledger cannot reach a market-data provider.
* **`test_logging.py` (+5).** Encryption keys, counterparty, memo and phone fields are redacted, as structured fields and as `key=value` text.
* **Web, `ledger.test.tsx` (8).** Portfolio: capital, holdings and shares, the valuation source and depth warning; *Incomplete* without a price; the error state. Transactions: trial balance, open exceptions, cycles and journal; the account filter; an unbalanced ledger and unstored matches. axe (structure) on both pages.

Existing tests changed: `test_api.py` and `test_ingestion_api.py` (version `0.4.0`, `PHASE_07`). The signing test in `test_safety.py` was split and narrowed rather than removed.

## 5. Verification (real results, 2026-12-25, Windows)

| Command | Result |
|---|---|
| `uv run ruff format --check .` | 156 files already formatted |
| `uv run ruff check .` | All checks passed |
| `uv run mypy` | Success: no issues found in 155 source files |
| `uv run pytest` with `TEST_DATABASE_URL` (local `wilsoft_quant_test`) | **660 passed**, 5 deselected (`live` marker), 0 skipped: every database test ran |
| `alembic upgrade head`, `check`, `downgrade 0006_paper_trading`, `upgrade head` (test database) | No new upgrade operations detected; the downgrade and the re-upgrade ran; current `0007_ledger_accounting (head)` |
| `pnpm typecheck` | pass |
| `pnpm lint` | pass |
| `pnpm test` | **138 passed** (14 files) |
| `pnpm build` | success; 15 static routes, `/portfolio` and `/transactions` among them |

Not run:
* any live Binance call (no key exists);
* an import of a real statement (no samples);
* migration `0007` on Neon;
* a real-browser accessibility audit of the two new pages.

## 6. Acceptance criteria

| Criterion | Status |
|---|---|
| It is impossible to persist an unbalanced or edited entry (domain and database tests) | **Met.** Domain validation, plus the database: the deferred balance trigger, the composite currency key, the append-only triggers and the reversal constraints, each tested against PostgreSQL. |
| Trial balance is zero per currency after any sequence of operations (property-based test) | **Met.** Hypothesis over random entries and reversals. The database sums are checked after the CLI path too. |
| Re-importing a statement or re-fetching order history is idempotent | **Met.** File hash and record keys; tested in the domain, against PostgreSQL and through the CLI. |
| A month of real activity reconciles, with every exception explained | **Not met: blocked.** It needs the operator's read-only, IP-restricted Binance key and real statement exports, and neither exists yet. The mechanism is tested end to end on fictitious data. |
| No secret or personal data appears in logs (tested) | **Met.** Redaction tests for keys, signatures and personal field names. The CLI database test captures every log record of a full run and finds none of the personal values or the key. Parse errors never quote cell values. |
| Full verification list passes | **Met** (§5). |

## 7. Known limitations
* **Mocked only.** Nothing about the signed endpoints has been observed live. `listUserOrderHistory`'s page does not state its signing parameters. The code signs it under the general `USER_DATA` rule, and the first live call settles that.
* **Maker orders and commissions** need manual attention until their semantics are known (BINANCE_C2C_ORDER_HISTORY.md §5–6).
* **Statement mappings are placeholders.** Each needs review against a sanitized real export. Formats that are not CSV (PDF statements, for example) are not supported.
* **Unrealised profit is not computed**, because there is no lot-level cost basis. Realised results need the operator to group entries into cycles (`cycle create`).
* **Valuation needs ingestion running.** Without fresh live snapshots, USDT is unvalued and capital is not claimed (ADR 0019).
* **Reconciliation matches orders to statement lines only.** Transfers between the operator's own accounts, cash deposits and other movements are explained by hand, with an optional reclassifying entry.
* **Data protection review outstanding.** The lawful basis and retention of counterparty data under Uganda's Data Protection and Privacy Act, 2019 still need review.
* **Point-in-time restore is not yet verified on Neon.** README → *Backups* lists the steps.

## 8. Safety posture
* **No orders, no fund movement.**
  * The two signed requests read history and key permissions only. The client cannot reach any other path or method.
  * A key with any permission besides reading, or without an IP restriction, is refused before any fetch.
  * The trading, withdrawal and payment-automation switches still abort startup.
* **Separation.** The API process never loads the signed client and holds no encryption key. The ledger has no route to a market-data provider. Real books never mix with `PAPER` results (all tested).
* **Minimised personal data.** Two encrypted fields, deleted after one year by default. Binance counterparty nicknames are never parsed.
* **No cloud resources, keys or deployments** were created. Real statements, keys and the operator's ledger files are git-ignored (`services/api/ledger/` keeps only the examples).

## 9. Readiness and next steps
Before the books mean anything:

1. **Binance key.** Create a Binance API key with *Enable Reading* only, IP-restricted to the host that runs the CLI (operator action). Then run `binance check-key` and a first `binance sync --days 30`, and record the findings of BINANCE_C2C_ORDER_HISTORY.md §6 here.
2. **Statement mappings.** Export one statement per rail. Map each against a sanitized copy, and add that copy as a fictitious fixture.
3. **Neon.** Apply migration `0007` to Neon (approval needed). Then verify point-in-time restore once.
4. **A month of real activity.** Reconcile it, explain every exception, and append the result here without personal data.
5. **Calibration.** Use the reconciled data to calibrate the Phase 06 execution assumptions and to compare realised costs with the verified tariffs (ADR 0012).

Phase 08 (AI-powered market intelligence) does not depend on these steps. It needs its own approval.
