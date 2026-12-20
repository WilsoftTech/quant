# ADR 0002: Provider abstraction, read-only contract, no silent fallback

**Date:** 2026-12-20 · **Status:** Accepted

## Context
Market data will come from several providers over time. Mock data is needed for development and tests. If mock data ever replaced live data unnoticed, the result could be real financial losses.

## Decision
* `MarketDataProvider` (`app/providers/base.py`) exposes only read operations: capabilities, supported pairs, payment methods, advertisements, market availability and health.
* Capabilities are declared statically with a verification status (`VERIFIED_LIVE`, `REQUIRES_AUTHENTICATION`, …). Only `VERIFIED_LIVE` (or `SIMULATED` for mock) capabilities are implemented.
* Exactly one active provider is chosen by configuration. The mock provider requires `MOCK_DATA_ENABLED=true` and is rejected in production.
* A failing provider produces structured errors / `UNAVAILABLE` states. **The registry never substitutes another provider.**
* Every payload carries `data_mode` and freshness.

## Consequences
* Outages are visible instead of hidden. The UI must handle `UNAVAILABLE`.
* Any future write capability (ad management, orders) needs a *separate* interface, an ADR and explicit human confirmation flows.

## Revisit when
Multi-provider aggregation is designed (Phase 03+). Aggregation must still label each value's source.
