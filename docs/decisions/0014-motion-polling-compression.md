# ADR 0014: Framer Motion only, polling instead of a push channel, gzip for large reads

**Date:** 2026-12-23 · **Status:** Accepted

## Context
The roadmap listed GSAP or Framer Motion for animation and allowed a push channel (SSE over GET) if polling proved insufficient. Phase 04 also added history responses of up to half a megabyte.

## Decision
* **Animation:** Framer Motion only (already a dependency since Phase 01). GSAP is not added. Motion is limited to orientation and state changes: the sidebar, the navigation and detail drawers, and panel entry. `MotionConfig reducedMotion="user"` and the global CSS rule turn it off under `prefers-reduced-motion: reduce`. Verified in a real browser: with reduced motion emulated, Framer Motion reports the preference and skips the animations.
* **No push channel.** The data a client could receive sooner changes only once per ingestion cycle: 30 s with the mock provider and about 78 s live (ADR 0007). Polling already matches that:
  * memory-served snapshots, ingestion status and opportunities every 15 s
  * aggregated history every 60 s
  * analytics and merchant grades every 5 min

  A push channel would add a long-lived connection per tab, reconnect logic and a proxy concern (Cloudflare Tunnel), all for under one cycle of latency.
* **Compression:** Starlette's `GZipMiddleware` with a 1 KB minimum compresses large responses. The 72 h, 5-minute aggregate for a cross-rail pair went from 527,846 bytes to 45,101 (−91 %). The middleware is the innermost one, so `X-Request-ID`, the security headers and rate limiting are unchanged, and small responses such as `/health` are not compressed. No response carries a secret, so BREACH-style compression attacks do not apply.

## Consequences
* One fewer dependency. Animation code stays small and auditable.
* An open Markets tab sends about 14 requests a minute in steady state, not counting the first load or refetches after a range or rail change:

  | Source | Requests | Interval | Per minute |
  |---|---|---|---|
  | Feed (`ingestionStatus`, `latestSnapshots`) | 2 | 15 s | 8 |
  | Shell status (`systemInfo`, `providerHealth`), on every page | 2 | 30 s | 4 |
  | Supported markets | 1 | 60 s | 1 |
  | Aggregate history | 1 | 60 s | 1 |
  | Merchant grades | 1 | 5 min | 0.2 |

  Without authentication the API stays private (ADR 0006), and per-process rate limiting covers this load.
* History endpoints hit the database at most once a minute per open Markets tab.

## Revisit when
* Ingestion runs faster than every 15 s, or alerts need sub-cycle delivery. Phase 05 sends alerts through Telegram, not the browser (ADR 0015).
* Many concurrent viewers (Phase 10) make polling load measurable. Measure before adding caching or SSE.
