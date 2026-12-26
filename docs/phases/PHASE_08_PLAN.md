# Phase 08 Plan: AI-Powered Market Intelligence

| | |
|---|---|
| Status | **Approved 2026-12-26 and implemented** ([report](PHASE_08_IMPLEMENTATION_REPORT.md)). Operator choices: questions from the CLI only; OpenAI as the cloud provider. |
| Depends on | Phase 02–04 (data and views); Phase 07 optional (portfolio context) |
| UI section | `/ai` |
| Config already reserved | `AI_ENABLED`, `AI_PROVIDER`, `AI_MODEL`, `OLLAMA_BASE_URL`, cloud provider keys |
| Ends with | `docs/phases/PHASE_08_IMPLEMENTATION_REPORT.md` |

## 1. Goal
Help the operator understand the market faster: plain-language commentary on what changed, anomaly detection and answers to questions about the stored data. AI explains and flags; it **never** computes the financial numbers shown as fact and **never** executes actions.

## 2. Scope

**In scope**
* **Provider-agnostic AI service** behind an interface in `services/`, gated by `AI_ENABLED`. Local Ollama first (no data leaves the host); cloud providers only by explicit configuration and approval.
* **Anomaly detection (statistical, not LLM):** spread and price outliers, sudden liquidity drops, unusual merchant behaviour, provider instability, using robust statistics on stored snapshots. Deterministic and unit-tested.
* **Market commentary:** periodic summaries (e.g. per session or day) generated from structured facts the system already computed.
* **Ask the data:** questions answered with retrieval over structured, pre-computed facts (summaries, opportunities, anomalies), each answer citing the snapshot or record ids it used.
* `/ai` view showing commentary, anomalies and Q&A, always labelled *AI-generated*.

**Out of scope**
* Any action, order, ad change or alert suppression decided by a model.
* Model-generated prices, profits or balances presented as facts.
* Fine-tuning or training on user data.

## 3. Design outline
* **Facts in, words out.** The engine (Phase 03/07) computes every number. The model receives a structured fact sheet and may only restate those numbers; the output is checked so that every number it contains appears in the fact sheet, otherwise it is rejected or marked unverified.
* **Grounding and citations:** every statement links to its source records; answers without support say "not in the data".
* **Untrusted input:** provider data and any free text are treated as data, not instructions; the model has no tools that write anything.
* **Privacy:** only aggregated, pseudonymized data is sent to a model. Sending anything to a cloud provider requires `AI_PROVIDER` explicitly set to it and is visible in the UI.
* **Cost and safety limits:** per-day token/request caps, timeouts, and a kill switch (`AI_ENABLED=false`) that leaves every other feature working.
* **Evaluation:** a fixed evaluation set of fact sheets and questions with expected properties (no invented numbers, citations present, refusal when unsupported), run in tests against a recorded/fake model and manually against the real one.
* **Storage (migration):** `ai_outputs` (prompt version, model, fact-sheet hash, output, verification result) with retention; `anomalies` from the statistical detector.

## 4. Deliverables

| # | Deliverable |
|---|---|
| 1 | AI provider interface, Ollama adapter, optional cloud adapters (each verified in official docs, recorded in `docs/api/`) |
| 2 | Statistical anomaly detector with tests |
| 3 | Fact-sheet builder and number-verification guard |
| 4 | Commentary generation and grounded Q&A with citations |
| 5 | `/ai` view with labelling and source links |
| 6 | Evaluation set and results in the report |
| 7 | ADR (provider abstraction, data-sharing policy, guardrails), THREAT_MODEL (prompt injection, data leakage), README, report |

## 5. Safety and compliance constraints
* No write tools for any model; AI output cannot trigger alerts, trades or configuration changes.
* No secrets, nicknames or personal financial data in prompts.
* Output is labelled AI-generated and "not financial advice".

## 6. Acceptance criteria
- [ ] Any number in a model output that is not in its fact sheet is caught (tested with adversarial fake outputs).
- [ ] Disabling AI leaves every other feature unchanged (tested).
- [ ] No data is sent to a cloud provider unless explicitly configured (tested).
- [ ] Anomaly detector is deterministic and tested on synthetic and recorded data.
- [ ] Evaluation set passes its thresholds against the chosen model (recorded in the report).
- [ ] Full verification list passes.

## 7. Risks and open questions
* Local model quality on modest hardware; hosting Ollama on the always-on server may need more RAM than a free tier offers (measure first).
* Cloud model costs and data-processing terms: approval per provider.
* Hallucination risk is reduced, not eliminated: the number guard and citations are the control.

## 8. Cost
Ollama: free, hardware-bound. Cloud models: usage-billed, only with approval and caps.
