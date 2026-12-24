# Phase 05 Plan: Telegram Opportunity Alerts

| | |
|---|---|
| Status | **Approved 2026-12-24; implemented** ([report](PHASE_05_IMPLEMENTATION_REPORT.md)). |
| Depends on | Phase 03 (opportunities), Phase 02 (provider alerts) |
| UI section | `/alerts` (currently "Planned · Phase 05") |
| Config already reserved | `TELEGRAM_ALERTS_ENABLED`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` |
| Ends with | `docs/phases/PHASE_05_IMPLEMENTATION_REPORT.md` |

## 1. Goal
Tell the operator, quickly and without noise, when a net-profitable opportunity appears or when data quality degrades, through a Telegram bot. Alerts inform; they never act.

## 2. Scope

**In scope**
* **Telegram Bot API integration** (outbound `sendMessage` to a configured chat only). The interface, its limits and error codes are verified from Telegram's official Bot API documentation and recorded in `docs/api/TELEGRAM_BOT_API.md` before any code is written.
* **Alert rules** (operator configuration): minimum net return, minimum net profit in UGX, minimum size, minimum merchant score, rails, quiet hours; provider alerts (`PROVIDER_UNAVAILABLE`, `PROVIDER_RATE_LIMITED`, `DATA_STALE`) and their recovery.
* **Delivery discipline:** deduplication (one message per opportunity per state change), per-chat rate limiting within Telegram's published limits, retry with backoff on retryable errors only, a cap on messages per hour, and a daily digest option.
* **Alert audit log:** every decision (sent, suppressed and why, failed and why) stored.
* `/alerts` view: rules in effect, recent deliveries, suppressions and failures.

**Out of scope**
* Inbound bot commands or any action triggered from Telegram (a later, separately reviewed change).
* Other channels (email, SMS, WhatsApp): separate ADR.
* Multi-user subscriptions (Phase 10).

## 3. Design outline
* A `NotificationChannel` interface in `services/` with a `TelegramChannel` implementation, separate from the read-only `MarketDataProvider` contract. This is the first outbound write to a third party: it needs an ADR, and the existing "no POST in provider code" test stays intact because this code does not live in `providers/`.
* An `AlertService` consumes opportunity lifecycle transitions and provider-alert transitions, evaluates rules (pure functions in `domain/`) and enqueues messages in-process (no queue infrastructure, consistent with ADR 0001/0007).
* **Message content:** pair, rail(s), net return, net profit, size, merchant score, data mode, observation time and expiry. Pseudonyms only, never nicknames. MOCK alerts are prefixed `[SIMULATION]`; production refuses to send alerts from mock data.
* **Secrets:** the bot token is a `SecretStr`, never logged (extend the redaction filter and its tests to Telegram token patterns and `api.telegram.org/bot<token>` URLs).
* **Migration `0005`:** `alert_rules` (if stored), `notification_deliveries` (rule, payload hash, status, error code, timestamps). Retention 90 days (proposed).
* **Runtime:** alerts are only useful if the service runs continuously, which needs an always-on private host (see §7).

## 4. Deliverables

| # | Deliverable |
|---|---|
| 1 | `docs/api/TELEGRAM_BOT_API.md`: verified interface, limits, errors |
| 2 | Notification channel interface and Telegram implementation with timeouts |
| 3 | Rule engine (pure) and configuration |
| 4 | Dedup, rate limiting, backoff, hourly cap, quiet hours, digest |
| 5 | Delivery audit log (migration `0005`) and `/alerts` view |
| 6 | Redaction and secret-handling tests for the bot token |
| 7 | ADR (first outbound third-party write; channel abstraction), THREAT_MODEL, SECURITY, README, report |

## 5. Safety and compliance constraints
* No inbound control path: Telegram cannot trigger anything in the system.
* Messages contain no personal data beyond pseudonyms and no secrets.
* No alert claims profit for an opportunity whose costs are unknown (gross-only opportunities are not alerted, or are clearly marked).

## 6. Acceptance criteria
- [ ] One opportunity that passes the alert rules and delivery limits produces exactly one "new" message and at most one "expired" message; a suppressed one produces none (tested).
- [ ] Rate limits and the hourly cap hold under a burst of opportunities (tested with an injected clock).
- [ ] A Telegram outage never blocks ingestion or the opportunity engine.
- [ ] The bot token never appears in logs, errors or API responses (tested).
- [ ] Every send, suppression and failure is in the audit log.
- [ ] Mock alerts are labelled; production refuses mock alerts.
- [ ] A real message delivered to the operator's test chat (manual, recorded in the report).
- [ ] Full verification list passes.

## 7. Prerequisites and open questions
* **Bot creation and chat id** by the operator (BotFather); never committed.
* **Always-on host:** Phase 05 is most useful once the stack runs on a private server (Oracle Cloud VM + Cloudflare Tunnel with Access was the Phase 01 plan). Provisioning needs explicit approval and its own checklist (reachability `pytest -m live` from that host, single ingestion instance, secrets on the host only).
* Telegram limits and terms: verify from official sources; numbers are not assumed here.

## 8. Cost
Telegram Bot API is free. The always-on host (if approved) on a free tier.
