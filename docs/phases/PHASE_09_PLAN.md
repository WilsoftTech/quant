# Phase 09 Plan: Merchant Management and Authorized Automation

| | |
|---|---|
| Status | **Approved by the operator on 2026-12-26. Highest-risk phase.** AGENTS.md amended; ADRs 0022–0023 accepted. Real writes stay blocked until the live-send gates (ADR 0022 §9) are met. See §9–§10. |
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

## 9. Groundwork status (2026-12-26)
The operator first approved groundwork only: documentation, no code. That has since been superseded by the phase approval in §10. No code that can change an advertisement exists yet.

| Item | State | Where |
|---|---|---|
| Endpoint verification (prerequisite 3, deliverable 2) | **Partly met.** Ad endpoints are documented only in Binance's P2P Skill, not in the formal developer reference. The key permission is unnamed. Terms, the Offline status value, the floating-ratio unit and quantity semantics are UNKNOWN or conflicting. | [BINANCE_C2C_MERCHANT_ADS.md](../api/BINANCE_C2C_MERCHANT_ADS.md) |
| Superseding ADR and AGENTS.md text (deliverable 1) | **Accepted 2026-12-26; AGENTS.md amended.** Narrowed to repricing offline fixed-price ads and Online/Offline for one ad per call. | [ADR 0022](../decisions/0022-authorized-merchant-ad-management.md) |
| MFA for confirmations (prerequisite 4) | **Accepted 2026-12-26.** Interim CLI confirmation with passphrase-protected TOTP; no new HTTP surface, no new dependency. | [ADR 0023](../decisions/0023-operator-confirmation-mfa.md) |
| Operator approval (1) | **Met** 2026-12-26 (phase approved) | — |
| Verified merchant account (2) | **Not met** (unknown) | — |
| Binance written confirmation of permitted use and key permission | **Not met** (new, from the endpoint record) | ADR 0022 acceptance condition 3 |
| Phase 07 reconciliation on real data (5) | **Not met:** no read-only key yet | Phase 07 report |
| Legal review (6) | **Not met** | — |

Design refinements from the groundwork, now in ADR 0022:
* `ads/update` must resend the whole ad, so every send re-reads the ad and refuses on any difference (a concurrent edit).
* `ads/post`, the Closed status, floating prices and quantity changes are excluded.
* Sending runs only from the CLI, never from the API process.
* Order reads return unmasked counterparty nicknames, which are never stored.

## 10. Approval and the "no wrong live price" requirement (2026-12-26)
The operator approved Phase 09 and required that there be **no risk of publishing a wrong price on a live ad**. No system that writes to an exchange can promise zero risk, so ADR 0022 removes the risk structurally where it can and states what remains:
* **No in-place edits.** The system never changes the price of an online ad. It takes the ad offline, reprices it, and reads it back.
* **Verified before publishing.** It puts the ad online only when the price stored at Binance equals the confirmed `Decimal` exactly and passes the band, losing-side, step and precision checks on fresh LIVE data. Otherwise the ad stays offline.
* **Fail-safe.** A read after publishing sends Offline automatically on any mismatch.
* **Typo guard.** The operator retypes the price when confirming, with passphrase and TOTP.
* **Remaining risks:**
  * an in-band price that the operator truly intends but regrets;
  * a fixed price going stale as the market moves, since no repricing loop will exist;
  * the unknown effect of Offline on orders opened just before it;
  * host compromise (ADR 0023).

`CURRENT_PHASE` moves to `PHASE_09` when the build starts.
