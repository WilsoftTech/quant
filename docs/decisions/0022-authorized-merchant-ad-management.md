# ADR 0022: Authorized merchant ad management, narrowly superseding the ad-change prohibition

**Date:** 2026-12-26 · **Status:** Accepted (operator approval of Phase 09, 2026-12-26). **Live sending stays blocked** until every gate in §9 is recorded here.

## Context
Phase 09 ([plan](../phases/PHASE_09_PLAN.md)) supports the operator's own verified Binance P2P merchant account: adjusting their ads to the market, with every change confirmed by a person. Two rules blocked it:
* AGENTS.md §3 forbade "code that … changes advertisements".
* [ADR 0018](0018-signed-read-only-account-history-and-ledger.md) allows signed requests only as **GET**s to two paths, from one module.

What Binance documents ([BINANCE_C2C_MERCHANT_ADS.md](../api/BINANCE_C2C_MERCHANT_ADS.md)):
* The formal developer reference has **no** ad-management endpoint.
* The official P2P Skill documents signed `POST /sapi/v1/c2c/agent/ads/{update, updateStatus, post}` and reads of the caller's own ads and orders. Updates need "merchant permission". The key permission is unnamed. The Skill requires an operation summary and explicit user confirmation before every write ("Never auto-execute").
* Several semantics are conflicting or UNKNOWN: the value of Offline, the `tradeType` encoding, the unit of the floating ratio, and the meaning of a quantity change. Terms of use are not stated.
* `ads/update` must resend the **whole** ad: read it, merge the change, send it all.

The risk is new in kind. Every earlier phase could at worst show a wrong number. This one could publish a wrong price on a live ad that others trade against with real money.

**The operator's requirement (2026-12-26): there must be no risk of publishing a wrong price on a live ad.** No software can promise zero risk while it writes to an exchange, so this ADR is built around one structural rule: **the system never changes the price of an ad that is online.** A new price becomes visible to counterparties only after the system has read it back from Binance, compared it exactly with what the operator confirmed, and re-checked it against fresh market data. Every remaining risk is listed in §7 with its mitigation.

## Decision

### 1. Exactly which actions
**Writes**, the only ones the module can send:

| Action | Endpoint | Limits |
|---|---|---|
| **Reprice** one ad | `POST /sapi/v1/c2c/agent/ads/update` | Only `price` on a fixed-price ad (`priceType=1`). Every other field is copied unchanged from a read taken immediately before. **Refused unless that read shows the ad Offline.** |
| **Go online** with one ad | `POST /sapi/v1/c2c/agent/ads/updateStatus` | Exactly one `advNo`, status Online. Only after the publish checks in §3.4 pass on a fresh read. |
| **Go offline** with one ad | `POST /sapi/v1/c2c/agent/ads/updateStatus` | Exactly one `advNo`, status Offline. A protective action: allowed with a confirmation, and automatically as the fail-safe in §3.5. |

The status values are numbers whose meaning is conflicting in the documentation. They are taken only from the live read check (§9, gate 4), never from the Skill text.

**Reads:** `ads/listWithPagination`, `ads/getDetailByNo`, `orderMatch/listOrders`, `orderMatch/getUserOrderDetail`, and the existing `account/apiRestrictions` key check. The Phase 09 build implements only the ad reads and the key check; the order reads are not built (§10).

**Excluded, with no code:**
* `ads/post` (new ads);
* the Closed status;
* any price change on an online ad;
* floating prices, until the unit of `priceFloatingRatio` is verified, and quantity changes, until their semantics are verified. Each needs a further ADR;
* counterparty-filter, payment-method, remark and auto-reply edits;
* complaint writes and evidence uploads;
* anything that places, cancels, pays or releases an order, transfers, or withdraws. Those stay forbidden in every phase.

### 2. A separate, closed module
* A `MerchantActionClient` lives in its own package, `app/providers/binance_merchant/`. It is not part of `MarketDataProvider` or `AccountHistoryProvider`.
* **Allow-list by construction:** two sets, `MERCHANT_READ_PATHS` and `MERCHANT_WRITE_PATHS`.
  * The client has one typed method per action, `reprice_offline_ad`, `set_online` and `set_offline`, and no generic request method.
  * Each method builds its own body and refuses any extra field.
  * Redirects are never followed.
* **Safety tests:**
  * Only this package may send a non-GET signed request.
  * Market-data, ledger and AI packages still cannot write. The existing no-POST and no-signing tests keep passing, with this package as their only new exception.
  * No code path exists for the excluded endpoints. A test checks the source for their paths.
  * `LIVE_TRADING_ENABLED`, `WITHDRAWALS_ENABLED` and `PAYMENT_AUTOMATION_ENABLED` still abort startup.
* **The API process never loads the module** (as in ADR 0018). Sending runs only from the operator CLI on the private host (ADR 0017's control surface; authentication in [ADR 0023](0023-operator-confirmation-mfa.md)). The web UI may show proposals and the audit log, read-only.

### 3. Reprice workflow: offline → reprice → verify → publish
A price change is **one proposal** with three sends, in this order. A failed check **after the ad was taken offline** stops the flow with the ad offline, which is the safe state. Before that, a failed check sends nothing, so the ad stays as it was (online at its original price). A refused or uncertain Offline, and a failed fail-safe, cannot establish that the ad is offline: those outcomes (`REJECTED`, `UNKNOWN`, `FAILSAFE_FAILED`) tell the operator to check the ad in the Binance app.

1. **Propose.**
   * Inputs: one ad, the new price as an exact `Decimal` string, and the market evidence (a Phase 03 snapshot id). A float or an exponent is refused at parse time.
   * Stored: the fresh ad read, the exact reprice body, its SHA-256, the guardrail results and a validity window (default 120 s, at most 300 s).
   * The CLI prints a plain summary: the current price, the new price, the change in bps, the best market price on the same side and payment method, and its age.
2. **Confirm** (ADR 0023).
   * The operator confirms that single proposal by id, with passphrase and TOTP, and **retypes the new price**.
   * The retyped price must equal the proposed `Decimal` exactly, which catches a mistyped or misread figure.
   * A confirmation is single-use and bound to the proposal id, the body hash and the operator. There is no batch confirmation.
3. **Take the ad offline and reprice it.**
   * If the fresh read shows the ad online, the system sends Offline first, then re-reads until Offline is confirmed (at most 3 reads, 1 s apart). If Offline is never confirmed, it stops without repricing.
   * It then re-reads the ad again. Sending is refused if any of these hold:
     * any field except status differs from the proposal's read (a concurrent edit in the Binance app);
     * the proposal has expired;
     * the kill switch is set.
   * The reprice body is the confirmed one, byte for byte (hash checked).
4. **Verify, then publish.**
   * The system re-reads the ad. Going online is allowed only if **all** of these hold on that read and on fresh market data:
     * the status is Offline;
     * `price` equals the confirmed `Decimal` exactly. A price rounded or altered by Binance fails.
     * every other field equals the proposal's read;
     * the price passes every guardrail in §4, re-evaluated now against LIVE data no older than `MARKET_DATA_MAX_AGE_SECONDS`;
     * the proposal is still within its validity window, and the kill switch is clear.
   * If any check fails, the ad **stays offline**, the outcome is `HELD_OFFLINE` with the reason, and the operator decides what to do next. There is no automatic retry.
5. **Post-publish check and fail-safe.**
   * After Online is sent, the system re-reads the ad.
   * If the price differs from the confirmed price, or the status is not Online, or the read fails, it **immediately sends Offline** (the only write the system sends without a fresh confirmation; it is covered by the original one).
   * It then records `FAILSAFE_OFFLINE` and raises an operator alert: a CRITICAL log line and a non-zero CLI exit. If the Offline itself cannot be confirmed, the outcome is `FAILSAFE_FAILED`, the kill switch is set automatically, and the CLI tells the operator to take the ad offline in the Binance app. A Telegram alert is not wired yet (§10).
6. **Unknown results.** A timeout or 5xx on any write is `UNKNOWN`. The system then re-reads the ad:
   * If the read shows it online at an unconfirmed price, it sends Offline.
   * In every other case it stops.
   * It never resends an unknown write automatically.
7. **Concurrency.**
   * States: `PROPOSED → CONFIRMED → TAKING_OFFLINE → REPRICING → VERIFYING → PUBLISHING → (PUBLISHED | HELD_OFFLINE | FAILSAFE_OFFLINE | REJECTED | UNKNOWN)`, plus `PROPOSED → EXPIRED | CANCELLED`. The states as built are listed in §10.
   * Each transition takes a row lock. One proposal may be open per ad, and one reprice may be in flight at a time (there is one operator).
   * A second confirm, a replay or a parallel send fails (tested).
8. **Audit log.** Append-only (the migration 0004 `reject_history_change` trigger). It records every step and every read used for a decision:
   * who acted, and when;
   * the body hash and the price before and after;
   * Binance's response code and the duration.

   Secrets, signatures and counterparty nicknames are never stored.

The Go-offline action alone (without a reprice) needs a confirmation but no price checks.

### 4. Price guardrails (checked at propose and again before publishing)
All prices are `Decimal`, computed in `financial_context()`. bps are measured against the reference price.
* **Fresh LIVE reference:** the best competing price on the same side, asset, fiat and payment method, from a LIVE snapshot no older than `MARKET_DATA_MAX_AGE_SECONDS`. Without one, the proposal is refused. MOCK or PAPER data is never a reference, and its absence is never filled in.
* **Band:** the price must lie within `MERCHANT_MAX_PRICE_DEVIATION_BPS` of the reference (default 150, at most 500).
* **Losing side:** a price that is better for counterparties than the reference is allowed by at most `MERCHANT_MAX_UNDERCUT_BPS` (default 25, at most 100). Better for counterparties means lower on an ad where the operator sells USDT, higher where the operator buys.
* **Step:** the price may move at most `MERCHANT_MAX_PRICE_STEP_BPS` from the ad's current price (default 100, at most 300).
* **Precision:** the price may not carry more decimal places than the ad's current price as read from Binance. Nothing is rounded silently.
* **Sanity:** the price must be positive and finite.
* **Caps:** at most `MERCHANT_DAILY_ACTION_CAP` published reprices per Africa/Kampala day (default 10, at most 50), and a minimum interval per ad (default 60 s).

Tests cover each bound on both sides, for both ad directions, with fresh, stale and missing data. Randomized property tests check that no price outside the band can reach the publish step.

### 5. Switches and modes
* **Feature flag:** `MERCHANT_ACTIONS_ENABLED` (default false). Startup refuses it together with mock data, without an enrolled operator (ADR 0023), or with `APP_ENV=test`.
* **Dry run:** `MERCHANT_DRY_RUN` (default **true**) runs every pre-send check against real reads (key check, caps, a fresh read of the ad, the body hash and the guardrails), records the writes it would send, and stops at `DRY_RUN_DONE`. It sends nothing, so the Offline step, the price read-back, the publish-time guardrail re-check and the post-publish check **do not run** in a dry run. The gate 8 dry-run period is evidence for the pre-send checks only; the later steps are covered by the mocked tests and need the supervised trial.
* **Live gates:** `MERCHANT_LIVE_SEND_ACKNOWLEDGED` must also be true for any real write. The CLI refuses it unless §9 records every gate as met.
* **Kill switch:** a database flag, set with one CLI command. It needs no restart.
  * When set, every write except Offline is refused, including writes for proposals already confirmed.
  * If the flag cannot be read, it counts as set.

### 6. Credentials and personal data
* **Credentials:**
  * A dedicated key, separate from the Phase 07 read key: `BINANCE_MERCHANT_API_KEY` and `BINANCE_MERCHANT_API_SECRET` (`SecretStr`, never logged or returned).
  * It is IP-restricted to the operator host and holds only reading plus the permission the ad endpoints need.
  * The key check runs before every write. It fails closed: withdrawals, internal transfer, universal transfer, margin, futures, options, spot and FIX trading must all be false. The one write flag is named only after a real key shows it.
* **Personal data:**
  * Order reads return unmasked counterparty nicknames. These are never parsed into stored models. Order views show the order number, amounts, status and payment window only.
  * Reminders stay local (CLI or the Phase 05 Telegram channel). They never message counterparties.

### 7. Threats and residual risks (folded into THREAT_MODEL.md)

| Threat | Mitigation | Residual |
|---|---|---|
| Wrong price typed or computed | Exact `Decimal` parse, retyped confirmation, band, losing-side limit, step limit, precision rule | An in-band price the operator truly intends but regrets |
| Binance stores a different price than sent (rounding, schema drift) | Exact read-back comparison **before** going online; post-publish check with automatic Offline | None visible to counterparties: the ad is offline while it is wrong |
| Stale or missing market data | LIVE-only reference, maximum age, re-checked at publish | — |
| Market moves after publishing | Not automated: a fixed-price ad is static by design. Anomaly alerts (Phase 08) and the Offline action. | **Accepted:** the ad's price goes stale as the market moves. No repricing loop will ever exist. |
| Concurrent edit in the Binance app | Full-ad comparison before repricing and before publishing | — |
| Replay or double send | Single-use, hash-bound confirmations, row locks, state machine (tested) | — |
| An order opened just before the ad goes offline | **UNKNOWN** whether Offline affects in-flight orders. Checked during the dry-run and supervised trial. | Open until observed |
| Leaked merchant key | IP restriction, minimal permissions, key check before each write, kill switch, the rotation runbook | A thief on the allowed IP. See ADR 0023 on host compromise. |
| Endpoint or enum drift (no versioning promise) | Strict validation, refusal on unknown values, the live read check before the trial | — |
| Automation creep | No API, scheduler or AI path to `confirm` or any write; MFA per proposal; tests that nothing outside the CLI calls them | — |
| Breach of Binance terms or local regulation | Gates 2 and 5 | — |

### 8. AGENTS.md
The operator approved Phase 09 on 2026-12-26, and AGENTS.md §3 now carries the exception in this ADR's terms.

## Consequences
* For the first time the system can change something on an exchange. The blast radius is one module and two write paths: the price of an **offline** ad, and the status of one ad. Each change needs a human confirmation with MFA and stays inside a price band.
* Each reprice takes the ad offline for a few seconds, so the ad is absent from the market during that time. This is the cost of never showing an unverified price.
* Operator workload grows: each change needs a person. That is the intent, not a limitation to optimize away.
* The code can be built and tested against mocked HTTP now. Real writes wait for §9.

## 9. Live-send gates (all must be recorded here before `MERCHANT_LIVE_SEND_ACKNOWLEDGED` is honoured)

| # | Gate | State |
|---|---|---|
| 1 | Operator approval of Phase 09 and of this ADR | **Met** 2026-12-26 |
| 2 | A verified Binance P2P merchant account owned by the operator, who accepts responsibility for actions sent through it | Open |
| 3 | Binance confirms in writing that the operator may use `/sapi/v1/c2c/agent/ads/*` for their own account, and names the key permission | Open |
| 4 | A read-only check against the operator's own ads has settled the status values, the `tradeType` encoding, price precision and the update payload shape (merchant-ads record §5) | Open |
| 5 | A legal review of operating and automating a P2P merchant account in Uganda | Open |
| 6 | Phase 07 reconciliation runs on real data | Open |
| 7 | An independent security review, with findings resolved or accepted in writing (a cost needs separate approval) | Open |
| 8 | A dry-run period with no unexplained outcome, recorded in the Phase 09 report | Open |

## Revisit when
* Binance publishes these endpoints in its formal developer reference, or changes or withdraws them.
* The floating-price unit or the quantity semantics are verified (candidates for a further ADR).
* Phase 10 adds multi-user tenancy: per-tenant keys, confirmation and review.

## 10. As built in Phase 09 (mock-only, 2026-12-26)
The Phase 09 build follows §1–§9 with the refinements below. Nothing here relaxes a rule above. Report: [PHASE_09_IMPLEMENTATION_REPORT.md](../phases/PHASE_09_IMPLEMENTATION_REPORT.md).

* **The live gate is in code.** `LIVE_SEND_GATES_MET` in `app/providers/binance_merchant/client.py` is `False`. `writes_allowed()` needs it, `MERCHANT_LIVE_SEND_ACKNOWLEDGED=true` and `MERCHANT_DRY_RUN=false`; nothing else can create a client that sends a write. Flipping the constant is a reviewed code change, made only after every gate in §9 is recorded as met.
* **States as built** (frozen in migration `0009_merchant_actions`, enforced by a trigger):
  * In flight: `CONFIRMED`, `TAKING_OFFLINE`, `REPRICING`, `VERIFYING`, `PUBLISHING`, `CHECKING` (post-publish read), `FAILSAFE` (Offline being sent).
  * Final: `PUBLISHED`, `REPRICED_OFFLINE` (a reprice of an ad that was already offline, left offline), `OFFLINE_DONE`, `DRY_RUN_DONE`, `HELD_OFFLINE`, `ABORTED` (a pre-send check failed and nothing was sent), `REJECTED`, `EXPIRED`, `CANCELLED`.
  * Needing the operator: `UNKNOWN`, `FAILSAFE_OFFLINE` and `FAILSAFE_FAILED` stay open until `resolve` records a note (state `RESOLVED`). They block a new reprice of the same ad.
  * A run that dies mid-flight (process killed, database lost) is closed with `recover`, after the validity window: `CONFIRMED → ABORTED` (nothing was sent), `FAILSAFE → FAILSAFE_FAILED`, any other in-flight state `→ UNKNOWN`. `recover` never sends anything.
* **Emergency offline** (`propose offline` + `confirm`) needs the passphrase and a TOTP code, like every action. It sets the kill switch **before** it is stored, so a reprice running at the same time stops at its next check instead of publishing. It is not blocked by the kill switch, the daily cap, the minimum interval or an open reprice, and it is exempt from both unique indexes. If its Offline is refused (`REJECTED`) or cannot be confirmed (`UNKNOWN`), nothing is retried and the operator must use the Binance app. The Binance app stays the first emergency path.
* **Kill switch.** It starts **on** (the migration inserts it set). Setting it needs no authentication; clearing it needs the passphrase and a TOTP code. A failed read counts as on.
* **Enrolled operator.** Settings cannot read the database, so the enrolled operator (ADR 0023) is checked at every proposal confirmation rather than at startup. Without one, nothing can be confirmed.
* **Stored prices.** The database returns `NUMERIC(38,18)` values at scale 18. Execution therefore uses the price exactly as proposed, taken from the stored request body, and refuses (`ABORTED`, `STORED_PRICE_MISMATCH`) if it differs from the numeric column. This keeps the body hash and the precision rule exact.
* **Strict parsing of ads.** `tradeType` must be the string `BUY` or `SELL` (an integer encoding is refused until gate 4 settles it), `advStatus` and `priceType` must be integers, and a price must be a string, never a JSON float. Status codes are read only from `MERCHANT_STATUS_ONLINE_CODE` and `MERCHANT_STATUS_OFFLINE_CODE`; while they are unset every status reads `UNKNOWN` and no action runs.
* **Signing.** The query string is signed in insertion order with HMAC-SHA256 (P2P Skill `authentication.md`); business fields go in a JSON body. **Whether Binance includes the JSON body in the signature is UNKNOWN**: it is part of gate 4.
* **Key check at each write.** The key is checked before the first write, again right before the reprice write and right before the Online write; a failure there sends nothing more (`ABORTED` or `HELD_OFFLINE`, `KEY_UNSAFE`). Containment Offlines (emergency and fail-safe) also run the check, but a failure is recorded (`KEY_CHECK_FAILED`) and never blocks them.
* **Uncertain writes** (§3.6). After an `UNKNOWN` Offline or reprice, the ad is read once. Only if it shows **online at a price other than the original** is the one fail-safe Offline sent; otherwise the outcome is `UNKNOWN`. The uncertain write itself is never resent. The fail-safe Offline is sent at most once per run, even if recording it fails.
* **Stop checks on both paths.** The kill switch and the validity window are checked again right before the reprice write, also for an ad that was already offline.
* **Published only when stored.** The run treats the ad as possibly exposed until `PUBLISHED` is stored; if storing fails, it sends the protective Offline.
* **Not built:** the order reads of §1, order follow-up reminders, and the Telegram alert of §3.5. Each is listed as an unmet prerequisite in the report.

