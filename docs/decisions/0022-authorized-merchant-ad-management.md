# ADR 0022: Authorized merchant ad management, narrowly superseding the ad-change prohibition

**Date:** 2026-12-26 · **Status:** Proposed (draft for operator review; **not approved, not in force**)

> This ADR changes nothing while it is Proposed. AGENTS.md §3 still forbids every advertisement change, and no code for this ADR exists. It takes effect only once every condition in "Acceptance requires" is met and the operator approves it in writing. When that happens, AGENTS.md is amended with the text in §8, in the same change.

## Context
Phase 09 ([plan](../phases/PHASE_09_PLAN.md)) would support the operator's own verified Binance P2P merchant account: adjusting their ads to the market, with every change confirmed by a person. Two rules block it:
* AGENTS.md §3 forbids "code that … changes advertisements".
* [ADR 0018](0018-signed-read-only-account-history-and-ledger.md) allows signed requests only as **GET**s to two paths, from one module.

What Binance documents ([BINANCE_C2C_MERCHANT_ADS.md](../api/BINANCE_C2C_MERCHANT_ADS.md)):
* The formal developer reference has **no** ad-management endpoint.
* The official P2P Skill documents signed `POST /sapi/v1/c2c/agent/ads/{update, updateStatus, post}` and reads of the caller's own ads and orders. Updates need "merchant permission". The key permission is unnamed. The Skill requires an operation summary and explicit user confirmation before every write ("Never auto-execute").
* Several semantics are conflicting or UNKNOWN: the value of Offline, the `tradeType` encoding, the unit of the floating ratio, and the meaning of a quantity change. Terms of use are not stated.
* `ads/update` must resend the **whole** ad: read it, merge the change, send it all.

The risk is new in kind. Every earlier phase could at worst show a wrong number. This one could publish a wrong price on a live ad that others trade against with real money.

## Decision (proposed)

### 1. Exactly which actions
**Writes**, the only ones the module can send:

| Action | Endpoint | Limits |
|---|---|---|
| Change the price of one ad | `POST /sapi/v1/c2c/agent/ads/update` | Only `price` on a fixed-price ad (`priceType=1`). Every other field is copied unchanged from a read taken immediately before (§3). |
| Take one ad online or offline | `POST /sapi/v1/c2c/agent/ads/updateStatus` | Exactly one `advNo` per call. Online or Offline only, never Closed. |

**Reads:** `ads/listWithPagination`, `ads/getDetailByNo`, `orderMatch/listOrders`, `orderMatch/getUserOrderDetail`, and the existing `account/apiRestrictions` key check.

**Excluded, with no code:**
* `ads/post` (new ads);
* the Closed status;
* floating-price and quantity changes, until their semantics are verified and a further ADR adds them;
* counterparty-filter, payment-method, remark and auto-reply edits;
* complaint writes and evidence uploads;
* anything that places, cancels, pays or releases an order, transfers, or withdraws. Those stay forbidden in every phase.

### 2. A separate, closed module
* A `MerchantActionClient` lives in its own package, `app/providers/binance_merchant/`. It is not part of `MarketDataProvider` or `AccountHistoryProvider`.
* **Allow-list by construction:** two sets, `MERCHANT_READ_PATHS` and `MERCHANT_WRITE_PATHS`.
  * `post_write` refuses any path outside the write set, and any body field the action does not own.
  * There is no generic request method.
  * Redirects are never followed.
* **Safety tests:**
  * Only this package may send a non-GET signed request.
  * Market-data, ledger and AI packages still cannot write. The existing no-POST and no-signing tests keep passing, with this package as their only new exception.
  * No code path exists for the excluded endpoints. A test checks the source for their paths.
  * `LIVE_TRADING_ENABLED`, `WITHDRAWALS_ENABLED` and `PAYMENT_AUTOMATION_ENABLED` still abort startup.
* **The API process never loads the module** (as in ADR 0018). Sending runs only from the operator CLI on the private host (ADR 0017's control surface; authentication in proposed [ADR 0023](0023-operator-confirmation-mfa.md)). The web UI may show proposals and the audit log, read-only.

### 3. Propose → confirm → send → record
1. **Propose:**
   * Inputs: one ad, one change, and the market evidence that motivates it (a Phase 03 snapshot id).
   * Stored: a pending action with the exact request body, a hash of that body, the fresh ad read it was built from, and a short validity window (default 120 s, at most 300 s).
2. **Confirm:**
   * The operator confirms **that single action** by its id and body hash, with a fresh MFA code (ADR 0023). No batch confirmation exists.
   * A confirmation is single-use. It is bound to the action id, the body hash and the operator.
3. **Send:**
   * Immediately before sending, the ad is re-read. Sending is refused if any of these hold:
     * any field differs from the proposal's read, which would mean a concurrent edit in the Binance app;
     * the action has expired;
     * market data is older than `MARKET_DATA_MAX_AGE_SECONDS`;
     * a guardrail (§4) fails on the fresh data.
   * The body sent is byte-identical to the confirmed one (hash checked).
4. **Record:**
   * Re-read the ad and store the outcome: `SENT_OK`, `REJECTED` (with Binance's code) or `UNKNOWN`.
   * An unknown result (timeout, 5xx) is **never retried automatically**. The operator re-reads the ad and records what happened.
5. **Concurrency:**
   * State changes are row-locked, with transitions `PROPOSED → CONFIRMED → SENDING → (SENT_OK | REJECTED | UNKNOWN)` and `PROPOSED → EXPIRED | CANCELLED`.
   * A second confirm, a replay or a parallel send of the same action fails (tested).
6. **Audit log:** append-only (the migration 0004 `reject_history_change` trigger). It records every step: who, when, the body hash, Binance's response code, and the duration. Secrets, signatures and counterparty nicknames are never stored.

### 4. Guardrails (all configurable, tightened in tests)
* **Price band:** the new price must lie within `MERCHANT_MAX_PRICE_DEVIATION_BPS` of the current best price on the same side and payment method (default 150 bps), from fresh LIVE data. Without fresh LIVE data, nothing is sent.
* **Step size:** each change is at most `MERCHANT_MAX_PRICE_STEP_BPS` from the ad's current price (default 100 bps).
* **Caps:** at most `MERCHANT_DAILY_ACTION_CAP` sent actions per day (default 10, Africa/Kampala day), and a minimum interval per ad (default 60 s).
* **Dry run:** `MERCHANT_DRY_RUN` (default **true**) runs the full flow, logs the exact request it would send (without the signature), and sends nothing.
* **Kill switch:** a database flag the CLI sets in one command. When set, every send is refused immediately, including actions already confirmed. It needs no restart, and the default when it cannot be read is ON.
* **Feature flag:** `MERCHANT_ACTIONS_ENABLED` (default false). Startup fails if it is true together with mock data, with no MFA secret configured, or with `APP_ENV` other than `production` or `development`.

### 5. Credentials
* **A dedicated key**, separate from the Phase 07 read key: `BINANCE_MERCHANT_API_KEY` and `BINANCE_MERCHANT_API_SECRET` (`SecretStr`, never logged or returned).
* It must be IP-restricted to the operator host and hold only reading plus the permission the ad endpoints need.
* **The key check runs before every send.** It fails closed: withdrawals, internal transfer, universal transfer, margin, futures, options, spot and FIX trading must all be false. The one write flag is named only after a real key shows it (the merchant-ads record, §4).

### 6. Personal data
* Order follow-up reads return unmasked counterparty nicknames. These are never parsed into stored models. Order views show the order number, amounts, status and payment window only.
* Reminders stay local (CLI or the existing Telegram alert channel, ADR 0015). They never message counterparties.

### 7. Threats this ADR addresses (to be folded into THREAT_MODEL.md on acceptance)

| Threat | Mitigation |
|---|---|
| Leaked merchant key | IP restriction, minimal permissions, a key check before every send, the kill switch, rotation in the incident runbook |
| Wrong price published (bug, stale data, typo) | Price band, step limit, fresh-data check, dry run, re-read and compare after sending, one action per confirmation |
| Replay or double send | Single-use, hash-bound confirmations, row locks, state machine (tested) |
| Silent overwrite of an edit made in the Binance app | Fresh re-read and full-ad comparison before sending |
| Endpoint or enum drift (the Skill has no versioning promise) | Strict response validation, refusal on unknown enums, the live read check before each trial |
| Automation creep (loops that confirm themselves) | No API or scheduler path to `confirm`; MFA per action; a test that nothing outside the CLI calls `confirm` or `send` |
| Breach of Binance terms or local regulation | Acceptance conditions 3 and 5 |

### 8. Proposed AGENTS.md amendment (applied only on acceptance)
Replace the first bullet of §3 with:

> * No code that places, cancels or confirms trades, moves funds, releases escrow, or withdraws. No withdrawal or transfer permissions. Advertisements may be changed only as allowed by [ADR 0022](docs/decisions/0022-authorized-merchant-ad-management.md): from `services/api/app/providers/binance_merchant/` only, a price change on one fixed-price ad or an Online/Offline status change on one ad, each sent only after its own MFA-confirmed operator approval, never from the API process or a scheduler.

and add to the signed-request bullet:

> A second exception, ADR 0022: signed requests from `services/api/app/providers/binance_merchant/` only, to the read and write paths that ADR lists. The key must be dedicated, IP-restricted and free of withdrawal and transfer permissions, and it is checked before every send.

## Consequences (if accepted)
* For the first time the system can change something on an exchange. The blast radius is one module, two write paths, one field and one status flip, one action per human MFA confirmation, inside a price band.
* Each update resends the full ad, so a Binance-side schema change could make a "price only" update alter other fields. The before-and-after comparison detects this and the kill switch stops it. Until the live read check is repeated, sending stays off.
* Operator workload grows: each change needs a person. That is the intent, not a limitation to optimize away.
* An independent security review becomes a hard gate for the live trial. It may cost money, which needs separate approval.

## Acceptance requires (all, recorded in this ADR before Status changes)
1. The operator's explicit written approval of this ADR and of the §8 AGENTS.md text.
2. The operator owns a **verified Binance P2P merchant account** and accepts responsibility for actions sent through it.
3. Binance confirms in writing that the operator may use the `/sapi/v1/c2c/agent/ads/*` endpoints for their own account, and names the key permission needed.
4. Proposed ADR 0023 (operator MFA) is accepted.
5. A legal review of operating and automating a P2P merchant account in Uganda is complete.
6. Phase 07 reconciliation runs against real data (a read-only key exists and has synced), so the effect of each action can be checked.

## Revisit when
* Binance publishes these endpoints in its formal developer reference, or changes or withdraws them.
* The floating-price unit or the quantity semantics are verified (candidates for a further ADR).
* Phase 10 adds multi-user tenancy: per-tenant keys, confirmation and review.
