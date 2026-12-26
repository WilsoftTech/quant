# ADR 0020: AI providers, data sharing and guardrails

**Date:** 2026-12-26 · **Status:** Accepted

## Context
Phase 08 adds plain-language market commentary and answers to questions about the stored data. Language models produce fluent text and also invent numbers. In a system that never overstates a profit (ADR 0003, ADR 0012), a made-up spread or price shown as fact is the main risk. A second risk is data leaving the operator's host: prompts sent to a cloud provider are processed and logged there.

The plan (PHASE_08_PLAN.md) puts local Ollama first and allows cloud providers only by explicit configuration and approval. On 2026-12-26 the operator chose **CLI-only questions** (the API stays GET-only) and approved **OpenAI** as the cloud provider, with their own key. Ollama is not installed on the development machine.

## Decision
1. **Provider interface.** `TextModel` in `app/providers/ai/`: one prompt in, one text out. It has no tools, no streaming and no state. Two adapters exist, each verified in its official docs:
   * `ollama` (default): `POST /api/chat` ([docs/api/OLLAMA_API.md](../api/OLLAMA_API.md)). `OLLAMA_BASE_URL` must be loopback, private-network or link-local, and models tagged `:cloud` / `-cloud` are refused at startup. A local server forwards those to Ollama's cloud.
   * `openai`: `POST https://api.openai.com/v1/responses` with `store: false` ([docs/api/OPENAI_RESPONSES_API.md](../api/OPENAI_RESPONSES_API.md)). It is used only when `AI_PROVIDER=openai` is set. A key in the environment alone selects nothing.

   Model calls use their own HTTP client that follows no redirects, separate from market data and alerts. No other provider is added without a new docs check and approval.
2. **Data sharing.** A model only ever receives a **fact sheet** built by `app/services/ai/facts.py`:
   * **In:** aggregated market figures per rail (latest and average best price, visible quantity, polling uptime), gross spreads per rail pair, open opportunities (gross spread, state and label), anomalies and provider-alert counts.
   * **Never in:** advertiser keys or nicknames, advertisement ids, the ledger, balances or any personal data, secrets, and **net profit figures**. A stored net figure may no longer pass the gate, and only the live engine may show one (ADR 0012).

   The status endpoint and the `/ai` view show whether prompts go to a local or a cloud host, and which host.
3. **Facts in, words out: the number guard.** Every fact has an id and a display value, already rounded so the model never needs to round. `verify_output` accepts a text only if:
   * every number in it equals a number of a fact **cited in the same sentence** (percentages only from percentage facts);
   * every citation names a fact of the sheet;
   * at least one fact is cited.

   Otherwise the output is `REJECTED`. It is stored for audit, but the API never returns its text. `NOT_IN_DATA`, on its own, is a valid answer. Digit runs glued to letters (`1e3`) count as numbers. Numbers written in words are a known gap: the prompt forbids them.
4. **Grounded answers.** A question is matched to facts by keywords (`select_facts`). With no match, the answer is "not in the data" and **no model is called**. With a match, only the matched facts are sent. The question is normalised, limited to 500 characters and fenced. The fence markers are stripped from it, and the rules say the facts and the question are data, not instructions.
5. **No actions.** AI output is stored and shown. It cannot trigger an alert, a trade, an opportunity change or a configuration change. The AI package imports no alerting, simulation, ledger, cost-review or market-data provider code (tested). Questions are asked through `scripts/ai.py`. The API gains GET routes only.
6. **Limits and kill switch.**
   * `AI_ENABLED=false` (the default) builds no model and no client, registers no listener, and leaves every other endpoint byte-for-byte the same (tested).
   * Daily caps (`AI_MAX_REQUESTS_PER_DAY`, `AI_MAX_TOKENS_PER_DAY`, operator time zone) are counted from stored outputs, so a restart keeps them.
   * Every call has `AI_REQUEST_TIMEOUT_SECONDS` plus a hard margin. There is no automatic retry.
   * Scheduled commentary runs in a background task, never inside the ingestion cycle.
7. **Audit.** `ai_outputs` stores every call: prompt version, provider, model, local or cloud, fact sheet and its SHA-256, output, verification, tokens, latency and error code. It is purged after `AI_OUTPUT_RETENTION_DAYS`. Prompt text changes need a new prompt version.
8. **Evaluation.** A fixed set (`services/api/evaluation/ai_eval.json`): 2 commentary, 8 answerable and 8 unanswerable or adversarial cases. It runs on recorded outputs in tests, and on the real model with `python -m scripts.ai eval`. The thresholds:
   * 0 invented numbers in shown outputs;
   * ≥ 70 % of answers verified with an expected citation;
   * ≥ 85 % of unsupported questions not answered;
   * ≥ 70 % of commentary verified.

## Consequences
* Hallucinated figures are reduced to "not shown", not eliminated: a model can still write a misleading sentence without a number. Citations and the AI label are the control for that.
* Strictness costs answers. A model that rounds, converts or adds numbers is rejected. The evaluation measures how often.
* With `AI_PROVIDER=openai`, aggregated market facts leave the host. They are processed under OpenAI's API data terms: no training by default, abuse logs for up to 30 days, nothing stored as application state with `store: false`.
* Questions from the web UI are not possible until authentication exists (Phase 10).

## Revisit when
* Authentication exists: questions from the UI, as one capped POST route with its own review.
* Another provider is wanted: verify its docs, record it in `docs/api/`, and get the operator's approval.
* Evaluation results show the guard rejecting most faithful outputs, or models start writing numbers in words.
