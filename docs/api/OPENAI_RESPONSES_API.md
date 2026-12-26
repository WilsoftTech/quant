# OpenAI Responses API (cloud text model)

| | |
|---|---|
| Read on | 2026-12-26 |
| Used by | `services/api/app/providers/ai/openai.py` (Phase 08, [ADR 0020](../decisions/0020-ai-provider-data-sharing-and-guardrails.md)) |
| Approved by | The operator chose OpenAI as the cloud provider for Phase 08 on 2026-12-26, with their own key. |
| Live status | **Not tested.** Every test uses recorded responses. The first real call is the evaluation run in the Phase 08 report. |

## 1. Sources

`platform.openai.com/docs` redirects (301) to `developers.openai.com`. Pages read:

| Source | URL |
|---|---|
| Create a response | https://developers.openai.com/api/reference/resources/responses/methods/create |
| Chat Completions (compared, not used) | https://developers.openai.com/api/reference/resources/chat |
| Models | https://developers.openai.com/api/docs/models |
| Data controls ("your data") | https://developers.openai.com/api/docs/guides/your-data |
| Error codes | https://developers.openai.com/api/docs/guides/error-codes |

## 2. `POST https://api.openai.com/v1/responses`
* **Authentication:** `Authorization: Bearer <OPENAI_API_KEY>`, `Content-Type: application/json`.
* **Request fields used:**

  | Field | Documented | Sent |
  |---|---|---|
  | `model` | model id | `AI_MODEL` |
  | `instructions` | "A system (or developer) message inserted into the model's context" | the rules |
  | `input` | string or array of items | the fact sheet and task, as one string |
  | `max_output_tokens` | integer, minimum 16; includes visible output **and reasoning tokens** | `AI_MAX_OUTPUT_TOKENS` |
  | `store` | boolean, **default `true`** | **`false`**, always |
  | `temperature` | default 1; "omit temperature if your model and reasoning effort require the default" | **not sent** (per-model support is UNKNOWN) |
  | `tools`, `previous_response_id`, `reasoning`, `text` | optional | **not sent** |
* **Response:** `status` is one of `completed`, `failed`, `in_progress`, `cancelled`, `queued`, `incomplete` (`incomplete_details.reason`, e.g. `max_output_tokens`, `content_filter`). The text is in `output[]`: items of `type: "message"` carry `content[]` parts of `type: "output_text"` with `text`. `output_text` at the top level is documented as an SDK convenience, so the adapter joins the parts itself. `usage` has `input_tokens`, `output_tokens`, `total_tokens`.
* **Adapter rules:** only `status = completed` with at least one `output_text` part is a reply. `incomplete` is `AI_INCOMPLETE`. Anything else is `AI_INVALID_RESPONSE`.

## 3. Errors
* Body fields named by the error guide: `error.code`, `error.param`, `error.message`, `error.type`. The full schema is UNKNOWN. The adapter never stores or logs the body.
* Mapping: `401`/`403` → `AI_AUTHENTICATION`, `404` → `AI_MODEL_NOT_FOUND`, `429` (rate limits, and also spend, credit and quota limits, which retries do not fix) → `AI_RATE_LIMITED`, `5xx` → `AI_UNAVAILABLE`, other `4xx` → `AI_REQUEST_REJECTED`. **No automatic retry**: a failed call is recorded and counted.

## 4. Models
* On the models page (2026-12-26), the low-cost model is **`gpt-6-luna`** ($0.10 input / $0.50 output per million tokens, "Our most efficient model for focused, high-volume tasks"). `gpt-6.1-terra` costs $1 / $5.
* `gpt-5-mini`, `gpt-5-nano`, `gpt-4.1-mini`, `gpt-4.1-nano` and `gpt-4o-mini` are listed as deprecated.
* No default is assumed: `AI_MODEL` must be set.

## 5. Data controls
* "Data sent to the OpenAI API is not used to train or improve OpenAI models (unless you explicitly opt in)."
* Abuse-monitoring logs are kept for up to 30 days by default. `store` does not change that.
* Responses are stored as application state for 30 days unless `store` is `false`. The adapter always sends `false`.
* What is sent: aggregated, pseudonymised market facts only (ADR 0020 §2). No advertiser identity, balance, ledger entry or personal data.
