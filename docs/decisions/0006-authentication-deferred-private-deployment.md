# ADR 0006: Authentication deferred; private deployment only

**Date:** 2026-12-20 · **Status:** Accepted

## Context
Multi-user authentication belongs to Phase 10, but the application shows financial intelligence that must not be public.

## Decision
* No authentication in Phase 01.
* Compose binds every port to 127.0.0.1. The native default host is 127.0.0.1.
* `APP_ENV=production` refuses to start unless `PRIVATE_DEPLOYMENT_ACKNOWLEDGED=true`, and also requires a database, no mock data, no debug and https CORS origins.
* Any interim remote access must sit behind an access-controlled tunnel (e.g. Cloudflare Tunnel + Cloudflare Access) or a VPN.

### Prepared architecture for Phase 10
* Identity: OIDC (or Neon Auth / Better Auth if adopted, subject to its own ADR), with server-side sessions or short-lived JWTs validated by the API.
* Authorization: role-based (`owner`, `analyst`, `viewer`), checked in a FastAPI dependency on every `/api/v1` route; tenant scoping on all queries.
* Audit log of privileged actions, separate from application logs.

## Consequences
The app cannot be safely exposed on the internet until Phase 10 (or until an access proxy is in place).
