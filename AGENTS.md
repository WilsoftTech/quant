# AGENTS.md: Engineering rules for all coding agents

Shared source of truth for Claude Code, Codex and any other agent working on Wilsoft Quant. Tool-specific files (e.g. `CLAUDE.md`) only add workflow notes; they never override this file.

## 1. What this system is
A read-only P2P crypto market-intelligence platform (USDT/UGX first). See `README.md`, `ROADMAP.md` and `docs/architecture/SYSTEM_ARCHITECTURE.md`. The current phase is recorded in `services/api/app/core/config.py` (`CURRENT_PHASE`). **Do not start a new phase without explicit user approval.**

## 2. Repository layout and boundaries
* `apps/web`: Next.js 16 (App Router, `cacheComponents`), TypeScript strict, Tailwind v4. Read `apps/web/AGENTS.md` and `node_modules/next/dist/docs/` before changing Next.js code: APIs differ from older versions.
* `services/api`: FastAPI modular monolith. Layer direction: `api → services → providers → domain`. `database` is used by `services` only. `domain` must stay pure (no I/O, no framework imports beyond pydantic).
* `docs/`: architecture, API feasibility, security, ADRs, phase reports. Record significant decisions as a new ADR in `docs/decisions/`.
* No new services, queues, caches or infrastructure without an ADR justified by measurements.

## 3. Absolute prohibitions
* No code that places, cancels or confirms trades, moves funds, releases escrow, or withdraws. No withdrawal or transfer permissions.
* No code that changes advertisements, with one exception approved by the operator on 2026-12-26 ([ADR 0022](docs/decisions/0022-authorized-merchant-ad-management.md)), held to all of the following:
  * Only code in `services/api/app/providers/binance_merchant/` may change an ad, and only through the operator CLI. The API process, schedulers, Telegram and AI code never load or call it.
  * Exactly three actions exist, each on one ad: change the price of a fixed-price ad **while it is offline**, set an ad online, set it offline. **Never change the price of an online ad.** No new ads, no Closed status, no floating-price or quantity changes, no other fields.
  * An ad goes online only after its price, read back from Binance, equals the confirmed `Decimal` exactly and passes the ADR 0022 price guardrails on fresh LIVE data. If anything fails, the ad stays or goes offline.
  * Every proposal needs its own MFA confirmation by the operator ([ADR 0023](docs/decisions/0023-operator-confirmation-mfa.md)). No batching, no automatic or scheduled repricing, no automatic resend of an unknown result. The only write without a fresh confirmation is the fail-safe Offline.
  * Dry run is the default. Real writes stay blocked until every live-send gate in ADR 0022 §9 is recorded as met. The kill switch must work without a restart. Safety tests enforce these limits.
* No signed Binance requests, with one exception approved by the operator on 2026-12-25 ([ADR 0018](docs/decisions/0018-signed-read-only-account-history-and-ledger.md)): signed **GET** requests from `services/api/app/providers/binance_account/` only, to two documented read-only paths (`/sapi/v1/c2c/orderMatch/listUserOrderHistory` and `/sapi/v1/account/apiRestrictions`). The key must be read-only and IP-restricted, and it is checked before every fetch. The API process never loads that module. Safety tests enforce these limits. A second exception, ADR 0022: signed requests from `services/api/app/providers/binance_merchant/` only, to the read and write paths that ADR lists, with a dedicated, IP-restricted key without withdrawal or transfer permissions, checked before every write.
* `LIVE_TRADING_ENABLED`, `WITHDRAWALS_ENABLED` and `PAYMENT_AUTOMATION_ENABLED` must keep aborting startup when true.
* No undocumented endpoints, scraping, authentication bypass, header spoofing or rate-limit circumvention. Integrate only interfaces verified in official documentation (record them in `docs/api/`).
* No invented endpoints, parameters or provider capabilities. Unknown means `UNKNOWN`.
* No hard-coded credentials, real prices, balances or production data. Mock data lives only in `providers/mock.py` and is always labelled `MOCK`.
* Never substitute mock data for a failing live provider.
* Never commit `.env` files or secrets. Never put secrets in `NEXT_PUBLIC_*`.
* No paid services, external infrastructure, pushes or deployments without explicit approval.
* Never run destructive operations against any database other than an isolated `*_test` database.

## 4. Financial precision (non-negotiable)
* `Decimal` only. Use `to_decimal`, `Money`, `CryptoQuantity` and `ExchangeRate`, never `float`. Parse provider JSON with `parse_float=Decimal`.
* Compute inside `financial_context()`. Round only at boundaries, with the policies in `docs/architecture/FINANCIAL_PRECISION.md`.
* Store with `NUMERIC` types from `app/database/types.py`. Serialize decimals as strings.
* `TradeDirection` is always from the **user's** point of view. Do not confuse it with the advertiser side.

## 5. Coding conventions
* Python 3.12+ syntax, `ruff` (line length 100) and `mypy --strict` must pass. Pydantic v2 models are `extra="forbid"` and frozen for domain values.
* TypeScript strict. `pnpm lint` and `pnpm typecheck` must pass. Client data fetching goes through `lib/api/client.ts`.
* API: versioned under `/api/v1`, GET only for now, success envelope `{data, meta}`, error envelope `{error: {code, message, request_id, details}}`. Never leak stack traces, hostnames or secrets.
* Logging: structured, via `logging.getLogger("app.*")` with `extra={...}`. Never log secrets, auth headers, query strings or unnecessary personal data.
* Every market-data payload carries `data_mode` and freshness, and the UI shows them.

## 6. Testing expectations
* Add or adjust tests with every change: backend `uv run pytest` (in `services/api`), frontend `pnpm test` (in `apps/web`).
* Live provider tests are marked `@pytest.mark.live` and excluded by default. Mocked tests are never evidence of live availability.
* Database tests need `TEST_DATABASE_URL` ending in `_test`.
* Before declaring work done, run the full verification list in `README.md` → *Testing*, and report real output. Never claim a pass you did not observe.

## 7. Definition of done for a phase
All acceptance criteria are met or explicitly documented as blocked, the docs are updated, and a phase report exists in `docs/phases/`.
