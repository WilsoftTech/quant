# ADR 0004: Binance P2P integration surface

**Date:** 2026-12-20 · **Status:** Accepted (with conditions)

## Context
The formal Binance developer reference documents one C2C endpoint (signed personal trade history) and no public advertisement search. Binance's official **P2P Skill** (binance-skills-hub, v1.1.0) documents unauthenticated endpoints `GET /bapi/c2c/v1/public/c2c/agent/{trade-methods, quote-price, ad-list}` and signed `/sapi/v1/c2c/agent/*` endpoints. Live tests on 2026-12-20 confirmed USDT/UGX data, including MTN MoMo and Airtel Money. See `docs/api/BINANCE_P2P_FEASIBILITY.md`.

## Decision
* Use only the endpoints documented in the official Skill (`trade-methods`, `ad-list`) for public market data, with an honest User-Agent, low request volume and caching.
* Never use undocumented internal website endpoints, scraping, header spoofing or rate-limit evasion.
* Do not implement signed endpoints in Phase 01. If adopted later: a read-only, IP-restricted key, and never withdrawal or trade permissions.
* Map `TradeDirection.USER_BUYS_ASSET → tradeType=BUY` (verified live).

## Consequences / conditions
No SLA or published rate limits; only 20 ads per query; the limit unit is undocumented; commercial-use terms are unresolved. These risks are tracked in the feasibility report §9–§10.

## Revisit when
Binance publishes the public endpoints in the formal reference or changes them, a read-only key is available to evaluate signed `ads/search`, or the commercial-terms question is answered.
