# Binance P2P API Feasibility — USDT/UGX

| | |
|---|---|
| **Verification date** | 2026-12-20 (live requests between 10:10 and 10:53 UTC) |
| **Prepared for** | Wilsoft Quant, Phase 01 (Phase 02 polling evidence in §13) |
| **Scope** | Read-only programmatic access to Binance P2P (C2C) market data for USDT/UGX |
| **Verdict** | Public market data for USDT/UGX is **available and verified live** through the interfaces documented in Binance's official **P2P Skill**. Those interfaces are **not** part of the formal developer API reference, have **no published rate limits or SLA**, and their **commercial/redistribution terms are unresolved**. |

---

## 1. Sources consulted

| Source | URL | Result |
|---|---|---|
| Binance P2P Skill (official skills hub page) | https://www.binance.com/en/skills/detail/binance/p2p | Read. Describes public "Phase 1" endpoints (no auth) and signed SAPI endpoints. |
| P2P Skill source (official Binance GitHub org, MIT licence) | https://github.com/binance/binance-skills-hub/tree/main/skills/binance/p2p | Read `SKILL.md` (v1.1.0, 2026-04-20), `CHANGELOG.md`, `references/agent-sapi-api.md`, `references/authentication.md`. Latest commit on that path: `890bd41`, 2026-04-20. |
| Developer docs: C2C general info | https://developers.binance.com/docs/c2c/general-info | Read. Base URLs, security types, SAPI rate limits. |
| Developer docs: C2C trade history | https://developers.binance.com/docs/c2c/rest-api/Get-C2C-Trade-History | Read. The only C2C REST endpoint in the formal reference. |
| Developer docs: C2C change log | https://developers.binance.com/docs/c2c/change-log | Read. 2025-12-26 notice: signed payloads must be percent-encoded before signing (effective 2026-01-15). |
| Developer docs home / C2C REST catalog | https://developers.binance.com/ , `/en/docs/catalog/investment-and-services-c2-c/api/rest-api` | JavaScript-rendered; no readable content via fetch. |
| Binance Terms of Use | https://www.binance.com/en/terms | **Not reviewed** in this phase (see §8). |

## 2. Interface classification

| # | Category | What exists | Used by Wilsoft Quant |
|---|---|---|---|
| 1 | **Official documented API** (developers.binance.com) | `GET /sapi/v1/c2c/orderMatch/listUserOrderHistory` (USER_DATA, signed). Only C2C endpoint in the formal reference. No public advertisement search. | No (Phase 07+) |
| 2 | **Official skill / agent integration** (Binance P2P Skill) | Public, unauthenticated: `GET /bapi/c2c/v1/public/c2c/agent/{quote-price, ad-list, trade-methods}` on `https://www.binance.com`. | **Yes**: `trade-methods`, `ad-list` |
| 3 | **Authenticated (signed SAPI) agent endpoints** | `/sapi/v1/c2c/agent/...`: ad search with paging, merchant profile, reference price, fiat list, order detail, complaints. Write endpoints for ad management. | No |
| 4 | **Internal website endpoints** | Endpoints the binance.com P2P web page calls (e.g. its own advertisement search). | **No. Deliberately not used.** |
| 5 | **Unsupported / unverified** | Order placement, payment confirmation, coin release via API. | Never |

The category 2 endpoints live under a `/bapi/` path, like internal website endpoints. They are treated as an official integration surface **only** because Binance documents them by name, with parameters, in its own published Skill. They carry no versioning promise, SLA or published rate limit. That risk is recorded in §9.

## 3. Capability matrix

| Capability | Classification | Interface | Notes |
|---|---|---|---|
| UGX payment methods | **VERIFIED_LIVE** | `GET …/agent/trade-methods?fiat=UGX` | 10 methods returned (see §5.1). |
| Best price quote (BUY/SELL) | **VERIFIED_LIVE** | `GET …/agent/quote-price` | Equals the best ad price in each direction. Not used in Phase 01. |
| USDT/UGX advertisements | **VERIFIED_LIVE** | `GET …/agent/ad-list` | Both directions return ads. |
| Advertisement price | **VERIFIED_LIVE** | `ad-list.price` | 2 decimals for UGX (`priceScale: 2`). |
| Available quantity | **VERIFIED_LIVE** | `ad-list.tradableAmount` | In asset units (USDT). |
| Min / max transaction limits | **VERIFIED_LIVE (unit unverified)** | `ad-list.minTransAmount` / `maxTransAmount` | The unit is **not documented**. Observed values equal the fiat limit divided by the ad price (e.g. 4.63 × 4313 ≈ 20,000 UGX), i.e. **USDT**. Stored with `unit_verified = false`. |
| Merchant completion rate | **VERIFIED_LIVE** | `advertiser.monthFinishRate` | A fraction (0.978), **not** a percentage. |
| Merchant transaction count | **VERIFIED_LIVE** | `advertiser.monthOrderCount` | 30-day order count. Lifetime count only via signed SAPI. |
| Positive feedback rate | **VERIFIED_LIVE** | `advertiser.positiveRate` | Fraction. |
| Merchant vs user flag | **VERIFIED_LIVE** | `advertiser.userType` | `"merchant"` or `"user"`. |
| Payment-method filter | **VERIFIED_LIVE** | `tradeMethodIdentifiers=<id>` | One identifier per request, plain string (a JSON array returns empty results, per the Skill). Verified: all 20 ads matched `MTNMobileMoney`. |
| Result size | **VERIFIED_LIVE** | `limit` | Documented range 1–20. `limit=50` was silently capped at 20. |
| Pagination (public) | **UNSUPPORTED** | — | No page parameter is documented. Only the top 20 ads per query/payment method are visible. |
| Pagination / richer ad search | **REQUIRES_AUTHENTICATION** | `POST /sapi/v1/c2c/agent/ads/search` | Has `page`, `rows`, `transAmount`, `countries`, `publisherType`. Not tested. |
| Merchant profile (lifetime orders, avg. release/pay time) | **REQUIRES_AUTHENTICATION** | `GET /sapi/v1/c2c/agent/merchant/getAdDetails` | Not tested. |
| Supported fiat list | **REQUIRES_AUTHENTICATION** | `POST /sapi/v1/c2c/agent/fiatCurrency/list` | Not tested. |
| Personal C2C trade history | **REQUIRES_AUTHENTICATION** | `GET /sapi/v1/c2c/orderMatch/listUserOrderHistory` | Formally documented. Weight 1 (IP). Max 30-day window, last 6 months only. Phase 07: adapter built against mocked HTTP ([BINANCE_C2C_ORDER_HISTORY.md](BINANCE_C2C_ORDER_HISTORY.md)); not tested live (no key). |
| Ad publish / update / status | **REQUIRES_MERCHANT_APPROVAL** | `/sapi/v1/c2c/agent/ads/{post,update,updateStatus}` | Write operations. Out of scope; never enabled. |
| Order placement, mark paid, release coins | **UNSUPPORTED** | — | The Skill states it "does NOT support automated order placement". |
| Rate limits (public endpoints) | **UNKNOWN** | — | Not documented. No rate-limit headers in responses. |
| Data storage / redistribution / commercial SaaS use | **UNKNOWN** | — | Not addressed in any document read. See §8. |
| Geographic restrictions | **UNKNOWN (not blocked from test location)** | — | Requests succeeded from the developer's network (served via CloudFront POP `NBO50`, Nairobi). Not yet tested from the planned Oracle Cloud region. |

## 4. Trade-direction semantics (verified)

`tradeType` is expressed from the **user's (taker's)** point of view:

| Wilsoft Quant `TradeDirection` | Binance `tradeType` | Counterparty ad is an advertiser… | Best price | Live evidence |
|---|---|---|---|---|
| `USER_BUYS_ASSET` (pay UGX, receive USDT) | `BUY` | **SELL** ad | **lowest** | Ads returned in ascending price order (4313.00 → 4314.85). `quote-price BUY` = 4313.00 = first ad. |
| `USER_SELLS_ASSET` (deliver USDT, receive UGX) | `SELL` | **BUY** ad | **highest** | Ads returned in descending order. `quote-price SELL` = first ad. |

This matches the Skill's mapping ("User wants to buy crypto … → `tradeType=BUY`"). The mapping lives in one place in code (`app/providers/binance/provider.py`) and is covered by tests and by the live test suite.

**Caution:** in the first live run, the best SELL-side ad (4445.88 UGX) used *Airtime Mobile Top-Up* and its advertiser had 4 orders in 30 days, while the next best was 4345.12 via MTN. `quote-price` reports that outlier as "the" price. Phase 03 must filter by payment method and merchant quality before treating any price as actionable.

## 5. Sanitized request and response examples

Advertiser nicknames and ad numbers are replaced. Numbers are as received. Full sanitized fixtures are in `services/api/tests/fixtures/binance/`.

### 5.1 Payment methods

```http
GET https://www.binance.com/bapi/c2c/v1/public/c2c/agent/trade-methods?fiat=UGX
```

```json
{
  "code": "000000", "message": null, "messageDetail": null, "success": true,
  "data": [
    {"identifier": "airtelmoney",    "tradeMethodName": "Airtel Money",     "tradeMethodShortName": "Airtel Money"},
    {"identifier": "MTNMobileMoney", "tradeMethodName": "MTN Mobile Money", "tradeMethodShortName": null},
    {"identifier": "MoMoNew",        "tradeMethodName": "MoMo",             "tradeMethodShortName": null},
    {"identifier": "BANK",           "tradeMethodName": "Bank Transfer",    "tradeMethodShortName": "Bank Transfer"},
    {"identifier": "EquityBank",     "tradeMethodName": "Equity Bank",      "tradeMethodShortName": null}
  ]
}
```

(5 of 10 shown. The others: `Chippercash`, `StanbicBank`, `Mobiletopup`, `Ecobank`, `MpesaVodaphone`.)

### 5.2 Advertisements (user buys USDT)

```http
GET https://www.binance.com/bapi/c2c/v1/public/c2c/agent/ad-list?fiat=UGX&asset=USDT&tradeType=BUY&limit=5
```

```json
{
  "code": "000000", "success": true,
  "data": { "items": [ {
    "adNo": "100000000000000001",
    "price": 4313.00, "fiat": "UGX", "fiatSymbol": "Sh", "fiatScale": 2,
    "asset": "USDT", "assetScale": 2, "priceScale": 2,
    "minTransAmount": 4.63, "maxTransAmount": 2086.71, "tradableAmount": 156.54,
    "payTimeLimit": 15,
    "tradeMethods": ["airtelmoney"],
    "advertiser": {
      "nickName": "advertiser_1_01", "userType": "user",
      "monthOrderCount": 698, "monthFinishRate": 0.978,
      "positiveRate": 0.99782844, "merchantGroupMember": false
    }
  } ] }
}
```

### 5.3 Price quote

```http
GET https://www.binance.com/bapi/c2c/v1/public/c2c/agent/quote-price?fiat=UGX&asset=USDT&tradeType=SELL
```

```json
{"code":"000000","success":true,"data":{"asset":"USDT","assetScale":2,"fiat":"UGX","fiatSymbol":"Sh","fiatScale":2,"price":4445.88,"priceScale":2}}
```

**Precision note:** every numeric field is a JSON number. The adapter parses the body with `json.loads(..., parse_float=Decimal)`, so prices never pass through binary floating point. A float reaching the domain model is rejected.

## 6. Actual test results

All requests were read-only `GET`s with an honest `User-Agent` (`WilsoftQuant/0.1 (read-only market data)`). No credentials, cookies or signatures were sent. 14 requests in total, spaced 3–4 s apart, across four runs:

| Run (UTC) | Requests | Result |
|---|---|---|
| 10:10 manual probe | trade-methods UGX; quote-price BUY/SELL; ad-list BUY/SELL `limit=5` | All HTTP 200, `code 000000`. 10 payment methods; 5 ads per side. |
| 10:10 manual probe | ad-list BUY `limit=20` + `tradeMethodIdentifiers=MTNMobileMoney`; ad-list BUY `limit=50` | 20 ads, all MTN. `limit=50` capped at 20. |
| ≈10:46 `pytest -m live` | health probe, payment methods, ad-list BUY and SELL `limit=10` | **4 passed**: healthy, MTN and Airtel present, ordering matches direction semantics, data mode LIVE. |
| 10:52 `scripts/binance_feasibility.py --payment-method MTNMobileMoney` | trade-methods; ad-list BUY/SELL `limit=20` | 20 ads per side. Best user-buy 4314.85, best user-sell 4342.00 (MTN only). 8 of 20 buy-side advertisers flagged `merchant`. |

Observed response time: ≈0.9 s for the first request. Responses carried no rate-limit headers (`X-SAPI-USED-*` or similar).

Mocked tests (`tests/test_providers.py`) replay these sanitized responses. They demonstrate parsing only, **not** live availability.

## 7. Rate limits

* **Public Skill endpoints:** not documented anywhere reviewed. Treat as unknown and be conservative. Phase 01 made no polling requests. Phase 02 polls at a measured ≈ 4.6 requests/min (§13). Health probes are cached (`PROVIDER_HEALTH_CACHE_SECONDS`, default 60 s) and market availability is cached for `MARKET_DATA_MAX_AGE_SECONDS`.
* **Signed SAPI endpoints** (developer docs): each endpoint has an independent 12,000/min IP-weight limit and a 180,000/min UID-weight limit. Usage headers: `X-SAPI-USED-IP-WEIGHT-1M`, `X-SAPI-USED-UID-WEIGHT-1M`. `listUserOrderHistory` has weight 1. Exceeding a limit returns HTTP 429. Binance documents 418 (IP ban) for repeated violations on `/api`, and 403 for WAF rejections.
* The adapter maps 429/418 to `PROVIDER_RATE_LIMITED`, 403 to `PROVIDER_UNAVAILABLE` ("blocked") and 5xx to `PROVIDER_UNAVAILABLE`. It never retries aggressively. Phase 02 ingestion adds jittered exponential backoff (§13).

## 8. Commercial usage considerations (unresolved)

* The P2P Skill **code** is MIT-licensed. That licence covers the skill files, **not** Binance market data or the right to call the endpoints commercially.
* No reviewed document states whether P2P advertisement data may be **stored long term**, **redistributed** to third parties, or used in a **paid multi-user SaaS** (Phase 10).
* Advertiser nicknames are public on Binance, but they are personal data of third parties. Phase 01 fixtures anonymize them. Phase 02 decided (ADR 0008): nicknames are never stored; a keyed HMAC pseudonym replaces them, ad-level rows are kept 7 days and summaries 90 days.
* **Action required before Phase 10 (and recommended before Phase 02 stores history):** review the Binance Terms of Use and any API or data terms, and if unclear, obtain written confirmation from Binance (developer support, or the merchant account manager if one exists).

## 9. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| Public `/bapi/.../agent/*` endpoints change or disappear (no versioning promise) | Market-data outage | Strict schema validation fails loudly as `PROVIDER_INVALID_RESPONSE`. Live test suite detects drift. Provider abstraction allows switching to signed SAPI `ads/search`. |
| Undocumented rate limits, possible IP blocking | Outage, potential ban | Low request volume, caching, backoff in Phase 02, a single egress IP. Monitor 403/418/429. |
| Top-20-only visibility per query | Liquidity deeper in the book is invisible | Query per payment method. Evaluate signed `ads/search` (paging) in Phase 02. |
| Undocumented limit units | Mis-sized trades | `unit_verified=false`. Phase 03 must confirm against the Binance UI or the signed `ads/search` schema before relying on limits. |
| Geographic or WAF restriction from cloud IPs | Outage in production only | Run `pytest -m live` from the deployment host before go-live. |
| Terms prohibit commercial redistribution | Blocks SaaS (Phase 10) | Resolve §8 early. |

## 10. Outstanding questions

1. Do Binance's terms permit storing and redistributing P2P advertisement data in a commercial, multi-user product?
2. What rate limits apply to the public `/bapi/c2c/v1/public/c2c/agent/*` endpoints?
3. Is `minTransAmount`/`maxTransAmount` officially denominated in the asset? (Observed: yes. Still not documented after the Phase 03 review, §14.)
4. Do the public endpoints remain reachable from Oracle Cloud (and Cloudflare Tunnel egress) IP ranges?
5. Does the signed `POST /sapi/v1/c2c/agent/ads/search` work with a **read-only** API key for a non-merchant account? Does it support UGX, and what are its weights?
6. The Skill recommends a `User-Agent: binance-wallet/1.0.0 (Skill)` header for its own generated code. Wilsoft Quant identifies itself honestly instead. Does Binance require or prefer a specific client identification?

## 11. Recommended integration approach

1. **Phase 02 (live ingestion):** use the public Skill endpoints (`trade-methods`, `ad-list`), polling per payment method (MTN, Airtel, Bank) and direction. Keep the polling interval conservative (≥ 30 s per query) with jittered exponential backoff on 403/418/429/5xx. Persist snapshots with freshness metadata. Never fall back to mock data.
2. **In parallel:** create a Binance API key with **"Enable Reading" only**, IP-restricted and with **no** withdrawal or trading permissions. Use it to evaluate signed `ads/search` (paging, lifetime merchant stats) and `listUserOrderHistory` for reconciliation in Phase 07.
3. **Before storing history long-term or Phase 10:** resolve the commercial-terms question (§8).
4. **Never** use internal website endpoints, scraping, header spoofing or rate-limit circumvention.

## 12. Readiness for Phase 02

Live USDT/UGX market data access is **verified**. Phase 02 can proceed with these **conditions**: rate limits are unknown, the interface has no SLA, the limit unit is undocumented, and commercial terms are unresolved.

## 13. Phase 02 update: continuous polling (2026-12-20)

**Polling plan** ([ADR 0007](../decisions/0007-in-process-ingestion-scheduler.md)). Only the `ad-list` endpoint from §5.2 is polled. One cycle runs pair × payment methods (`MTNMobileMoney`, `airtelmoney`, `BANK`) × 2 directions = 6 requests, spaced 2 s apart, at most once per `INGESTION_INTERVAL_SECONDS` (default 60 s, minimum 30 s). No new endpoint, parameter or header was added; requests stay unauthenticated `GET`s with the honest client identification from Phase 01.

**Failure behaviour.** A retryable error (timeout, 403, 418, 429, 5xx) ends the cycle at once, so a throttled interface is not hit five more times. After the n-th consecutive fully failed or rate-limited cycle the next one waits `interval × 2^n`, capped at `INGESTION_MAX_BACKOFF_SECONDS` (900 s) and then jittered down by up to 20 %, never below the interval. Normal cycles add up to 10 % jitter on top of the interval. Invalid responses are recorded per slice and the cycle continues. A rate limit opens a `PROVIDER_RATE_LIMITED` alert; three fully failed cycles open a CRITICAL `PROVIDER_UNAVAILABLE` alert. Failed slices are stored as `FAILED` and never replaced by mock data.

**Live evidence (local host, 2026-12-20)**

| Check | Result |
|---|---|
| `pytest -m live` | 5 passed, including a real ingestion cycle (6 of 6 slices) |
| API with `MARKET_DATA_PROVIDER=binance`, `INGESTION_ENABLED=true` against local Postgres, 3 cycles | All 3 cycles `SUCCESS`, 6/6 slices each, 18 snapshots and 315 ad rows stored, no errors, no rate limiting, no alerts |
| Cycle duration | 12–15 s (6 requests plus 5 × 2 s spacing) |
| Effective load | each query every ≈ 78 s; ≈ 4.6 requests/min in total |

**Still unknown:** the published rate limits (none were hit at this load), reachability from cloud egress IPs (§10 question 4: run `pytest -m live` from the deployment host before go-live), and the data-usage terms (§8). The terms review is a condition for long-term storage and for Phase 10, not a Phase 02 deliverable; storage is minimized until it is resolved.

## 14. Phase 03 update: limit-unit review (2026-12-20)

**Question:** in which unit are the public `ad-list` fields `minTransAmount` / `maxTransAmount` expressed? The engine sizes opportunities with them, so a wrong unit would mis-size every cycle.

**Official documentation re-read** (raw files of the Binance P2P Skill on GitHub: `SKILL.md`, `references/agent-sapi-api.md`, `references/authentication.md`):

| Field | What the documentation says | Unit stated? |
|---|---|---|
| `minTransAmount`, `maxTransAmount` (public `ad-list`) | Not mentioned in any file. | **No** |
| `minSingleTransAmount`, `maxSingleTransAmount` (signed SAPI: ad detail, post/update ad) | `agent-sapi-api.md` §3.1: "Min fiat per order" / "Max fiat per order". `SKILL.md` ad parameter reference: "Min/Max per-order fiat amount". | Yes: **fiat**, but for different, signed-endpoint fields |
| `surplusAmount` (signed ad detail) | "Remaining amount"; the skill's output templates print it as `{surplusAmount} {asset}`. | Implied **asset** |
| `tradableQuantity` (signed ad detail) | "Tradable quantity". | No |
| `dynamicMaxSingleTransAmount`, `tradableAmount` | Not mentioned. | No |

No documented example pairs limit values with a price, so the documentation cannot settle the question.

**Conclusion:** the unit of the public `minTransAmount` / `maxTransAmount` is still **undocumented**. The signed-endpoint limits are fiat, which shows that Binance's own per-order limits *can* be fiat, but the public fields are different fields. The live observation of §3 (`minTransAmount × price ≈` the fiat limit shown in the Binance UI, i.e. asset units) remains the only evidence. `limit_unit_verified` therefore stays `false`; it is changed only on documentary evidence or a live comparison recorded here.

**How the engine copes:** limits are used as asset limits, but never alone. The ad's available quantity, the rail limits and the capital ceiling also bound the size. Every opportunity carries `limits_verified: false` and the `LIMIT_UNIT_UNVERIFIED` warning in the API and the UI. If Binance ever documents the fields as fiat, the adapter only has to set `limit_unit = FIAT`; the evaluator already divides fiat limits by the ad's price (tested).

**Next evidence to collect:** a manual check of a few ads in the Binance UI (limit shown in UGX against `minTransAmount × price`), recorded with the date and ad numbers. This is not automated, because the UI is not an integration surface.

## 15. Phase 07 update: account history (2026-12-25)
* The operator approved signed, read-only GET requests for account history (AGENTS.md §3, [ADR 0018](../decisions/0018-signed-read-only-account-history-and-ledger.md)). Two documented endpoints are integrated, both against mocked HTTP only:
  * `GET /sapi/v1/c2c/orderMatch/listUserOrderHistory`
  * `GET /sapi/v1/account/apiRestrictions`, which checks the key before every fetch.
* Their parameters, response fields, signing rules, error codes and gaps are recorded in [BINANCE_C2C_ORDER_HISTORY.md](BINANCE_C2C_ORDER_HISTORY.md). The following are **UNKNOWN** and handled conservatively:
  * the maker side of `tradeType`;
  * the commission basis of `amount`;
  * the timestamp units of the query;
  * the C2C page's silence on signing.
* Question 5 of §10 (`ads/search` with a read-only key) is still open. Phase 07 does not use `ads/search`.
* Live status: **not tested.** No API key exists yet.


## 16. Phase 09 groundwork: merchant ad management (2026-12-26)
* Re-read the developer docs' C2C section: it still documents only `listUserOrderHistory`. No ad, merchant or open-order endpoint has been added since 2021-08-05.
* The ad-management and order-follow-up endpoints (`/sapi/v1/c2c/agent/ads/*`, `/sapi/v1/c2c/agent/orderMatch/*`) are documented only in the P2P Skill. They, their key permission (unnamed) and their gaps are recorded in [BINANCE_C2C_MERCHANT_ADS.md](BINANCE_C2C_MERCHANT_ADS.md).
* The §3 row "Ad publish / update / status" stays `REQUIRES_MERCHANT_APPROVAL`. No code calls these endpoints. Using them needs the proposed [ADR 0022](../decisions/0022-authorized-merchant-ad-management.md) to be accepted.
