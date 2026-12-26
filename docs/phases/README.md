# Phases

Wilsoft Quant is built in ten phases ([ROADMAP.md](../../ROADMAP.md)). Each phase has a **plan** written before it starts and an **implementation report** written when it ends.

## Index

| # | Phase | Plan | Report | Status |
|---|---|---|---|---|
| 01 | Project foundation and Binance API feasibility testing | ROADMAP.md | [Report](PHASE_01_IMPLEMENTATION_REPORT.md) | Complete, with conditions |
| 02 | Live P2P market-data collection | ROADMAP.md (*Phase 02 deliverables*) | [Report](PHASE_02_IMPLEMENTATION_REPORT.md) | Complete |
| 03 | Arbitrage and profitability engine | [Plan](PHASE_03_PLAN.md) | [Report](PHASE_03_IMPLEMENTATION_REPORT.md) | Implemented, with conditions (limit unit unverified) |
| 03A | Verified cost profiles and profitability safety | Operator brief | [Report](PHASE_03A_IMPLEMENTATION_REPORT.md) | Implemented; net profit blocked until tariffs are verified |
| 04 | Premium real-time trading dashboard | [Plan](PHASE_04_PLAN.md) | [Report](PHASE_04_IMPLEMENTATION_REPORT.md) | Implemented (CoinGecko deferred; screen-reader and physical-phone checks outstanding) |
| 05 | Telegram opportunity alerts | [Plan](PHASE_05_PLAN.md) | [Report](PHASE_05_IMPLEMENTATION_REPORT.md) | Implemented (opportunity alerts gated on verified tariffs; always-on host not provisioned) |
| 06 | Paper trading and strategy backtesting | [Plan](PHASE_06_PLAN.md) | [Report](PHASE_06_IMPLEMENTATION_REPORT.md) | Implemented (no trade possible until tariffs are verified; several-day forward run outstanding) |
| 07 | Portfolio management and double-entry accounting | [Plan](PHASE_07_PLAN.md) | [Report](PHASE_07_IMPLEMENTATION_REPORT.md) | Implemented (live Binance sync and a month of real reconciliation outstanding: no key or statement samples) |
| 08 | AI-powered market intelligence | [Plan](PHASE_08_PLAN.md) | [Report](PHASE_08_IMPLEMENTATION_REPORT.md) | Implemented (evaluation passed with OpenAI `gpt-6-luna`; no local model tested) |
| 09 | Merchant management and authorized automation | [Plan](PHASE_09_PLAN.md) | [Report](PHASE_09_IMPLEMENTATION_REPORT.md) | Mock-only build complete 2026-12-26. Live sending impossible in code until every ADR 0022 §9 gate is met |
| 10 | Multi-user SaaS commercialization | [Plan](PHASE_10_PLAN.md) | | Planned |

## Lifecycle of a phase
1. **Plan.** `PHASE_NN_PLAN.md` states the goal, scope and out-of-scope, design outline, deliverables, safety constraints, acceptance criteria, prerequisites, risks, ADRs to write and cost. A plan is a proposal: it does not authorise any work.
2. **Approval.** The operator approves the phase explicitly (AGENTS.md §1). Dependencies beyond the phase's needs, cloud resources, API keys and paid services each need their own approval.
3. **Build.** Changes ship with their tests; significant decisions become ADRs in `docs/decisions/`; `CURRENT_PHASE` in `services/api/app/core/config.py` is updated.
4. **Report.** `PHASE_NN_IMPLEMENTATION_REPORT.md` lists what was delivered, the commands actually run with their real results, what was not verified, known limitations and readiness for the next phase (AGENTS.md §7).

## Rules that apply to every phase
* The read-only posture and the prohibitions in AGENTS.md §3 hold in every phase. Two exceptions are planned, and each needs an operator-approved rule change and an ADR first: signed read-only GET requests for account history (Phase 07: approved 2026-12-25, [ADR 0018](../decisions/0018-signed-read-only-account-history-and-ledger.md)), and ad management (Phase 09). Phase 09 is limited to documented ad-management endpoints with per-action human confirmation, and it requires a superseding ADR first. Withdrawals, transfers, escrow release and payment automation stay forbidden in all phases.
* Decimal only, conservative rounding, NUMERIC storage (AGENTS.md §4).
* No invented provider capabilities: anything not verified in official documentation is `UNKNOWN` and recorded in `docs/api/`.
* Every market-derived output carries its data mode (`LIVE`, `MOCK`, `PAPER`) and freshness.
* A plan's acceptance criteria are either met in the report or explicitly documented as blocked.

## Cross-phase gates

| Gate | Needed before | Source |
|---|---|---|
| Binance data-usage and redistribution terms reviewed | Extending retention (06), any third-party access, Phase 10 launch | Feasibility §8, ADR 0008 |
| Limit unit of `minTransAmount` / `maxTransAmount` verified | Relying on limits as authoritative (Phase 03 sizes with them but flags `LIMIT_UNIT_UNVERIFIED`) | Feasibility §3, §14 |
| Every charge on a route verified, plus an approved settlement profile | Any net profit figure, including Phase 05 alerts and Phase 06 results | ADR 0012 |
| Always-on private host (approved) + reachability check from it | Phase 05 alerts in practice | Phase 05 plan |
| Read-only, IP-restricted Binance API key | Phase 07 live sync (the code is built) | ROADMAP.md, ADR 0018 |
| Superseding ADR, merchant account, MFA, legal review | Phase 09 | Phase 09 plan |
| Authentication, tenancy, pen test | Any public exposure / Phase 10 | ADR 0006 |
