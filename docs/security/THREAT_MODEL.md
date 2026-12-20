# Threat Model (Phase 01 foundation)

**Assets:** future exchange API credentials, database contents (provider health now; market history, ledgers and balances later), the integrity of market data and financial calculations, and the user's capital (indirectly, through decisions made on this data).

**Trust boundaries:** browser ↔ web app, web app ↔ API, API ↔ Binance, API ↔ PostgreSQL, operator ↔ environment configuration.

**Current posture:** read-only. No endpoint or provider method can place orders, move funds, release escrow or change advertisements. No authentication exists, so deployment is restricted to local or protected private networks.

| # | Threat | Likelihood / impact now | Controls in Phase 01 | Planned controls |
|---|---|---|---|---|
| 1 | **API credential theft** (Binance, Telegram, AI keys) | Low / High | No credentials are used or sent by any implemented code. Secrets are `SecretStr` (masked in repr). The log redaction filter (keys, bearer tokens, URL passwords, signatures) is tested. No `NEXT_PUBLIC_` secrets. `.env` files are gitignored, only `.env.example` is tracked. Docker build contexts exclude `.env`. | Read-only, IP-restricted Binance keys; secret manager or VPS-scoped env files; key rotation runbook. |
| 2 | **Fake market data** (spoofed provider, DNS/MITM, tampered config) | Low / High | HTTPS only. Binance base URLs are allow-listed (host and scheme validated at startup). No redirects followed. Strict response schema validation; pair and payment filter consistency checks reject mismatched ads. | Cross-provider sanity checks (Phase 02/03), price outlier detection. |
| 3 | **Stale advertisements** shown as current | Medium / High | `DataFreshness` (LIVE/STALE/MOCK/UNAVAILABLE) on every payload. `MARKET_DATA_MAX_AGE_SECONDS`. Cached results are labelled `cached`. The UI shows observation timestamps. | Ingestion timestamps per snapshot; opportunities expire automatically. |
| 4 | **Merchant impersonation / low-quality counterparties** | Medium / High | Merchant statistics are captured with their real semantics (fractions, 30-day counts). An outlier ad (4-order advertiser, airtime payment) is documented in the feasibility report. | Merchant reliability scoring (Phase 03); minimum order-count and completion thresholds. |
| 5 | **Payment fraud** (chargebacks, fake payment proofs, mobile-money reversal) | n/a now / High later | No payment handling exists. | Phase 07 reconciliation against mobile-money statements; Phase 09 automation only for authorized merchants with human confirmation. |
| 6 | **Unauthorized access** to the dashboard/API | Medium if exposed / Medium | Ports bound to 127.0.0.1 in Compose. Native default host 127.0.0.1. Production refuses to start without `PRIVATE_DEPLOYMENT_ACKNOWLEDGED=true`. CORS allow-list (no wildcard, GET only, no credentials). Rate limiting. `noindex` headers. Docs disabled in production. | Authentication and authorization (Phase 10); Cloudflare Access in front of any tunnel. |
| 7 | **Financial calculation errors** | Medium / High | Decimal-only arithmetic in a 34-digit context with traps. Floats rejected at every entry. NUMERIC storage. Boundary-only rounding with conservative settlement modes. Unit-uncertain limits flagged `unit_verified=false`. Extensive tests. | Property-based tests and reviewed formulas for the Phase 03 engine; double-entry invariants (Phase 07). |
| 8 | **Provider outages / blocking / rate limiting** | Medium / Medium | Timeouts on every request. Structured errors (`PROVIDER_TIMEOUT`, `PROVIDER_RATE_LIMITED`, `PROVIDER_UNAVAILABLE`, `PROVIDER_INVALID_RESPONSE`). **No silent fallback to mock.** Health caching protects provider limits. Readiness is not blocked by optional providers. | Backoff with jitter, circuit breaker, alerting on sustained failure (Phase 02). |
| 9 | **Database compromise** | Low / Medium now, High later | No secrets or personal data stored. DB URL redacted in logs. TLS via Neon `sslmode=require`. Least-privilege intent documented. The test suite refuses non-`_test` databases. | Separate migration and app roles; Neon IP allow-list; backups / point-in-time restore; encryption of sensitive columns before any personal financial data is stored. |
| 10 | **Accidental trade execution** | Very low / Critical | No trading code exists. `LIVE_TRADING_ENABLED`, `WITHDRAWALS_ENABLED` and `PAYMENT_AUTOMATION_ENABLED` set to true **abort startup**. Tests assert only GET routes exist, no route names suggest mutation, the provider contract has no mutation methods, and provider code contains no POST/PUT/DELETE, HMAC signing or API-key headers. | Any future mutation capability requires a new ADR, a separate interface, explicit per-action human confirmation, and review. |

## Residual risks accepted for Phase 01

* The public Binance interface has no published rate limits or SLA.
* In-memory rate limiting is per process and sees the proxy IP when behind a tunnel.
* Commercial-use terms for Binance data are unresolved.
