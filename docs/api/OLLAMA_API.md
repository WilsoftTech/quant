# Ollama chat API (local text model)

| | |
|---|---|
| Read on | 2026-12-26 |
| Used by | `services/api/app/providers/ai/ollama.py` (Phase 08, [ADR 0020](../decisions/0020-ai-provider-data-sharing-and-guardrails.md)) |
| Live status | **Not tested.** Ollama is not installed on the development machine. Every test uses recorded responses, and recorded tests are no evidence of live behaviour. |

## 1. Sources

| Source | URL |
|---|---|
| Chat endpoint (OpenAPI spec embedded in the page) | https://docs.ollama.com/api/chat |
| API overview, base URLs, cloud models | https://docs.ollama.com/api |
| API reference (GitHub) | https://github.com/ollama/ollama/blob/main/docs/api.md |
| Cloud models | https://docs.ollama.com/cloud |
| FAQ (bind address, disabling cloud features) | https://docs.ollama.com/faq.md |

## 2. `POST /api/chat`
* **Base URL:** `http://localhost:11434`. Ollama binds `127.0.0.1:11434` by default (`OLLAMA_HOST` changes it).
* **Request fields used:**

  | Field | Documented | Sent |
  |---|---|---|
  | `model` | string, required | `AI_MODEL` |
  | `messages` | array, required; each `role` (`system`, `user`, `assistant`, `tool`) and `content` | one `system` message (the rules) and one `user` message (fact sheet and task) |
  | `stream` | boolean, default `true` | `false` |
  | `options.temperature`, `options.seed`, `options.num_predict` | number; integer; "Maximum number of tokens to generate" | `0`, `1`, `AI_MAX_OUTPUT_TOKENS` |
  | `tools`, `format`, `think`, `keep_alive` | optional | **not sent** (no tools; model defaults) |
* **Response (non-streaming):** `model`, `created_at`, `message.role` (`assistant`), `message.content`, `done` (boolean), `done_reason` (e.g. `stop`, `length`), `prompt_eval_count` (input tokens), `eval_count` (output tokens), durations in nanoseconds.
* **Adapter rules:** a reply counts only when `done` is `true` and `message.content` is a string. `done_reason = length` is `AI_INCOMPLETE` (the output was cut). Token counts feed the daily caps.

## 3. Errors
* The general error body is **UNKNOWN** in the pages read (`{"error": "..."}` is common, but not confirmed for `/api/chat`). The adapter reads only the status code and never stores or logs the body.
* Mapping: `404` → `AI_MODEL_NOT_FOUND` (status for a missing chat model: UNKNOWN; 404 is documented for other model endpoints), `429` → `AI_RATE_LIMITED`, `5xx` (the FAQ documents `503` when overloaded) → `AI_UNAVAILABLE`, other `4xx` → `AI_REQUEST_REJECTED`, timeouts → `AI_TIMEOUT`.

## 4. Cloud models: data leaves the host
* A local server accepts `:cloud` models (for example `gemma4:cloud`). For those, "Inference runs in Ollama's cloud", and the local server handles authentication. **The prompt leaves the host.**
* **Controls.** The settings refuse any `AI_MODEL` whose tag is `cloud` or ends in `-cloud` (startup fails, tested), and the adapter refuses them again. On the Ollama server itself, set `OLLAMA_NO_CLOUD=1` (or `"disable_ollama_cloud": true` in `~/.ollama/server.json`) and restart. The server log then shows `Ollama cloud disabled: true`.
* `OLLAMA_BASE_URL` must be a loopback, private-network or link-local address (startup fails otherwise, tested), so the hosted API `https://ollama.com/api` cannot be configured as a "local" model.
