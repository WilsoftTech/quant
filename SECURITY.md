# Security Policy

## Scope and posture (Phase 01)
* **Read-only system.** No component can place or cancel trades, confirm payments, release escrow, withdraw or transfer funds, or modify exchange advertisements. Tests enforce this (`services/api/tests/test_safety.py`).
* `LIVE_TRADING_ENABLED`, `WITHDRAWALS_ENABLED` and `PAYMENT_AUTOMATION_ENABLED` are hard-disabled: setting any to `true` aborts startup.
* **No authentication yet.** Run on localhost or a protected private network only (Compose binds to 127.0.0.1). Production refuses to start without `PRIVATE_DEPLOYMENT_ACKNOWLEDGED=true`. Do not expose the dashboard or API publicly. Authentication arrives in Phase 10 (design in ADR 0006).

## Reporting a vulnerability
Report privately to Wilsoft Labs (do not open a public issue). Include reproduction steps and impact. Never include real credentials in reports.

## Credential handling
| Rule | Enforcement |
|---|---|
| Secrets only in server-side environment variables (`services/api/.env` locally; a host secret store in deployment) | `.env*` gitignored except `.env.example`; excluded from Docker build contexts |
| Never in `NEXT_PUBLIC_*` (inlined into the browser bundle) | Documented in `apps/web/.env.example`; the frontend has no secret variables |
| Masked in memory and representations | `pydantic.SecretStr` for every secret setting |
| Never logged | Redaction filter on every log record (key names, `key=value`, bearer tokens, URL passwords, signatures). Access logs exclude query strings. |
| Never returned by the API | Tested (`test_secrets_never_appear_in_responses`); readiness errors are generic |
| Phase 01 sends no credentials to any provider | Tested (`test_binance_sends_no_credentials`) |

**Binance API keys** are not needed in Phase 01. If created later: **"Enable Reading" only**, IP-restricted to the server, **never** enable withdrawals, trading or universal transfer, and rotate on suspicion.

## Built-in controls
* Strict settings validation (fail closed). Binance host allow-list. Wildcard CORS rejected.
* CORS: configured origins only, `GET` only, no credentials.
* Security headers: API (`nosniff`, `DENY` framing, `no-referrer`, restrictive CSP, `no-store`, HSTS in production) and web (CSP limiting `connect-src` to the API origin, `noindex`).
* Request validation (Pydantic), request IDs, structured error contract without stack traces or internals.
* Outbound HTTP timeouts. No redirects followed. Strict response schemas.
* In-memory per-IP rate limiting (`RATE_LIMIT_*`).
* Containers: non-root user (UID 10001), slim/alpine images, no build tools at runtime, health checks.
* Dependency audits in CI: `pip-audit --strict`, `pnpm audit --prod --audit-level high`. Lockfiles: `uv.lock`, `pnpm-lock.yaml`.
* Tests refuse destructive operations on any database not named `*_test`.

## Threat model
See [docs/security/THREAT_MODEL.md](docs/security/THREAT_MODEL.md). It covers credential theft, fake market data, stale advertisements, merchant impersonation, payment fraud, unauthorized access, calculation errors, provider outages, database compromise and accidental trade execution.
