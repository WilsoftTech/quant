# ADR 0005: psycopg 3, synchronous engine, Neon pooled/direct URLs

**Date:** 2026-12-20 · **Status:** Accepted

## Context
Neon offers a pooled endpoint (PgBouncer, transaction mode) and a direct endpoint. The development machine is Windows, where psycopg's async mode cannot run on the default Proactor event loop. Phase 01 database work is tiny (pings, health records).

## Decision
* Driver: psycopg 3 (`postgresql+psycopg://`). `postgres://` and `postgresql://` URLs are normalized.
* SQLAlchemy 2 **synchronous** engine, called from async routes through `anyio.to_thread`.
* `DATABASE_URL` = Neon **pooled** URL for the app, with `prepare_threshold=None` (no server-side prepared statements, which are unsafe with transaction pooling), `pool_pre_ping`, `pool_recycle=300` and a connect timeout.
* `DIRECT_DATABASE_URL` = Neon **direct** URL for Alembic.
* Transactions are explicit units of work (`Database.transaction()` commits or rolls back).

## Consequences
Works identically on Windows, Linux and in CI. The thread pool limits throughput, which is acceptable now.

## Revisit when
Phase 02 ingestion needs high-concurrency writes. Options then: async psycopg with a selector event loop on Windows, or asyncpg.
