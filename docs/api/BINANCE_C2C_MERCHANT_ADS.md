# Binance C2C merchant ad management and order follow-up (signed SAPI): documentation record

| | |
|---|---|
| Read on | 2026-12-26 |
| For | Phase 09 ([plan](../phases/PHASE_09_PLAN.md), [ADR 0022](../decisions/0022-authorized-merchant-ad-management.md)) |
| Used by | Phase 09 operator CLI (`scripts/merchant.py`) through `app/providers/binance_merchant/`: the reads `ads/listWithPagination`, `ads/getDetailByNo` and `account/apiRestrictions` (signed), and the writes `ads/update` and `ads/updateStatus`. Writes cannot be sent in this build (`LIVE_SEND_GATES_MET = False`, ADR 0022 §10). The order and excluded endpoints have no code. |
| Live status | **Not tested.** No merchant account or merchant key exists, and no request has been sent to any endpoint in this record. |

This record answers prerequisite 3 of the Phase 09 plan: whether documented ad-management endpoints exist. **They are documented, but only in Binance's P2P Skill, not in the formal Binance developer API reference.** Whether Binance's terms permit this use is still **UNKNOWN** (§6).

## 1. Sources

| Source | URL | What it gives |
|---|---|---|
| Binance developer docs, C2C section (Introduction, Quick Start, REST API, Change Log) | https://developers.binance.com/docs/c2c/Introduction, https://developers.binance.com/docs/c2c/change-log | **One endpoint only:** `GET /sapi/v1/c2c/orderMatch/listUserOrderHistory`. No ad, merchant or open-order endpoint. The newest change-log entry (dated 2025-12-26) is the percent-encode-before-signing notice. No endpoint has been added since 2021-08-05. |
| Binance P2P Skill page | https://www.binance.com/en/skills/detail/binance/p2p | `SKILL.md`: public endpoints, signed "Phase 2" order history, and "Phase 3" ad management, with confirmation rules. |
| P2P Skill source, official `binance` GitHub org, MIT, "Copyright (c) 2026 Binance" | https://github.com/binance/binance-skills-hub/tree/main/skills/binance/p2p | `references/agent-sapi-api.md` (full parameter reference), `CHANGELOG.md` (latest 1.1.0, 2026-04-20). |

The developer docs' C2C REST index page renders client-side and returned no content to the fetcher. The endpoint list above therefore rests on the section sidebar and the Introduction page ("Use these endpoints to query your C2C (P2P) trade history …").

**Status of the Skill as a source.** [ADR 0004](../decisions/0004-binance-p2p-integration-surface.md) accepted the Skill as an official integration surface for **public reads**, because Binance documents it by name in its own GitHub organization. The Skill carries no versioning promise, SLA, rate limit or terms of use, and it does not call itself an official API. ADR 0022 does **not** treat it as enough for **writes** on its own: real writes wait for Binance's written confirmation (ADR 0022 §9, gate 3).

## 2. Endpoints the Skill documents (base `https://api.binance.com`)
Every endpoint here needs `X-MBX-APIKEY` plus an HMAC-SHA256 `signature` over the query with `timestamp` (the same scheme as [BINANCE_C2C_ORDER_HISTORY.md §4](BINANCE_C2C_ORDER_HISTORY.md)). The Skill says not to sort the parameters for SAPI. It publishes no weights.

### 2.1 Reads relevant to Phase 09

| Method and path | Purpose | Notes |
|---|---|---|
| `POST /sapi/v1/c2c/agent/ads/listWithPagination` | The caller's own ads | `page` (default 1), `rows` (default 20, no maximum stated). Returns ad detail objects (§3). |
| `POST /sapi/v1/c2c/agent/ads/getDetailByNo?advNo=` | One of the caller's own ads | Another user's ad returns error `-1002`. |
| `POST /sapi/v1/c2c/agent/ads/getReferencePrice` | Reference price | Parameters not recorded here; not needed yet. |
| `POST /sapi/v1/c2c/agent/orderMatch/listOrders` | The caller's orders, with filters | `advNo`, `asset`, `orderStatus`, `orderStatusList`, `tradeType`, `payType`, `startDate`/`endDate` (ms), `page`, `rows` (default 20, **max 20**). |
| `POST /sapi/v1/c2c/agent/orderMatch/getUserOrderDetail` | One order | `orderNumber`. The response contains **unmasked** `buyerNickname` and `sellerNickname`. |
| `GET /sapi/v1/c2c/agent/merchant/getAdDetails?merchantNo=` | A merchant profile and its buy and sell lists | Feasibility §3 already records it as `REQUIRES_AUTHENTICATION`. |

### 2.2 Writes

| Method and path | Effect | Merchant permission | In ADR 0022 |
|---|---|---|---|
| `POST /sapi/v1/c2c/agent/ads/update` | Changes an existing ad | "Requires merchant permission." | **Allowed: `price` only, and only while the ad is Offline** |
| `POST /sapi/v1/c2c/agent/ads/updateStatus` | Sets several ads to Online, Offline or Closed | Not stated | **Allowed: one ad per call, Online (after the read-back checks) or Offline** |
| `POST /sapi/v1/c2c/agent/ads/post` | Publishes a new ad | "Requires merchant permission." | Excluded |
| `POST /sapi/v1/c2c/agent/complaint/submit-evidence` | Submits appeal evidence | Not stated | Excluded |
| `POST /sapi/v1/c2c/agent/complaint/cancel-complaint` | Cancels an appeal; irreversible | Not stated | Excluded |
| `GET /sapi/v1/c2c/agent/file-upload/get-s3-presigned-url` | Upload URL for evidence | Not stated | Excluded |

The Skill also lists complaint reads, currency lists and trade-method lists. Phase 09 does not need them.

**Not documented anywhere:** placing, cancelling or confirming orders, marking an order paid, and releasing crypto. The Skill states it "does NOT support automated order placement". These actions stay forbidden in every case (AGENTS.md §3).

## 3. Ad fields (`agent-sapi-api.md`)

| Field | Documented meaning | Unit |
|---|---|---|
| `advNo` | Ad number | — |
| `tradeType` | "0=BUY, 1=SELL" in places, `BUY`/`SELL` strings elsewhere | Advertiser's side (feasibility §4) |
| `asset`, `fiatUnit` | Crypto and fiat | — |
| `advStatus` | Reference: 1 Online, 3 Offline, 4 Closed. `SKILL.md`: 2 Offline | **Conflicting** (§5) |
| `priceType` | 1 Fixed, 2 Floating | — |
| `price` | Fixed price, required when `priceType=1` | Not stated (assumed fiat per asset) |
| `priceFloatingRatio` | Floating ratio, required when `priceType=2` | Not stated (percent or fraction?) |
| `initAmount` | "Total crypto amount" | Asset |
| `surplusAmount`, `tradableQuantity` | Remaining and tradable amounts | Implied asset (feasibility §14) |
| `minSingleTransAmount`, `maxSingleTransAmount` | Minimum and maximum fiat per order | Fiat |
| `payTimeLimit` | Payment window | Minutes |
| `tradeMethods` | `payId` (sell), `payType`, `identifier` (buy) | — |
| `buyerKycLimit`, `buyerRegDaysLimit`, `buyerBtcPositionLimit`, `takerAdditionalKycRequired`, `launchCountry` | Counterparty filters | — |
| `remarks`, `autoReplyMsg` | Free text, up to 1,000 characters | — |
| `commissionRate`, `createTime` | Fee rate, creation time | Not stated, ms |

**`ads/update` checks the whole ad.** The reference warns that sending only `advNo` and one changed field fails with `-9000`. Its recommended flow is to read `getDetailByNo`, merge the change and send the full object. Each update therefore resends every field. The change could silently overwrite a concurrent edit made in the Binance app. ADR 0022 §3 covers this: the ad is compared field by field before repricing and before publishing.

Responses use the `CommonRet` envelope. `ads/update` returns a boolean. `ads/updateStatus` returns `status` and a `failList` (`advNo`, `errorCode`, `errorMessage`).

## 4. API-key permissions
* `SKILL.md`: reads need "Enable Reading". Ad management "additionally needs write permissions". **Binance does not name the permission.**
* `SKILL.md`: a 403 or "Permission denied" means the user "is not a verified merchant".
* `SKILL.md`: "Do NOT request/encourage withdrawal or modification permissions beyond what's needed."
* The flags returned by `GET /sapi/v1/account/apiRestrictions` (order-history record §3) include none that clearly maps to P2P ad writes. The Phase 07 check refuses any key with an unexpected flag, so a merchant key would fail it, as intended. Which flag, if any, a merchant key shows is **UNKNOWN** until a key is created and checked with `check-key`.

## 5. Gaps: UNKNOWN, undocumented or conflicting

| Question | Status | Consequence for Phase 09 |
|---|---|---|
| Are the `/sapi/v1/c2c/agent/*` endpoints supported for the operator's own automation, and under which terms? | **UNKNOWN.** They appear only in the Skill, which states no terms. | Blocks writes (ADR 0022 acceptance condition). Ask Binance in writing. |
| The key permission that ad writes need | **UNKNOWN** | Blocks key creation. The key check must be extended only after a real key shows it. |
| Value of Offline in `advStatus` (2 or 3) | **Conflicting** | Read the operator's own ads first and match them against the Binance app. Nothing is sent until this is settled. |
| `tradeType` encoding (integer or string) | **Conflicting** | Same: settle it from a read. The Phase 09 build accepts only the strings `BUY`/`SELL` and refuses an integer. |
| Whether the JSON body of a POST is part of the HMAC signature | **UNKNOWN.** The Skill signs the query string (with `timestamp` and `recvWindow`) and sends business fields as JSON, but does not say whether the body is signed. | The build signs the query string only. Settled during the read check (gate 4) before any write; a wrong guess would only cause a rejected request. |
| `priceFloatingRatio` unit | **UNKNOWN** | Floating-price changes stay excluded until verified. |
| Effect of changing `initAmount` on an ad with open orders, and whether it means total or remaining | **UNKNOWN** | Quantity changes stay excluded until verified. |
| Price and quantity precision, ticks and allowed ranges | **UNKNOWN** | Only values already shown on the operator's own ads are used. Precision errors are reported as rejections and never retried. |
| Rate limits and weights for `agent/*` | **UNKNOWN** (Skill: "ask to retry later") | One action per confirmation; reads spaced as in Phase 07. |
| Whether `updateStatus` needs merchant status | Not stated | Assume yes. |
| Whether `ads/update` is atomic and returns the updated object | Returns a boolean only | Re-read after sending and compare. |
| Path prefix of order history (`/orderMatch/` or `/agent/orderMatch/`) | **Conflicting** (`SKILL.md` and the reference differ) | Phase 07 keeps the developer-docs path. |
| Skill version | `CHANGELOG.md` 1.1.0 (2026-04-20); the `check-version` call sends `2.0.0` | Re-read before implementation. |

## 6. What is needed before any of this is used
1. Written confirmation from Binance (merchant support or the account manager) that the operator may call these endpoints for their own verified merchant account, plus the name of the key permission.
2. A read-only run against the operator's own ads, recording `advStatus`, `tradeType`, price precision and the update payload shape, with no personal data.
3. Re-reading the Skill files and recording their commit hash here.
4. Updating §5 and recording gates 3 and 4 in ADR 0022 §9.
