# ADR 0001: Modular monolith, no distributed infrastructure

**Date:** 2026-12-20 · **Status:** Accepted

## Context
Phase 01 needs a secure, testable foundation. The expected load is one operator plus a few polling jobs (Phase 02). Redis, Celery, Kafka and Kubernetes add operational cost and failure modes without a measured need.

## Decision
One FastAPI process (`services/api`) with internal layers (`api → services → providers → domain`, plus `database`), and one Next.js app (`apps/web`). PostgreSQL (Neon) is the only stateful dependency.

## Consequences
* Simple local development (native or Compose) and a single deploy unit per app.
* In-memory caches and rate limits are per process. Scaling out requires shared state.

## Revisit when
Measured ingestion or alert latency, or the need for multiple replicas, justifies a queue or cache. Record a new ADR with the numbers.
