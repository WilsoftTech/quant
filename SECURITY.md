# Security Policy

## Scope and posture (Phase 03A)
* **Read-only system.** No component can place or cancel trades, confirm payments, release escrow, withdraw or transfer funds, or modify exchange advertisements. Tests enforce this (`services/api/tests/test_safety.py`).
* `LIVE_TRADING_ENABLED`, `WITHDRAWALS_ENABLED` and `PAYMENT_AUTOMATION_ENABLED` are hard-disabled: setting any to `true` aborts startup.
* **The opportunity engine only analyses.** It reads in-memory snapshots, has no provider reference and no execution path (tested). Opportunities are indicative and carry a "not financial advice, verify on Binance" disclaimer.
* **No net profit without verified costs** ([ADR 0012](docs/decisions/0012-verified-tariffs-and-profitability-gate.md)). A single gate computes net figures, and only when every charge is verified, in force and applicable. Tariffs and reviews are append-only. Reviews are recorded with an operator command, never over HTTP. Settlement profiles (`*.local.toml`) are git-ignored operator files.
* **Stored market data is minimized** (ADR 0008). Advertiser nicknames are never stored or logged: they become an HMAC-SHA256 pseudonym keyed by `ADVERTISER_PSEUDONYM_KEY`. Ad-level rows are kept 7 days, summaries 90 days, then purged automatically. Ingestion is off by default.
* **No authentication yet.** Run on localhost or a protected private network only (Compose binds to 127.0.0.1). Production refuses to start without `PRIVATE_DEPLOYMENT_ACKNOWLEDGED=true`. Do not expose the dashboard or API publicly. Authentication arrives in Phase 10 (design in ADR 0006).

## Reporting a vulnerability
Report privately to Wilsoft Labs (do not open a public issue). Include reproduction steps and impact. Never include real credentials in reports.

## Credential handling
| Rule | Enforcement |
|---|---|
| Secrets only in server-side environment variables (`services/api/.env` locally; a host secret store in deployment) | `.env*` gitignored except `.env.example`; excluded from Docker build contexts |
| Never in `NEXT_PUBLIC_*` (inlined into the browser bundle) | Documented in `apps/web/.env.example`; the frontend has no secret variables |
| Masked in memory and representations | `pydantic.SecretStr` for every secret setting |
| Never logged | Redaction filter on every log record (key names, `key=value`, bearer tokens, URL passwords, signatures, Telegram bot tokens). Access logs exclude query strings. |
| Never returned by the API | Tested (`test_secrets_never_appear_in_responses`); readiness errors are generic |
| No credentials are sent to any provider (ingestion uses the same public endpoints) | Tested (`test_binance_sends_no_credentials`) |
| `TELEGRAM_BOT_TOKEN` is a secret, and part of every Bot API URL (Phase 05) | `SecretStr`; sent only to `api.telegram.org`; delivery errors raised `from None` (no chained exception holds the URL); redaction of `bot<id>:<secret>` and `/bot<token>/` (tested); the API reports only whether it is configured (tested). If it leaks, revoke it with @BotFather. |
| `ADVERTISER_PSEUDONYM_KEY` is a secret: server-side only, ≥ 32 characters, required when ingestion is on | `SecretStr`, startup validation; only the 32-hex-character pseudonym reaches the database and the API |

**Binance API keys** are not needed through Phase 03A. If created later: **"Enable Reading" only**, IP-restricted to the server, **never** enable withdrawals, trading or universal transfer, and rotate on suspicion.

## Built-in controls
* Strict settings validation (fail closed). Binance host allow-list. Wildcard CORS rejected.
* CORS: configured origins only, `GET` only, no credentials.
* Security headers: API (`nosniff`, `DENY` framing, `no-referrer`, restrictive CSP, `no-store`, HSTS in production) and web (CSP limiting `connect-src` to the API origin, `noindex`).
* Request validation (Pydantic), request IDs, structured error contract without stack traces or internals.
* Outbound HTTP timeouts. No redirects followed. Strict response schemas.
* Polling discipline: each query at most once per interval (≥ 30 s), requests spaced, jittered exponential backoff on failures and rate limiting, a cycle stops at the first retryable error. No retries that would circumvent a limit.
* In-memory per-IP rate limiting (`RATE_LIMIT_*`).
* Containers: non-root user (UID 10001), slim/alpine images, no build tools at runtime, health checks.
* Dependency audits in CI: `pip-audit --strict`, `pnpm audit --prod --audit-level high`. Lockfiles: `uv.lock`, `pnpm-lock.yaml`.
* Tests refuse destructive operations on any database not named `*_test`.
* Database constraints guard stored data: positive prices and amounts, consistent counts, pseudonym format, at most one open alert per provider and type, no net profit without a passed gate, append-only tariffs and reviews.

## Threat model
See [docs/security/THREAT_MODEL.md](docs/security/THREAT_MODEL.md). It covers credential theft, fake market data, stale advertisements, merchant impersonation, payment fraud, unauthorized access, calculation errors, provider outages, database compromise, accidental trade execution, and misleading or tampered tariffs.
