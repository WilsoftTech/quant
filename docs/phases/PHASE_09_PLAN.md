# Phase 09 Plan: Merchant Management and Authorized Automation

| | |
|---|---|
| Status | **Planned, not approved. Highest-risk phase.** |
| Depends on | Phase 07 (ledger, reconciliation), operator authentication (see §7) |
| Ends with | `docs/phases/PHASE_09_IMPLEMENTATION_REPORT.md` and an independent security review |

## 1. Goal
Support the workflows of a **verified Binance P2P merchant account** that the operator owns and controls (advertisement management, order follow-up), with every action that changes anything on Binance explicitly confirmed by a human. This is the first phase in which the system may write to an exchange; everything about it is opt-in, narrow and auditable.

## 2. Scope

**In scope (only if every prerequisite in §7 is met)**
* **Merchant dashboard:** the operator's own ads and their performance against the market (read-only).
* **Ad management with mandatory human confirmation:** propose a price or quantity change (e.g. from Phase 03 market data), show the exact request and its effect, and send it only after the operator confirms that single action.
* **Order follow-up (read-only first):** open orders, payment windows, reminders.
* **Guardrails:** per-action limits (max price deviation from market, max quantity), daily action caps, a global kill switch, and a dry-run mode that logs the exact request without sending it.

**Permanently out of scope (unchanged prohibitions)**
* Withdrawals, transfers out, escrow release, payment confirmation and payment initiation. These remain forbidden and their flags keep aborting startup.
* Any action without a per-action human confirmation (no autonomous trading or repricing loops).
* Undocumented endpoints, scraping, header spoofing, or any account other than the operator's own verified merchant account.

## 3. Design outline
* **Superseding ADR required.** AGENTS.md §3 currently forbids changing advertisements. Phase 09 needs a new ADR that narrowly supersedes that rule for documented ad-management endpoints only, plus an update to AGENTS.md approved by the operator. Without it, nothing in this phase is built.
* **Separate interface and module:** a `MerchantActionClient` in its own package, never part of `MarketDataProvider` or `AccountHistoryProvider`. Existing safety tests keep proving that market-data code cannot write; new tests prove the merchant module can only call an allow-list of documented endpoints.
* **Verified endpoints only:** every ad-management endpoint, parameter and permission is verified in Binance's official documentation and recorded in `docs/api/` before use. **Currently UNKNOWN.**
* **Separate credentials:** a dedicated API key with only the permissions the verified endpoints require (never withdrawal or transfer), IP-restricted, stored server-side, and kept apart from the Phase 07 read-only key.
* **Two-step actions:** `propose` (creates a pending action with its exact payload and checks) → `confirm` (by an authenticated operator, within a short validity window, re-checked against fresh market data) → `send` → `record result`. Every step is in an append-only audit log.
* **Separate feature flag** (e.g. `MERCHANT_ACTIONS_ENABLED`) off by default, forbidden in mock mode, plus the kill switch.

## 4. Deliverables

| # | Deliverable |
|---|---|
| 1 | Superseding ADR and AGENTS.md update (operator-approved) |
| 2 | `docs/api/` record of the verified merchant endpoints and permissions |
| 3 | Read-only merchant dashboard |
| 4 | `MerchantActionClient` with endpoint allow-list, dry-run and kill switch |
| 5 | Propose/confirm/send workflow with limits and audit log |
| 6 | Operator authentication with MFA for confirmation |
| 7 | Updated threat model, security review (independent), incident runbook (key leak, wrong action, rollback) |
| 8 | Report |

## 5. Safety and compliance constraints
* Human confirmation per action; no batching of confirmations.
* Every request logged (without secrets) with who confirmed it and when.
* Legal review of the regulatory position of operating as a P2P merchant and automating it in Uganda: **required, not yet done**.

## 6. Acceptance criteria
- [ ] No request can be sent without a confirmed, unexpired, authenticated action (tested, including replay and race attempts).
- [ ] Only allow-listed endpoints can be called by the merchant module; market-data modules still cannot write (tested).
- [ ] Withdrawal, transfer and escrow-release flags still abort startup; no code for them exists (tested).
- [ ] Limits, daily caps, dry-run and kill switch work (tested).
- [ ] Independent security review completed and findings resolved or accepted in writing.
- [ ] A dry-run period and then a small, supervised live trial, recorded in the report.
- [ ] Full verification list passes.

## 7. Prerequisites (all required before starting)
1. Explicit operator approval for this phase and for each permission granted to the key.
2. The operator owns a **verified Binance merchant account** and accepts responsibility for actions taken through it.
3. Documented ad-management endpoints exist and their terms permit this use (**UNKNOWN**).
4. **Operator authentication with MFA** in front of every confirmation (pull the single-operator part of Phase 10 forward, or an access proxy with MFA as an interim measure, decided in an ADR).
5. Phase 07 reconciliation running, so the effect of every action can be checked.
6. Legal review (§5).

## 8. Cost
No new paid infrastructure expected. An independent security review may have a cost: approval needed.
