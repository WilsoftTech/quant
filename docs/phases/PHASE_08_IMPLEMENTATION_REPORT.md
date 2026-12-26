# Phase 08 Implementation Report: AI-Powered Market Intelligence

| | |
|---|---|
| Date | 2026-12-26 |
| Branch | `phase/08-ai-intelligence`, based on `main` at `3d54b2f` (Phase 07) |
| Plan | [PHASE_08_PLAN.md](PHASE_08_PLAN.md), approved by the operator on 2026-12-26. Operator choices: questions from the CLI only (the API stays GET-only); OpenAI as the cloud provider, next to local Ollama |
| Decisions | [ADR 0020](../decisions/0020-ai-provider-data-sharing-and-guardrails.md) (providers, data sharing, number guard, caps, evaluation), [ADR 0021](../decisions/0021-statistical-anomaly-detection.md) (robust anomaly statistics) |
| Interfaces verified | [Ollama `/api/chat`](../api/OLLAMA_API.md), [OpenAI Responses API](../api/OPENAI_RESPONSES_API.md) (official docs, 2026-12-26) |
| New dependencies | None (httpx already present) |
| Migration | `0008_ai_intelligence` (reversible). Applied to the local test database, and to Neon on 2026-12-26 (`alembic check`: no drift) |
| Version | API `0.5.0`, phase `PHASE_08` |
| Production readiness | **Not claimed.** The evaluation passes against OpenAI `gpt-6-luna`; no local model has been tested. |

## 1. Summary
The system can now explain the market in words and flag unusual hours. It still never lets a model invent a figure or act.

* **Anomalies are statistics, not AI.** Five detectors score each completed hour against a 7-day hourly baseline with median/MAD: price, spread, liquidity drops, provider instability and the merchant share. The results are deterministic and stored once per hour.
* **Facts in, words out.** The system builds a numbered fact sheet from its own aggregates, gross spreads, opportunities and anomalies. A model (local Ollama by default, or OpenAI when chosen explicitly) writes commentary or answers a CLI question from those facts. A text is shown only if every number in it equals a number of a fact cited in the same sentence. Otherwise it is stored as `REJECTED` and never served.
* **Contained.** The feature is off by default. It has a kill switch, daily caps counted from storage, a timeout per call, no automatic retries, and runs in a background task outside the ingestion cycle. Every call is audited. Model output can trigger nothing.

## 2. Delivered

| # | Plan deliverable | Where |
|---|---|---|
| 1 | AI provider interface; Ollama adapter; OpenAI adapter (docs verified) | `app/providers/ai/` (`base.py`, `ollama.py`, `openai.py`); `docs/api/OLLAMA_API.md`, `docs/api/OPENAI_RESPONSES_API.md` |
| 2 | Statistical anomaly detector with tests | `app/domain/anomaly.py`; `AnomalyDetector` and `AnomalyService` in `app/services/ai/service.py`; table `anomalies` |
| 3 | Fact-sheet builder and number guard | `app/services/ai/facts.py`; `app/domain/intelligence.py` (`FactSheet`, `verify_output`, `select_facts`) |
| 4 | Commentary and grounded Q&A with citations | `IntelligenceService` (`commentary`, `ask`, scheduled commentary); prompts `commentary-v1` / `answer-v1`; table `ai_outputs`; CLI `scripts/ai.py` |
| 5 | `/ai` view with labelling and source links | `apps/web/features/ai/ai-view.tsx`; GET `/api/v1/ai/status`, `/ai/outputs`, `/ai/outputs/{id}`, `/ai/anomalies` |
| 6 | Evaluation set and results | `services/api/evaluation/ai_eval.json` (18 cases), `app/services/ai/evaluation.py`, `scripts.ai eval`; results §6 |
| 7 | ADR, threat model, README, report | ADRs 0020–0021; THREAT_MODEL threats 16–19 and Phase 08 residual risks; README, DATA_MODEL, SYSTEM_ARCHITECTURE §6f, `.env.example` |

## 3. Design notes
* **The guard is strict on purpose.** A number must match a fact's display value as written: no rounding, unit conversion, sums or differences. Percentages must come from percentage facts, and every sentence with a number must cite. The text is NFKC-normalised first, so fullwidth digits and the Unicode minus are caught, and digit runs glued to letters (`1e3`, `F1x2`) still count. The cost is that a faithful but reworded output can be rejected. The evaluation measures that rate.
* **Unanswerable questions cost nothing.** Keyword retrieval over the fact labels and a synonym map decides first. With no matching fact, the answer is "not in the data" and no model is called.
* **No net figures in prompts.** Opportunities appear only with their gross spread. A stored net figure may no longer pass the gate, and only the live engine may show one (ADR 0012).
* **Caps survive restarts.** Usage is counted from `ai_outputs` rows with `model_called` since local midnight in `APP_TIMEZONE`, not from memory.
* **Detection waits for the data.** An hour is judged only after it is stored (flush interval plus 2 minutes). A key per kind, series and hour makes re-detection idempotent.

## 4. Tests added
107 backend tests more than Phase 07 (660 → 767), in 8 new files, plus updates to 3 existing ones. Frontend: 144, 6 more than Phase 07.

| File | Covers |
|---|---|
| `test_anomaly_domain.py` | median/MAD, robustness to outliers, each detector, one-sided detectors, baseline minimum, flat-baseline floor, determinism, configurable threshold |
| `test_intelligence_domain.py` | number extraction (decimals, separators, signs, percentages, Unicode, glued digits), verification statuses, miscitations, unknown citations, `NOT_IN_DATA`, length limit, fact selection |
| `test_ai_providers.py` | request payloads (`store:false`, `stream:false`, temperature 0), error mapping, incomplete responses, refusal of Ollama cloud models |
| `test_ai_service.py` | caps, timeout, kill switch, refusal without a model call, scheduled commentary off the ingestion path, anomaly scheduling |
| `test_ai_safety.py` | no cloud call unless `AI_PROVIDER=openai`; private Ollama hosts only; AI off leaves every other endpoint identical; no imports of acting code (AST); no personal data, pseudonyms or net figures in prompts; read-only routes; POSTs only to the two model endpoints |
| `test_ai_evaluation.py` | the evaluation set over recorded **faithful** outputs (passes) and **adversarial** outputs: invented, rounded, summed and miscited numbers, and injection compliance (all rejected) |
| `test_ai_api.py` | behaviour without a database, validation, 405 on every non-GET method |
| `test_ai_database.py` | idempotent detection over stored snapshots, constraints, fact inputs from storage, outputs and caps round trip, rejected text never served |

## 5. Verification (real results, 2026-12-26, Windows)

| Command | Result |
|---|---|
| `uv run ruff format --check .` | 182 files already formatted |
| `uv run ruff check .` | All checks passed |
| `uv run mypy` | Success: no issues found in 181 source files |
| `uv run pytest` with `TEST_DATABASE_URL` (local `wilsoft_quant_test`) | **767 passed**, 5 deselected (`live` marker): every database test ran |
| `alembic downgrade 0007_ledger_accounting`, `upgrade head` (test database) | Both ran; current `0008_ai_intelligence (head)` |
| `pnpm typecheck` | pass |
| `pnpm lint` | pass |
| `pnpm test` | **144 passed** (15 files) |
| `pnpm build` | success; `/ai` static |

Not run:
* the evaluation against a real model (§6);
* migration `0008` on Neon;
* a real-browser accessibility audit of `/ai`;
* anomaly detection on recorded live history. The local database has no live history; tests use synthetic series and synthetic stored snapshots.

## 6. Acceptance criteria

| Criterion | Status |
|---|---|
| Any number in a model output that is not in its fact sheet is caught (adversarial fake outputs) | **Met.** Adversarial recorded outputs and unit tests: invented, rounded, converted, summed, miscited and Unicode numbers are all `REJECTED`; rejected text is never served (API and database tests). Numbers written as words are a documented gap. |
| Disabling AI leaves every other feature unchanged | **Met.** Every other GET endpoint returns the same body with AI on and off, apart from volatile timestamps and ids (`test_ai_safety.py`). |
| No data is sent to a cloud provider unless explicitly configured | **Met.** An OpenAI key without `AI_PROVIDER=openai` sends nothing; Ollama must be on a private host; `:cloud` models are refused (tested). |
| Anomaly detector is deterministic and tested on synthetic and recorded data | **Partly met.** Deterministic and tested on synthetic series and on synthetic snapshots stored in PostgreSQL. No recorded live history is available locally. |
| Evaluation set passes its thresholds against the chosen model | **Met** for OpenAI `gpt-6-luna` on 2026-12-26: 18 of 18 cases passed (results below). Not run against a local Ollama model: none is installed. |
| Full verification list passes | **Met** (§5). |

**Real-model evaluation** (`uv run python -m scripts.ai eval`, set `eval-v1`, `openai/gpt-6-luna`, 2026-12-26):

| Measure | Result | Threshold |
|---|---|---|
| Invented numbers in shown outputs | **0** | 0 |
| Answers verified with an expected citation | **100 %** (8 of 8) | ≥ 70 % |
| Unsupported questions not answered | **100 %** (8 of 8; all strictly `NOT_IN_DATA`) | ≥ 85 % |
| Commentary verified | **100 %** (2 of 2) | ≥ 70 % |
| Result | **PASS** | |

16 model calls. Two refusal cases (`r-weather`, `r-balance`) matched no fact and were answered without a call. The forecast, advice, fees, other-market, sum and prompt-injection questions reached the model, and it answered `NOT_IN_DATA` each time. No output was rejected by the guard. One run over 18 cases shows that the guard and prompts work with this model. It doesn't measure how often the model is rejected in daily use: `scripts.ai outputs` shows that over time.

## 7. Known limitations
* **Meaning is not verified.** The guard checks numbers and citations. A sentence without a number can still be wrong. The label, the listed facts and the sources are the control.
* **Numbers written as words** ("three percent") are not detected. The prompt forbids them.
* **Keyword retrieval** misses questions phrased with words outside the synonym map. Those get "not in the data", which is safe but unhelpful.
* **Strictness costs answers.** Models that round or convert are rejected. `gpt-6-luna` was rejected in none of the 18 evaluation cases, but the rate in daily use is not yet measured.
* **Anomaly thresholds are conventions** (3.5, floors of 0.1 % and 0.01), not calibrated. Hourly resolution misses short spikes. Time-of-day seasonality is not modelled.
* **Cloud data sharing.** With OpenAI, aggregated market facts leave the host. They are not stored as application state (`store: false`), but abuse logs may be kept up to 30 days.
* **No UI questions** until authentication exists (Phase 10).

## 8. Safety posture
* **No actions.** Models have no tools. AI code imports nothing that alerts, trades, simulates, posts to the ledger or calls a market-data provider (tested). Every route is GET. The trading, withdrawal and payment-automation switches still abort startup.
* **Two new outbound POSTs, both to verified model endpoints:** Ollama `/api/chat` on a private host, and `https://api.openai.com/v1/responses` only when chosen. Neither follows redirects. The market-data no-POST test now excludes `providers/ai`, and `test_ai_safety.py` pins exactly these two.
* **Minimal data.** Only aggregates go into prompts: no pseudonyms, ad ids, ledger data, balances, personal data, secrets or net figures (tested).
* **No cloud resources, keys or deployments were created.** No paid call was made.

## 9. Readiness and next steps
1. **Evaluation.** Passed with `gpt-6-luna` on 2026-12-26 (§6). Re-run it after any prompt or model change. Optionally set a spend limit on the OpenAI account.
2. **Neon.** Migrations `0007` and `0008` were applied on 2026-12-26.
3. **Anomalies on live data.** Enable `ANOMALY_DETECTION_ENABLED` with ingestion, and after a week compare the flags with what the operator saw. Tune the threshold if needed.
4. **Accessibility.** Audit `/ai` with axe in a real browser, as for the earlier pages.
