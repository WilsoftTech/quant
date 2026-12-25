# Binance C2C order history and API-key permissions (signed, read-only)

| | |
|---|---|
| Read on | 2026-12-25 |
| Used by | `services/api/app/providers/binance_account/` (Phase 07, [ADR 0018](../decisions/0018-signed-read-only-account-history-and-ledger.md)) |
| Live status | **Not tested.** No API key exists. Every test is mocked, and mocked tests are no evidence of live availability. |

## 1. Sources

| Source | URL |
|---|---|
| Get C2C Trade History (USER_DATA) | https://developers.binance.com/docs/c2c/rest-api/Get-C2C-Trade-History |
| Get API Key Permission (USER_DATA) | https://developers.binance.com/docs/wallet/account/api-key-permission |
| Wallet general info: endpoint security, signing, timing, limits | https://developers.binance.com/docs/wallet/general-info |
| Wallet error codes | https://developers.binance.com/docs/wallet/error-code |
| Spot endpoint security types (same rules, Spot API) | https://developers.binance.com/docs/binance-spot-api-docs/rest-api/endpoint-security-type |
| C2C change log (percent-encode before signing, from 2026-01-15) | https://developers.binance.com/docs/c2c/change-log (feasibility report §1) |

## 2. `GET /sapi/v1/c2c/orderMatch/listUserOrderHistory`
* **Base and weight:** base `https://api.binance.com`, IP weight 1, security type `USER_DATA`. Header `X-MBX-APIKEY` (required).
* **Query parameters:**

  | Parameter | Documented | Used |
  |---|---|---|
  | `tradeType` | `BUY` or `SELL`, optional | not sent: both sides are fetched |
  | `startTimestamp`, `endTimestamp` | int64; "the max interval … is 30 days"; without them, the recent 30 days | always sent; windows of at most 30 days |
  | `page` | default 1 | 1, 2, … until a short page or `total` is reached, at most 100 pages |
  | `rows` | default 100, max 100 | 100 |
* **History limit:** "You can only view data from the past 6 months." The adapter reads this as 180 days and refuses older ranges and future ends.
* **Response:** `{code, message, data[], total, success}`; `code` `"000000"` means success. The fields of each order the ledger reads are:

  | Field | Documented meaning | Ledger use |
  |---|---|---|
  | `orderNumber` | Order number | entry key `binance:order:{n}` |
  | `advNo` | Advertisement number | stored |
  | `tradeType` | `BUY` or `SELL` | side (see §4) |
  | `asset`, `fiat` | Crypto asset, fiat currency | currencies |
  | `amount` | Quantity (in crypto) | quantity |
  | `totalPrice` | Total order amount in fiat | fiat side |
  | `unitPrice` | Unit price (in fiat) | stored |
  | `orderStatus` | `PENDING`, `TRADING`, `BUYER_PAYED`, `DISTRIBUTING`, `COMPLETED`, `IN_APPEAL`, `CANCELLED`, `CANCELLED_BY_SYSTEM` | only `COMPLETED` is posted |
  | `createTime` | "Order creation timestamp in milliseconds" | occurrence time |
  | `commission` | Transaction fee (in crypto) | fee expense |
  | `payMethodName` | Identifier of the payment method | rail, for reconciliation |
  | `advertisementRole` | `MAKER` or `TAKER` (no description) | see §4 |
* **Fields not used:**
  * `fiatSymbol`, `additionalKycVerify`, `takerCommissionRate`, `takerCommission` and `takerAmount` are ignored.
  * `counterPartNickName` is **never parsed or stored**: it is a third party's personal data.

## 3. `GET /sapi/v1/account/apiRestrictions`
* **Base and weight:** IP weight 1. "This is a signed endpoint." Parameters `timestamp` (required) and `recvWindow` (max 60,000).
* **Response:** `ipRestrict`, `createTime`, and the permission flags:
  * `enableReading`, `enableWithdrawals`, `enableInternalTransfer`, `enableMargin`, `enableFutures`;
  * `permitsUniversalTransfer`, `enableVanillaOptions`, `enableFixApiTrade`, `enableFixReadOnly`;
  * `enableSpotAndMarginTrading`, `enablePortfolioMarginTrading`.
* **The check** (`KeyPermissions.problems`) runs before every fetch, and from `scripts.ledger binance check-key`. A key is refused unless:
  * `enableReading` is true;
  * `ipRestrict` is the boolean `true`;
  * every other `enable*` or `permits*` flag is false. Only `enableFixReadOnly` may also be true.

  A flag added by Binance later is therefore refused until it is reviewed.

## 4. Signing, timing and errors
* **Signing** (Wallet general info):
  * The signature is HMAC-SHA256 of the query string under the secret key, as hex, appended as `signature`.
  * `timestamp` is in milliseconds. `recvWindow` defaults to 5,000 ms, is at most 60,000, and "5000 or less" is recommended.
  * The server rejects a timestamp more than about 1 s ahead of its own time, or older than `recvWindow`.
  * The adapter signs the URL-encoded query exactly as it sends it, as the change log requires. All parameter values are ASCII.
  * The implementation reproduces Binance's published HMAC example (tested).
* **Errors:**
  * HTTP 429 is a rate limit. `/sapi/*` "will always return HTTP 429", and the adapter treats 418 the same way.
  * 403 is a WAF rejection. 5xx means an unknown execution status, which is harmless for a GET.
  * `-1021` (timestamp outside `recvWindow`), `-1022` (invalid signature), `-2014` (bad key format) and `-2015` ("Invalid API-key, IP, or permissions for action") mean a rejected key. None of these errors is retried.
* **Limits:** `/sapi/*` IP-limited endpoints share 12,000 weight a minute. The adapter spaces requests by 1 s, so it stays far below that.

## 5. Gaps: UNKNOWN or undocumented

| Question | Status | How the code handles it |
|---|---|---|
| Whether `listUserOrderHistory` is signed | **Partly documented.** The C2C page lists only `X-MBX-APIKEY` and no `timestamp` or `signature`. The general rule says `USER_DATA` needs an API key **and** a signature. | Signed, per the general rule. To be confirmed on the first live call. |
| Units of `startTimestamp` / `endTimestamp` | **UNKNOWN.** The page's examples (`1770736694138`) are millisecond-sized, and `createTime` is documented in ms. | Milliseconds. |
| Meaning of `tradeType` for **maker** orders | **UNKNOWN.** The public ad list gives the side from the user's point of view (feasibility §4). The page does not say whether a maker's `tradeType` is their own side or the counterparty's. | Maker orders are stored but **not posted** (`MAKER_SIDE_UNVERIFIED`). They appear as reconciliation exceptions. |
| Missing `advertisementRole` | Possible for old orders: the field has no description. | Not posted (`ROLE_UNKNOWN`). |
| Whether `amount` is before or after `commission` | **UNKNOWN.** | Assumed before. The commission is a separate fee expense, and every order with a commission carries `COMMISSION_BASIS_UNVERIFIED`. |
| Order of results, stability of paging while orders change | **UNKNOWN.** | Idempotent storage: each order has one key, so overlapping or repeated pages create nothing new. A changed order is reported as a conflict. |
| Whether a read-only key may call either endpoint for a non-merchant account | **UNKNOWN** until tested with a key. | `check-key` is the first live step. |

## 6. Live verification (outstanding)
Needs an operator-created key with **Enable Reading** only, IP-restricted to the host that runs the CLI.

1. `uv run python -m scripts.ledger binance check-key` must report the key as read-only and IP-restricted.
2. `uv run python -m scripts.ledger binance sync --days 30 --by <name>`, then record here, without personal data:
   * the HTTP status;
   * whether the call needed a signature;
   * how a maker order's `tradeType` relates to the real direction (checked against the Binance app);
   * whether `amount` includes the commission.
3. Then update §5 and, if a semantic is settled, the posting rule and its tests.
