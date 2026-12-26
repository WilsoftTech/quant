# Phase 09 Implementation Report: Authorized Merchant Ad Management (mock-only)

| | |
|---|---|
| Date | 2026-12-26 |
| Branch | `phase/09-merchant-management`, based on `main` at `271395a` (Phase 09 groundwork) |
| Plan | [PHASE_09_PLAN.md](PHASE_09_PLAN.md), approved by the operator on 2026-12-26. Operator conditions: a **mock-only** build with no real ad changes, no real merchant credentials, no live mutation testing and no repricing loop |
| Decisions | [ADR 0022](../decisions/0022-authorized-merchant-ad-management.md) (actions, offline-first workflow, guardrails, gates; §10 as built), [ADR 0023](../decisions/0023-operator-confirmation-mfa.md) (passphrase + TOTP per action) |
| Interfaces | [BINANCE_C2C_MERCHANT_ADS.md](../api/BINANCE_C2C_MERCHANT_ADS.md) (P2P Skill, official Binance GitHub org). Not in Binance's formal developer reference. **No endpoint was called.** |
| New dependencies | None (`cryptography`, `httpx` and the standard library) |
| Migration | `0009_merchant_actions` (reversible). Applied to the local test database only. **Not applied to Neon** |
| Version | API `0.6.0`, phase `PHASE_09` |
| Live readiness | **Not claimed, and impossible through the supported CLI.** `LIVE_SEND_GATES_MET` is `False`, so `writes_allowed()` is false and the CLI builds a client that refuses every write before sending. (`MerchantSignedClient` itself takes `allow_writes`; a test asserts that no code passes it a constant.) Seven of the eight live-send gates are open (§7) |

## 1. Summary
The operator can propose and confirm changes to their own Binance P2P ads from a CLI. The whole flow is built and tested against a fake Binance account. No write can reach Binance through the CLI.

* **No unverified price is shown.** A price is changed only while the ad is offline. It is then read back and must equal the confirmed `Decimal` exactly. The guardrails are re-checked against fresh LIVE market data, and only then does the ad go online. A post-publish read takes it offline again on any mismatch. A failed check after the Offline leaves the ad offline. A failed check before it sends nothing, so the ad keeps its original price. A refused or uncertain Offline ends `REJECTED` or `UNKNOWN`, and the CLI tells the operator to check the Binance app. An uncertain write is never resent.
* **A person confirms each action.** Every confirmation needs the passphrase and a fresh TOTP code, and a reprice also needs the new price typed again. A code is single-use and confirms one action.
* **Closed and contained.**
  * Writes are limited to two paths and three typed methods, with no generic request.
  * The kill switch is on by default, and there are a daily cap and a minimum interval. Dry run is the default.
  * The database enforces the state machine, immutable proposals and an append-only audit log.
  * No API, scheduler, Telegram, AI or frontend code can import the merchant packages (tested).

## 2. Delivered

| # | Operator requirement | Where |
|---|---|---|
| 1 | Isolated Binance merchant client | `app/providers/binance_merchant/client.py` (`MerchantSignedClient`, `READ_PATHS` 3, `WRITE_PATHS` 2, `LIVE_SEND_GATES_MET = False`, `writes_allowed`), `provider.py` (`MerchantAds`: `list_ads`, `ad_detail`, `key_permissions`, `reprice_offline_ad`, `set_online`, `set_offline`) |
| 2 | Migration and auditable action state machine | `migrations/versions/0009_merchant_actions.py` (4 tables, CHECKs, 2 partial unique indexes, triggers); `app/domain/merchant_actions.py` (`ActionState`, `TRANSITIONS`, `ensure_transition`); `app/services/merchant/repository.py` |
| 3 | Single-operator CLI | `scripts/merchant.py`: `mfa enroll / rotate / reset`, `kill-switch status / on / off`, `key check`, `ads`, `propose reprice / offline`, `confirm`, `cancel`, `resolve`, `recover`, `actions`, `show` |
| 4 | Passphrase-protected TOTP | `app/domain/totp.py` (RFC 6238, standard library); `app/services/merchant/mfa.py` (scrypt n = 2^17 + Fernet, 12-character minimum, lockout after 5 failures in 15 minutes) |
| 5 | Offline-first price-update workflow | `app/services/merchant/workflow.py` (`MerchantWorkflow`, `_Run.reprice`, `failsafe`, `go_offline`, `recover`) |
| 6 | Guardrails, kill switch, daily caps, dry-run controls | `check_price` in `app/domain/merchant_actions.py` (band, undercut, step, precision, LIVE and fresh reference, payment method on the ad); `merchant_controls`; settings in `app/core/config.py` (`MERCHANT_*`, hard upper bounds, startup refusals) |
| 7 | Mocked safety and failure tests | 6 new test files, 311 tests (§4); a fake Binance account in `tests/merchant_helpers.py` that records every state the ad passes through |
| 8 | Docs | ADR 0022 §1, §3, §10; ADR 0023 "As built"; THREAT_MODEL threats 20–21; DATA_MODEL; SYSTEM_ARCHITECTURE §6g; README; merchant-ads record §5; `services/api/.env.example` |

## 3. How each safety requirement is met

| Requirement | Implementation | Tested by |
|---|---|---|
| Offline-first procedure | Offline → confirm Offline (up to 3 reads) → re-read and compare every field → reprice (body hash checked) → exact read-back → guardrails on fresh LIVE data → kill switch and expiry re-checked → Online → post-publish read | `test_merchant_workflow.py` timeline tests |
| Non-atomic workflow | Each step is its own state with its own row lock. A crash leaves an in-flight state, which `recover` closes after expiry without sending anything | `recover` tests; database-failure tests |
| Conflicting status enums | `advStatus` codes come only from `MERCHANT_STATUS_ONLINE_CODE` / `_OFFLINE_CODE` (set together, distinct). Unset, every status reads `UNKNOWN` and every action stops. `tradeType` must be the string `BUY`/`SELL` | domain, client and workflow tests |
| Never republish after a failed or uncertain verification | Any failed check after the Offline → `HELD_OFFLINE`. Any doubt after publishing → fail-safe Offline. `UNKNOWN` blocks a new reprice of the ad until resolved | failure-combination property, read-timeout sweep |
| Timeouts | A connect failure before sending is `NOT_SENT`; any other transport error or 5xx is `UNKNOWN`, after which the ad is read once and contained only if it is online at a price other than the original. A read timeout is a failed check | client classification tests; workflow sweep; uncertain-write tests |
| Concurrent edits | A fingerprint of every stable field, compared before the reprice and before publishing | `AD_CHANGED` tests |
| Partial responses | A missing field, an envelope without `success` or `data`, a non-dict body, a float price or a different `advNo` → refused or `UNKNOWN` | client and provider tests |
| Stale prices | The reference must be LIVE, from `binance`, for the same side and payment method, at most `MARKET_DATA_MAX_AGE_SECONDS` old and not in the future, re-read at publish | guardrail tests, hypothesis property, Postgres `STALE` test |
| Replay | TOTP step stored per operator and only increasing (trigger); confirm consumes the step and the state in one transaction; one in-flight reprice (unique index) | `ReplayError` tests in memory and on Postgres |
| Database failures | Every error is `MerchantStoreError`. The kill switch reads as on when the database fails. A failure after a publish was attempted triggers the fail-safe Offline (`emergency_offline_without_store`) | `InMemoryStore.fail_transition_to` / `fail_events`; broken-database test |
| No automatic retry of an uncertain write | No write is sent twice in a run; `UNKNOWN` ends the run | timeline assertions |
| Emergency offline containment | Permitted, with the passphrase and a code. It sets the kill switch first. It is not blocked by the kill switch, cap, interval, an open reprice or a failed key check (recorded). A refused or unconfirmed Offline is `REJECTED` / `UNKNOWN`, not retried, and the CLI points to the Binance app | `propose_offline` tests; Postgres kill-switch test |
| No API, scheduler, Telegram, AI or frontend path | AST import scan of `app/` and `scripts/`; source scan of `apps/web`; GET-only routes; no loop, scheduler or listener code in the merchant packages; write methods called only from `workflow.py` | `test_merchant_safety.py`, `test_safety.py` |
| Forbidden actions | No code for `ads/post`, complaints, uploads, order actions, capital, transfers, margin or spot orders; no Closed status; the three trading/withdrawal/payment flags still abort startup | `test_merchant_safety.py` |

**Phase 03A and Phase 07 are untouched.** The merchant code imports no profitability, opportunity or ledger code (tested), and no existing gate, ledger invariant or test was changed. `test_safety.py` gained only the new package and the TOTP module as named exceptions to its signing and POST scans.

## 4. Tests added
311 backend tests more than Phase 08's last state (768 → 1079), in 6 new files plus `tests/merchant_helpers.py`, and updates to 3 existing files. Frontend: 144, unchanged.

| File | Tests | Covers |
|---|---|---|
| `test_merchant_workflow.py` | 132 | proposal checks; MFA, lockout, replay and retyped price; each step's failure; fail-safe; emergency offline; kill switch mid-run; caps; dry run; `recover` and `resolve`; database failures; a parametrized failure-combination property and a read-timeout sweep that assert the ad is **never online at a price other than the original or the confirmed one**; storage-widened prices |
| `test_merchant_domain.py` | 59 | price parsing, guardrails on both sides of every bound for both ad sides (with a hypothesis property), body building, state machine, key check, TOTP (RFC 4226 and RFC 6238 vectors), vault and lockout; migration, model and domain state lists equal |
| `test_merchant_client.py` | 40 | the write gate, signing and query order, allow-lists, no redirects, write classification, envelope parsing, exact Decimal JSON |
| `test_merchant_safety.py` | 40 | the negative tests of §3: forbidden endpoints, vocabulary, imports, callers, routes, frontend, loops, settings refusals, masked secrets |
| `test_merchant_cli.py` | 14 | parser, unknown commands (`withdraw`, `transfer`, `order release`, `ads post`), refusal when off or as root, the operator warning on any unclean outcome, no writing client even with every live setting acknowledged |
| `test_merchant_database.py` | 26 | kill switch default and fail-closed read; operator trigger; KDF floor; unique indexes; single-use confirm; transition and immutability triggers; append-only events; daily-cap counting; full reprice, dry run, stale reference and kill switch over Postgres |

### Review findings fixed before merge (CodeRabbit, PR #9)
All 17 findings were accepted and fixed, each with a test where it is code:
* **Workflow:** an uncertain Offline or reprice is now read once, and contained only if the ad is online at a price other than the original. The fail-safe Offline is sent at most once, even if recording it fails. The ad counts as exposed until `PUBLISHED` is stored. Kill switch and expiry are re-checked right before the reprice on both paths. The key is checked before the reprice and Online writes, and containment runs the check without being blocked by it.
* **MFA:** the lockout is a true sliding window (the last five failure times) computed on the locked row, and a lockout is re-checked when a step is consumed. The trigger refuses clearing an accepted step. Only ASCII digits are accepted as a code. The CLI takes the time after the prompts.
* **Tests:** the migration's kill-switch default is checked before any fixture touches it, and the CLI refusal test no longer depends on the UID.
* **Docs:** the limits of the offline guarantee and of the dry run are stated (ADR 0022 §3, §5), as are the CLI boundary of the write gate and the README setup. Threats 20–21 now sit inside the threat table.

### Defects found by the database tests and fixed
1. **Every reprice aborted on Postgres.** `NUMERIC(38,18)` returns `3710.00` as `3710.000000000000000000`, so the rebuilt body's hash no longer matched. The failure was safe, since nothing was sent. Execution now uses the price exactly as proposed, taken from the stored request body and cross-checked against the numeric column (ADR 0022 §10). The in-memory test store now widens prices and round-trips JSON as Postgres does, so the unit tests would have caught it.
2. **Any integrity error was reported as "another reprice is open".** Only a unique violation is now a conflict, and a CHECK violation is a store error.
3. **The model lacked the two partial unique indexes**, so `alembic check` reported drift. They are declared now.

## 5. Verification (real results, 2026-12-26, Windows)

| Command | Result |
|---|---|
| `uv run ruff format --check .` | 202 files already formatted |
| `uv run ruff check .` | All checks passed |
| `uv run mypy` | Success: no issues found in 201 source files |
| `uv run pytest` with `TEST_DATABASE_URL` (local `wilsoft_quant_test`) | **1079 passed**, 5 deselected (`live` marker): every database test ran |
| `alembic downgrade 0008_ai_intelligence`, `upgrade head`, `current`, `check` (test database) | All ran; `0009_merchant_actions (head)`; "No new upgrade operations detected" |
| `pnpm typecheck` | pass |
| `pnpm lint` | pass |
| `pnpm test` | **144 passed** (15 files) in two of three full runs. One run had 1 failure in `tests/analytics.test.tsx`, which passes alone and in the other runs. That is an intermittent failure under load; this phase changes no frontend file |
| `pnpm build` | success |
| `pnpm audit --prod` | No known vulnerabilities found |

Not run, by the operator's conditions: any request to a Binance merchant endpoint, and any key creation.

## 6. Residual risks
* **The P2P Skill is the only source.** Paths, fields and semantics may change without notice. Mitigations: strict parsing, refusal of unknown values, and the read check before any trial.
* **Body signing is UNKNOWN.** The build signs the query string only. If Binance also signs the JSON body, writes would be rejected. That fails closed, but the question must be settled at gate 4.
* **The operator host is a single point of trust** (ADR 0023). A thief with the host, the passphrase and the authenticator could act within the guardrails and caps.
* **The market moves after publishing.** By design, nothing reprices automatically.

## 7. Unmet prerequisites for any live operation
Real writes need **all** of the following, then a reviewed change that sets `LIVE_SEND_GATES_MET = True`, then explicit operator approval:

| # | Prerequisite | ADR 0022 §9 gate | State |
|---|---|---|---|
| 1 | A verified Binance P2P merchant account owned by the operator | 2 | Open |
| 2 | Binance confirms in writing that the operator may use `/sapi/v1/c2c/agent/ads/*` for their own account, and names the key permission (`MERCHANT_KEY_WRITE_PERMISSION`) | 3 | Open |
| 3 | A read-only check against the operator's own ads settles: the Online/Offline `advStatus` codes, the `tradeType` encoding, price precision, the full `ads/update` payload shape, and whether the JSON body is signed. Then the merchant-ads record §5 is updated | 4 | Open |
| 4 | Legal review of operating and automating a P2P merchant account in Uganda | 5 | Open |
| 5 | Phase 07 reconciliation running on real data (no Binance key or statement samples exist yet) | 6 | Open |
| 6 | Independent security review, with findings resolved or accepted in writing (its cost needs separate approval) | 7 | Open |
| 7 | A dry-run period against the real account with no unexplained outcome, recorded here | 8 | Open |
| 8 | Migration `0009` applied to Neon (needs operator approval), and an operator enrolled there | — | Open |
| 9 | A dedicated, IP-restricted merchant key, created by the operator, passing `key check` | — | Open |
| 10 | The operator-alert path: today a CRITICAL log, a non-zero exit and an automatic kill switch on `FAILSAFE_FAILED`. The Telegram alert of ADR 0022 §3.5 is not wired | — | Not built |
| 11 | Order follow-up reads (`orderMatch/listOrders`, `getUserOrderDetail`) and the behaviour of in-flight orders when an ad goes offline (UNKNOWN) | — | Not built / UNKNOWN |
| 12 | A rotation runbook for the merchant key and the MFA secret, and host hardening (key-only SSH) | — | Open |

Gate 1 (operator approval of Phase 09 and ADR 0022) is met.

## 8. Not changed
* The API stays GET-only, and the frontend has no merchant view.
* `LIVE_TRADING_ENABLED`, `WITHDRAWALS_ENABLED` and `PAYMENT_AUTOMATION_ENABLED` still abort startup.
* The Phase 03A profitability gate and the Phase 07 ledger invariants are as they were.
