# ADR 0003: Decimal arithmetic and NUMERIC storage for financial values

**Date:** 2026-12-20 · **Status:** Accepted

## Context
Binary floating point cannot represent most decimal fractions (`0.1 + 0.2 != 0.3`). Arbitrage margins on USDT/UGX are often below 1 %, so representation error and careless rounding can flip a decision.

## Decision
`Decimal` everywhere in the backend, with a 34-digit context and traps. Floats are rejected at all entry points, including provider JSON (`parse_float=Decimal`). PostgreSQL `NUMERIC(p, s)` is used for storage, and decimals are serialized as strings in JSON. Rounding happens only at defined boundaries, using the policies in `docs/architecture/FINANCIAL_PRECISION.md`, with conservative (against-the-user) settlement rounding.

## Consequences
Slightly more verbose code, and clients must treat values as strings. Correctness is testable and auditable.

## Revisit when
Never for authoritative values. Display-only charting (Phase 04) may convert to numbers at the last moment.
