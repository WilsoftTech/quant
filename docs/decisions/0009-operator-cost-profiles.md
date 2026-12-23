# ADR 0009: Operator cost profiles as a reviewed TOML file

**Date:** 2026-12-20 · **Status:** Superseded by [ADR 0012](0012-verified-tariffs-and-profitability-gate.md) (2026-12-21)

## Context
A spread is not a profit. Whether a cycle makes money depends on the Binance P2P fees for the operator's account, the send and receive charges of each mobile-money or bank rail, the cost of moving money between rails, per-transaction limits and settlement times. None of these values is published in a form the system can verify automatically. AGENTS.md forbids hard-coded real tariffs and invented provider capabilities: an unknown value must stay `UNKNOWN`. The API is GET-only, so costs cannot be edited through it.

## Decision
* **Format:** costs live in one operator-maintained TOML file (`COST_PROFILE_PATH`), parsed with `tomllib` and `parse_float=Decimal` (no float ever touches a tariff). The schema is `CostProfile` in `app/domain/costs.py`. `cost_profiles/example.toml` documents the format with clearly **fictitious** values; real files are named `*.local.toml` and are git-ignored.
* **Required metadata:** `version`, `source` (where the numbers come from) and `as_of` (when they were checked), plus the `asset`/`fiat` pair, which must match the configured pair.
* **Unknown is a value:** every cost may be omitted or written as `"UNKNOWN"`; both mean unknown. Unknown costs are listed by the API (`/api/v1/cost-profile`) and any cycle that touches one is reported **gross only**: no net profit is computed or claimed. With no profile configured at all, everything is unknown.
* **Fee schedules:** a fee is `fixed + ratio × amount`, optionally tiered by amount (the tier's fixed charge is added) and clamped to `min`/`max`. An amount above the last tier has an unknown fee rather than an extrapolated one.
* **Fail closed:** a configured file that is missing, unparsable, invalid or for another pair stops start-up. A typo never silently turns into "no costs".
* **Provenance:** the SHA-256 of the exact file bytes is recorded in `cost_profiles` at start-up, and each opportunity stores the version and hash it was computed with. Changing the file requires a restart, so one process never mixes two profiles.

## Consequences
* Net profitability is only as good as the operator's tariffs, and the UI says so (source, as-of date and the list of unknown items are shown next to the opportunities).
* Updating a tariff is a reviewed file edit plus a restart, not an API call: there is still no mutation endpoint.
* Until the operator supplies a profile, the engine reports gross spreads only. This is the intended safe default.

## Revisit when
* Tariffs change often enough that a restart per change is a burden (then consider a database table with an audit trail, behind authentication: Phase 10).
* A provider publishes fees through a documented, verifiable interface.
