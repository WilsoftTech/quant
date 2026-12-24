# Telegram Bot API: verified interface for alert delivery

| | |
|---|---|
| **Verification date** | 2026-12-24 (documentation read; live `sendMessage` verified, §7) |
| **Prepared for** | Wilsoft Quant, Phase 05 (Telegram opportunity alerts) |
| **API version read** | "Bot API 10.5" (page header, dated November 22, 2026) |
| **Use** | One method, `sendMessage`, to one configured chat. Outbound only: no webhook, no `getUpdates`, no inbound commands. |

## 1. Sources consulted

| Source | URL | Result |
|---|---|---|
| Bot API reference | https://core.telegram.org/bots/api | Read: *Authorizing your bot*, *Making requests*, *sendMessage*, *ResponseParameters*, *LinkPreviewOptions* (the last one only in summary). The page is very long, and other sections were not read. |
| Bots FAQ | https://core.telegram.org/bots/faq | Read in full, including *My bot is hitting limits, how do I avoid this?* |
| Bot developer terms | https://telegram.org/tos/bot-developers | **Not reviewed** (see §6). |

## 2. Request format (VERIFIED_DOCS)

* "All queries to the Telegram Bot API must be served over HTTPS and need to be presented in this form: `https://api.telegram.org/bot<token>/METHOD_NAME`."
* "We support **GET** and **POST** HTTP methods." Parameters may be passed as a query string, form-urlencoded, `application/json` ("except for uploading files") or multipart.
* "All queries must be made using UTF-8."

**Our use:** `POST https://api.telegram.org/bot<token>/sendMessage` with an `application/json` body. POST keeps the message text out of URLs. The token sits in the path, so the URL itself is a secret: it is never logged (§5).

## 3. Response format (VERIFIED_DOCS)

* The response "always has a Boolean field 'ok'". On success, the result is in `result`. On failure, `ok` is false and "the error is explained in the 'description'".
* "An Integer 'error_code' field is also returned, but its contents are subject to change in the future." **The docs list no error-code values.**
* `parameters` (ResponseParameters, optional) "can help to automatically handle the error":
  * `retry_after`: "In case of exceeding flood control, the number of seconds left to wait before the request can be repeated."
  * `migrate_to_chat_id`: "The group has been migrated to a supergroup with the specified identifier."

**Our classification.** The docs don't define error codes, so the HTTP status decides:

| Condition | Treatment |
|---|---|
| 2xx and `ok: true` | Sent |
| 429, or `parameters.retry_after` present | Retryable: wait `retry_after` (capped), then retry |
| 5xx, timeout, connection error | Retryable, with exponential backoff |
| 400, 401, 403, 404 and other 4xx | Not retried. Recorded as failed, with the HTTP status. |
| `parameters.migrate_to_chat_id` present | Not retried. The operator must update `TELEGRAM_CHAT_ID`. |
| A body that is not JSON, or has no `ok` field | Not retried (`TELEGRAM_INVALID_RESPONSE`) |

The Telegram `description` is free text from a third party. It is not stored or logged, because it could echo request content.

## 4. `sendMessage` (VERIFIED_DOCS)

* "Use this method to send text messages. On success, the sent Message is returned."
* `chat_id` (Integer or String): "required unless the message is sent as an ephemeral reply to a callback query". We always send it.
* `text`: "Text of the message to be sent, 1-4096 characters after entities parsing."
* `parse_mode` (optional): MarkdownV2, HTML or Markdown (legacy). **Not used.** Messages are plain text, so nothing needs escaping and no formatting can be injected.
* `link_preview_options` (optional, LinkPreviewOptions with `is_disabled`; field wording read only in summary). **Sent as `{"is_disabled": true}`.** Messages carry no links anyway.
* `disable_notification` (optional): "Sends the message silently." Used for warnings during quiet hours (§6 of the plan, see ADR 0015).

**Our limit:** messages are truncated to 4000 characters, which stays under 4096.

## 5. Authentication and the token (VERIFIED_DOCS)

* "The token looks something like `123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11`". The docs give no formal grammar.
* **Handling:** `TELEGRAM_BOT_TOKEN` is a `SecretStr`. The log redaction filter removes any `bot<digits>:<secret>` URL segment and any free-standing token-shaped string (`<6 to 12 digits>:<30 or more of [A-Za-z0-9_-]>`). It is never returned by the API, and it never goes in an error message or the audit log.
* The only host contacted is `api.telegram.org` (allow-listed in code).

## 6. Rate limits and cost (VERIFIED_DOCS, FAQ)

* "In a single chat, avoid sending more than one message per second. We may allow short bursts that go over this limit, but eventually you'll begin receiving 429 errors."
* "In a group, bots are not be able to send more than 20 messages per minute." (sic)
* Bulk: "not able to broadcast more than about 30 messages per second, unless they enable paid broadcasts". This doesn't apply here, because we send to one chat.
* Cost: "By default, bots are able to message their users **at no cost**." Paid broadcasts (0.1 Stars per message above the free rate) are not used.

**Our limits, stricter than the published ones:** at most 1 message every 3 seconds and 20 a minute (the group limit, applied even to a private chat), plus an operator hourly cap (`TELEGRAM_MAX_MESSAGES_PER_HOUR`, default 20).

**Not reviewed:** the bot developer terms (https://telegram.org/tos/bot-developers). Messages contain market figures and pseudonyms only, never personal data. Review the terms before any multi-user use (Phase 10).

## 7. Live verification

**VERIFIED_LIVE 2026-12-24:** `sendMessage` to the operator's private chat returned `ok` with `message_id` 3 (Phase 05 report §6). Observed behaviour: until the bot has been started from a chat, `sendMessage` and `getChat` to that chat return HTTP 400 "Bad Request: chat not found", which we classify as `TELEGRAM_REJECTED` (not retried).

## 8. Unknowns

| Item | Status |
|---|---|
| Error-code values | UNKNOWN (the docs say their contents "are subject to change") |
| Exact burst allowance above 1 message per second | UNKNOWN ("short bursts") |
| Bot developer terms | Not reviewed |
