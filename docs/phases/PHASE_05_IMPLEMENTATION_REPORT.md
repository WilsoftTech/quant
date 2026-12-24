# Phase 05 Implementation Report: Telegram Opportunity Alerts

| | |
|---|---|
| Date | 2026-12-24 |
| Branch | `phase/05-telegram-alerts`, based on `phase/04-dashboard` (PR #6, not yet merged); to be rebased onto `main` after it merges |
| Plan | [PHASE_05_PLAN.md](PHASE_05_PLAN.md), approved by the operator on 2026-12-24 |
| Decisions | [ADR 0015](../decisions/0015-telegram-alert-delivery.md) |
| Interface verification | [docs/api/TELEGRAM_BOT_API.md](../api/TELEGRAM_BOT_API.md) (Bot API 10.5 docs and FAQ) |
| New dependencies | None (`httpx` was already a dependency) |
| Migration | `0005_notification_deliveries` |
| Production readiness | **Not claimed.** The always-on host is not provisioned. |

## 1. Summary
The API can now message one Telegram chat:

* when a **net-profitable** opportunity is confirmed, and when it ends
* when a provider or data-quality alert opens or resolves
* once a day, with a digest (optional)

Delivery is outbound only, and nothing from Telegram reaches the system.

The operator made three choices at the start of the phase:

* **Scope:** the full rule engine is built, and opportunity alerts are gated on verified net profit. Until the tariffs pass the ADR 0012 gate, no opportunity alert can go out. Gross-only opportunities are recorded as suppressed (`NOT_NET_PROFITABLE`). Provider alerts work now.
* **Rules:** they come from environment settings, and `/alerts` shows them read-only. The API stays GET-only.
* **Live check:** one real message to the operator's test chat, sent with approval. It was **delivered** on the third attempt, after the chat was started correctly (§6).

## 2. Delivered

| # | Deliverable | Where |
|---|---|---|
| 1 | Verified interface, limits and errors | `docs/api/TELEGRAM_BOT_API.md` |
| 2 | Channel interface and Telegram implementation. Timeouts, one allow-listed host, no redirects, plain text, errors classified by HTTP status and never carrying Telegram's text or the URL. | `app/services/notifications/channel.py` |
| 3 | Pure rule engine: net-profitable and gate passed, minimum net return, net profit, size and counterparty score, rails, on/off switches, confirmation (ACTIVE). Also quiet hours, limits, dedup keys and message text. | `app/domain/notification.py` |
| 4 | Dedup, 3 s spacing, 20 a minute, hourly cap (CRITICAL and the digest exempt), bounded retries with `retry_after`, 5-minute expiry, bounded queue, quiet hours, daily digest | `app/services/notifications/service.py` |
| 5 | Audit log (migration `0005`, 90-day retention) and the `/alerts` view: rules, delivery counters, every decision with its reason, provider alerts | `app/services/notifications/repository.py`, `GET /notifications/status`, `GET /notifications/deliveries`, `apps/web/features/alerts/alerts-view.tsx` |
| 6 | Redaction of bot tokens and `/bot<token>/` URLs; token-safe errors; the API never returns the token or chat id | `app/core/logging.py`, tests in `tests/test_telegram_channel.py` |
| 7 | ADR 0015, threat model (row 13, row 1), SECURITY, README, architecture §6c, data model, `.env.example`, phase index, roadmap, this report | `docs/`, root files |

**Hooks into existing services.** The two hooks are additive, and each one catches its listener's exceptions:

* `IngestionService.add_alert_listener` is called on every alert transition.
* `OpportunityService.add_change_listener` is called after an evaluation that changed something. It receives items through `present()`, so a withheld net figure stays withheld.

`/system/info` now reports `telegram_alerts` as `active` or `disabled`, and the Settings page shows that status.

## 3. Design notes
* **When an opportunity is announced.** Only once it is ACTIVE by default, that is, confirmed by a second evaluation on newer snapshots. The rules are applied once per opportunity, at that moment. An "ended" message is sent only if the "new" message was actually delivered (`NOT_ANNOUNCED` otherwise).
* **Order of checks.** Mock in production, then the rules, then quiet hours (opportunities only), then the queue, then expiry, then the hourly cap, then the per-chat spacing. Every outcome is one audit row.
* **No forced writes from reads.** `GET /notifications/deliveries` merges stored rows with decisions waiting for the next flush. Writes stay on the ingestion flush schedule, so a serverless database can still scale to zero.
* **What is stored.** A SHA-256 of the text and a short title, not the text itself, and never Telegram's free-text `description`.
* **Messages.** Figures are rounded down and never overstated. Each message carries:
  * the net return and net profit, labelled projected from verified costs
  * the size and the amount paid
  * the first 8 characters of each counterparty's pseudonym, with its score
  * the data mode, the observation time and when the data goes stale (EAT)
  * any warnings, the id, and "Information only. Nothing is traded automatically."

## 4. Tests added
76 backend tests and 7 web tests:

* **`test_notification_domain.py` (26).** Each rule, exact thresholds, gross-only never announced (LIVE and MOCK), quiet hours across midnight and in local time, spacing and the per-minute window, the hourly cap and its exemptions, limits that cannot exceed Telegram's, retry delays, dedup keys, digest timing, message content, short pseudonyms only, the `[SIMULATION]` label, the length limit.
* **`test_notification_service.py` (22).** Exactly one "new" and at most one "ended" message; a suppressed opportunity produces no message and one audit row; a 30-opportunity burst against a cap of 5, with the gaps measured; 45 messages under the per-minute limit; CRITICAL exempt from the cap; retries with backoff and `retry_after`; bounded retries; non-retryable errors; an end without a start; **a hanging Telegram never blocks the hooks**; queue expiry; quiet hours; provider dedup; mock labelled and refused in production; switches; disabled; daily digest. Four pipeline tests go from real ingestion cycles through the real opportunity engine to `build_alert_service`, including a broken alert service that must not stop ingestion.
* **`test_telegram_channel.py` (21).** Request shape (POST, JSON, no query string); classification of 429 (with and without `retry_after`), 5xx, 400, 401, chat migration, `ok: false` and non-JSON; timeout and network errors not chained; redaction of tokens in URLs and free text, with ordinary text left alone; log records carry no token; configuration validation; status, deliveries and system info never contain the token or chat id.
* **`test_notification_database.py` (7, PostgreSQL).** Written once per key; newest first and filtered; constraints; digest figures and retention; the service writes every decision; no second digest after a restart; the migration; the deliveries API reading the audit log.
* **Web, `alerts.test.tsx` (7).** Rules and counters, decisions with outcome and reason, the filter through the API, the "off" state, provider alerts and degraded loading, the simulation label, axe (structure).

## 5. Verification (real results, 2026-12-24, Windows)

| Command | Result |
|---|---|
| `uv run ruff format --check .` | 116 files already formatted |
| `uv run ruff check .` | All checks passed |
| `uv run mypy` | Success: no issues found in 115 source files |
| `uv run pytest` with `TEST_DATABASE_URL` (local `wilsoft_quant_test`) | **444 passed**, 5 deselected (`live` marker), 0 skipped: every database test ran |
| `pnpm typecheck` | pass |
| `pnpm lint` | pass |
| `pnpm test` | **121 passed** (12 files) |
| `pnpm build` | success; 14 static routes, `/alerts` among them |

## 6. Live check: one real message (passed on the third attempt)
`uv run python -m scripts.telegram_test`, run with the operator's approval, using the token and chat id from the root `.env`. They were passed to each run only and not copied.

| Attempt (2026-12-24) | Result |
|---|---|
| 1 | `TELEGRAM_REJECTED`, HTTP 400 |
| 2, after the operator pressed Start | `TELEGRAM_REJECTED`, HTTP 400 |
| 3, after the operator opened `t.me/quantai_int_bot` and sent "hello" | **`SENT`, `message_id` 3, 14:51:38 UTC** |

**Diagnosis between attempts.** These were read-only calls that sent no message and printed only shapes, status and Telegram's short reason, never the values:

* `getMe` returned 200: the token is valid, and the bot is `@quantai_int_bot`.
* `getChat` for the configured id answered "Bad Request: chat not found".
* `getUpdates` returned no updates, and `getWebhookInfo` showed no webhook and nothing pending.

The earlier Start had not reached this bot. After the operator messaged it through its `t.me` link, `getUpdates` showed `/start` and `hello` from a private chat whose id **matches `TELEGRAM_CHAT_ID`**, and the send succeeded.

Lesson for the runbook: the bot must be started from the exact chat in `TELEGRAM_CHAT_ID`, best through `t.me/<bot username>`, before any alert can be delivered. A 400 "chat not found" means it was not.

Separately: the API reads `services/api/.env`, where the Telegram values are empty, not the root `.env`. To run alerts from the API, the values must be set in `services/api/.env` (or in the host environment).

## 7. Acceptance criteria

| Criterion | Status |
|---|---|
| One opportunity that passes the rules and limits produces exactly one "new" and at most one "ended" message; a suppressed one produces none (tested) | **Met.** Unit and pipeline tests. |
| Rate limits and the hourly cap hold under a burst (injected clock) | **Met.** A burst of 30 against a cap of 5, with gaps ≥ 3 s; 45 messages never above 20 in any minute. |
| A Telegram outage never blocks ingestion or the opportunity engine | **Met.** A hanging channel, hooks within 1 s, the queue full and recorded; a broken alert service does not stop cycles. |
| The bot token never appears in logs, errors or API responses (tested) | **Met.** Redaction, unchained errors, API responses. |
| Every send, suppression and failure is in the audit log | **Met**, PostgreSQL tests. Not audited: messages still queued at a crash. A clean stop records them as `SHUTDOWN_UNSENT`. |
| Mock alerts labelled; production refuses mock alerts | **Met.** |
| A real message delivered to the operator's test chat (manual) | **Met**: `message_id` 3, 2026-12-24 14:51:38 UTC (§6). |
| Full verification list passes | **Met** (§5). |

## 8. Known limitations
* **No opportunity alert can be sent yet.** Every route's tariffs are still unverified (ADR 0012 gate). This is by design.
* **Alerts need the API running continuously.** The always-on private host (Phase 05 plan §7) was not provisioned. It needs its own approval.
* **Single process, single chat.** The queue, limits and dedup memory are per process.
* **The real-browser audit was not repeated for `/alerts`.** It has jsdom axe checks only (structure, no contrast). The view uses the existing tokens and components.
* **Bot terms not reviewed.** The bot developer terms (https://telegram.org/tos/bot-developers) were not read.

## 9. Safety posture
* **Read-only towards every market.** No endpoint or provider changed its write capability. The only outbound write is a text message to one chat, and there is no inbound path from Telegram.
* **No unverified profit in a message.** A message claims a profit only for an opportunity whose net figure passed the gate.
* **No sensitive content.** Pseudonyms only, no secrets in messages, logs or responses, and mock data labelled and refused in production.
* **No new dependencies or infrastructure.** No new dependencies, no cloud resources, no `NEXT_PUBLIC_*` additions.

## 10. Readiness for the next phase
Phase 06 (paper trading and backtesting) does not depend on alert delivery. Before relying on alerts in practice:

1. Set the Telegram values in `services/api/.env` (or the host environment).
2. Verify the tariffs.
3. Approve and provision the always-on host.
