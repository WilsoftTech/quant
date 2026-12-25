# Phase 07 Plan: Portfolio Management and Double-Entry Accounting

| | |
|---|---|
| Status | **Approved by the operator on 2026-12-25 and implemented** ([report](PHASE_07_IMPLEMENTATION_REPORT.md)). |
| Depends on | Phase 03 (cost model); benefits from Phase 06 (strategy context) |
| UI sections | `/portfolio`, `/transactions` (currently "Planned · Phase 07") |
| Ends with | `docs/phases/PHASE_07_IMPLEMENTATION_REPORT.md` |

## 1. Goal
Trustworthy books for the operator's real P2P activity: every UGX and USDT movement across Binance and payment rails recorded once, balanced, reconciled against the source of truth, and reported with exact arithmetic.

## 2. Scope

**In scope**
* **Accounts:** chart of accounts for Binance (P2P/funding), MTN MoMo, Airtel Money, bank accounts, fees, gains/losses, equity. Multi-currency (UGX with 0 minor units, USDT).
* **Double-entry ledger:** journal entries with postings; every entry balances per currency; entries are immutable (corrections are reversing entries, never edits).
* **Trade cycles:** group the legs of a real buy-and-sell cycle with its costs to report realised profit per cycle.
* **Reconciliation:**
  * Binance: C2C order history through the documented **signed, read-only** `listUserOrderHistory` endpoint (feasibility report §3), with a read-only, IP-restricted API key.
  * Mobile money and bank: import of statements exported by the operator (file upload/CLI). No mobile-money API is assumed; any API integration must first be verified in official documentation and recorded in `docs/api/`.
  * Matching rules, a reconciliation report and an exceptions queue for unmatched items.
* **Portfolio view:** balances per account and currency, capital allocation, realised P&L, cost totals; valuation of USDT in UGX with the price source and time shown.

**Out of scope**
* Moving funds, initiating payments, releasing escrow (prohibited).
* Tax filing (exports only; tax treatment needs professional advice).
* Multiple users (Phase 10).

## 3. Design outline
* **Domain:** `Account`, `JournalEntry`, `Posting` with invariants enforced in `domain/` (pure) **and** in the database (constraint trigger or deferred check that postings of an entry sum to zero per currency). NUMERIC columns from `app/database/types.py`.
* **First signed request in the codebase.** This changes Phase 01–02 guarantees (no HMAC signing, no API keys in provider code; both tested). It needs an ADR that:
  * adds a separate `AccountHistoryProvider` interface (not the market-data contract), read-only by type;
  * keeps the key and secret as `SecretStr`, server-side only, never logged (extend redaction tests);
  * requires the Binance key to have reading permission only, IP restriction, and no trading, withdrawal or transfer permission; the app verifies the key's permissions at startup if the documented API allows it, and refuses to run otherwise;
  * updates the safety tests precisely (signing allowed only in that module, only for GET).
* **Personal financial data** arrives in this phase: column-level encryption for sensitive fields (counterparty names, phone numbers, statement references), stricter retention, and an updated threat model (THREAT_MODEL row 9).
* **Imports** are parsed with strict schemas, stored with a hash of the source file, idempotent (re-importing the same file creates nothing new).
* **Migration `0007`:** `accounts`, `journal_entries`, `postings`, `trade_cycles`, `statement_imports`, `reconciliation_items`.

## 4. Deliverables

| # | Deliverable |
|---|---|
| 1 | Ledger domain with invariants and property-based tests |
| 2 | Database constraints enforcing balanced, immutable entries |
| 3 | Binance read-only order-history adapter (signed GET) with ADR and safety-test update |
| 4 | Statement importers for the operator's MoMo, Airtel and bank exports (formats confirmed from real samples, sanitized fixtures) |
| 5 | Reconciliation engine, report and exceptions view |
| 6 | Portfolio and transactions views |
| 7 | Encryption of sensitive columns, key management notes, backups / point-in-time restore plan |
| 8 | ADRs, DATA_MODEL, FINANCIAL_PRECISION, THREAT_MODEL, SECURITY, report |

## 5. Safety and compliance constraints
* Read-only towards every external system. The Binance key must not have trading or withdrawal permission; the safety flags still abort startup.
* Real statements and keys never enter the repository; fixtures are sanitized and fictitious.
* Uganda's Data Protection and Privacy Act, 2019 applies to counterparty data: minimise what is stored, document the lawful basis and retention (review required).

## 6. Acceptance criteria
- [ ] It is impossible to persist an unbalanced or edited entry (domain and database tests).
- [ ] Trial balance is zero per currency after any sequence of operations (property-based test).
- [ ] Re-importing a statement or re-fetching order history is idempotent.
- [ ] A month of real activity reconciles, with every exception explained (manual check, recorded in the report without personal data).
- [ ] No secret or personal data appears in logs (tested).
- [ ] Full verification list passes.

## 7. Prerequisites and open questions
* **Read-only, IP-restricted Binance API key** (cross-phase prerequisite in ROADMAP.md): needs explicit approval and a fixed egress IP.
* **Operator-approved change to AGENTS.md §3**, which today forbids every signed Binance request: allow signed, read-only GET requests in the account-history module only.
* Statement export formats from MTN MoMo, Airtel Money and the bank: **UNKNOWN** until the operator provides samples.
* Valuation source for USDT/UGX (P2P mid, reference price): an accounting-policy decision for the ADR.
* `hypothesis` for property-based tests, a crypto library for column encryption: dependency approval.

## 8. Cost
No new paid services. Neon storage grows modestly; enable backups/point-in-time restore within the plan's limits.
