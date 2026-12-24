# ADR 0015: Telegram alert delivery, the first outbound write to a third party

**Date:** 2026-12-24 · **Status:** Accepted

## Context
Phase 05 tells the operator when a net-profitable opportunity appears, or when data quality degrades. Until now the system only read from third parties. Sending a message is the first write to an outside service, so it needs its own boundary and rules, separate from the read-only market-data providers (ADR 0002, ADR 0004).

The Telegram Bot API was verified from its official documentation (`docs/api/TELEGRAM_BOT_API.md`). It is free for this use. It accepts about one message a second in one chat, and 20 a minute in a group. Its error codes are undocumented ("subject to change"), and the bot token is part of every request URL.

## Decision
* **Channel boundary.** A `NotificationChannel` interface lives in `services/notifications/` with one implementation, `TelegramChannel`. It is not a `MarketDataProvider`: the provider contract keeps no write methods, and provider code keeps its "no POST" test. The channel uses one method, `sendMessage` (POST, JSON body), and one host, `api.telegram.org`. It follows no redirects and has a per-request timeout. Messages are plain text: no `parse_mode`, so nothing needs escaping and no formatting can be injected.
* **Outbound only.** No webhook, no `getUpdates`, no bot commands. Nothing received from Telegram can trigger any action. Inbound control would be a separate, reviewed change.
* **Rules are pure and come from configuration** (`domain/notification.py`, `ALERT_*` settings). `/alerts` shows them read-only, and the API stays GET-only. An opportunity can be announced only when its profitability is `NET_PROFITABLE` with a passed gate (ADR 0012). Gross-only opportunities are recorded as suppressed (`NOT_NET_PROFITABLE`) and never sent. On top of that come the operator thresholds: net return, net profit, size, weakest counterparty score and rails. By default an opportunity is announced once it is ACTIVE, that is, confirmed by a second evaluation on newer data. A one-cycle blip makes no noise.
* **One decision per subject.** Dedup keys allow one "new" and at most one "ended" message per opportunity, one message per provider-alert transition, and one digest per local day. An "ended" message follows only a "new" message that was actually delivered.
* **Delivery discipline.** An in-memory queue (100 messages) feeds a single worker task, with no queue infrastructure (ADR 0001, ADR 0007).
  * Spacing: at least 3 s between requests, at most 20 a minute.
  * Hourly cap: `TELEGRAM_MAX_MESSAGES_PER_HOUR`, default 20. CRITICAL provider alerts, their recovery and the digest are exempt, so a noisy hour cannot hide an outage.
  * Retries: only retryable errors (429, 5xx, timeouts, network) are retried, up to 3 attempts, honouring `retry_after`.
  * Expiry: an opportunity message not sent within 5 minutes is dropped as out of date.
  * Back-pressure: the hooks never wait for Telegram. When the queue is full, a message is recorded as suppressed (`QUEUE_FULL`). An outage therefore cannot slow ingestion or the opportunity engine.
* **Quiet hours** (local time) suppress opportunity alerts, which would be worthless by morning. During quiet hours provider alerts are sent silently, except an outage (CRITICAL, opened), which still rings.
* **Simulation.** Messages from MOCK data start with `[SIMULATION]`. Production refuses them (`MOCK_IN_PRODUCTION`) on top of the existing rule that production cannot run on mock data.
* **Audit log.** `notification_deliveries` (migration `0005`) stores every decision: sent, suppressed (and why) or failed (and our error code). Each row also holds the attempts, the HTTP status, a SHA-256 of the text and a short title. The text itself and Telegram's free-text error description are not stored. Rows are written on the ingestion flush schedule (no extra serverless database wake-ups) and kept 90 days (`NOTIFICATION_RETENTION_DAYS`).
* **Secrets.** `TELEGRAM_BOT_TOKEN` is a `SecretStr`. `TELEGRAM_ALERTS_ENABLED=true` without a token and a valid chat id aborts startup. Delivery errors are raised `from None`, so the httpx exception, which holds the URL and so the token, is never chained into a traceback. The log redaction filter removes bot tokens and `/bot<token>/` URL segments. The API reports only whether credentials are configured, never their values.

## Consequences
* An alert is at most one ingestion cycle late, plus queue spacing. That is acceptable for opportunities measured in minutes.
* Until the tariffs are verified (the ADR 0012 gate), no opportunity alert can be sent. Provider and data-quality alerts work now.
* A message queued when the process stops is recorded as failed (`SHUTDOWN_UNSENT`), not resent after a restart. Opportunities are closed at restart anyway (ADR 0010).
* Alerts are useful only while the API runs continuously. In practice that needs the always-on private host, which is a separate approval (Phase 05 plan §7).
* Single process, single chat: the queue, the limits and the dedup memory are per process, like ingestion (ADR 0007).

## Revisit when
* More than one chat or user needs alerts (Phase 10: per-user rules and subscriptions).
* Inbound bot commands are wanted. That needs its own review and threat-model entry.
* Another channel (email, SMS, WhatsApp) is added: a new `NotificationChannel` and an ADR.
* Telegram's documented limits or error semantics change.
