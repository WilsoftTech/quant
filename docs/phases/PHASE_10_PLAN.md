# Phase 10 Plan: Multi-User SaaS Commercialization

| | |
|---|---|
| Status | **Planned, not approved.** |
| Depends on | Phases 02–05 at minimum (product value); Phases 06–09 optional per plan |
| Prepared by | [ADR 0006](../decisions/0006-authentication-deferred-private-deployment.md) (authentication architecture) |
| Ends with | `docs/phases/PHASE_10_IMPLEMENTATION_REPORT.md` |

## 1. Goal
Turn the private operator tool into a paid, multi-user product that is secure by default, isolates every customer's data, and is legally allowed to show the data it shows.

## 2. Scope

**In scope**
* **Authentication:** OIDC or an adopted auth service (ADR 0006 lists the options; final choice by ADR), MFA, session management, account recovery.
* **Authorization:** roles (`owner`, `analyst`, `viewer`) checked in a FastAPI dependency on every `/api/v1` route; deny by default.
* **Tenancy:** `tenant_id` on every tenant-owned table, enforced in queries and, preferably, with PostgreSQL row-level security as a second layer. Shared market data (snapshots) stays global and read-only.
* **Subscriptions and billing:** plans, trials, entitlements (which features and alert volumes each plan gets), invoices. Payment provider chosen by ADR (must support the target market, e.g. UGX and mobile money).
* **Productisation of earlier phases:** per-user alert rules and Telegram linking (Phase 05), per-tenant portfolios and ledgers (Phase 07), per-tenant AI caps (Phase 08). Phase 09 merchant automation only per tenant with its own credentials, confirmation and review.
* **Operations:** production deployment, multiple API instances (shared rate-limit store, single ingestion leader per ADR 0007 revisit), backups and restore drills, monitoring and alerting, status page, incident runbook, SLOs.
* **Legal:** terms of service, privacy policy, data-processing records, cookie policy, data-subject requests, disclaimers.

**Out of scope**
* Features not delivered by earlier phases.
* Any relaxation of the trading/withdrawal/payment prohibitions.

## 3. Hard gate: data rights
**Before any paying user sees Binance-derived data**, the Binance data-usage and redistribution terms must be reviewed and, if unclear, confirmed in writing by Binance (feasibility report §8, ADR 0008). If redistribution is not permitted, the product must change (e.g. users bring their own access, or only derived analytics are shown) before launch. This gate cannot be waived by configuration.

## 4. Design outline
* Every request carries an authenticated principal and tenant; the API refuses requests without them (except `/health`, `/ready` and auth endpoints).
* Audit log of privileged actions (sign-in, role change, billing change, credential change), separate from application logs.
* Per-tenant secrets (Telegram, Binance read-only keys) encrypted at rest with envelope encryption; never returned by the API after creation.
* Rate limiting per user and per tenant in a shared store (replaces the per-process limiter; ADR).
* CORS with credentials only for the exact web origin; CSRF protection for cookie sessions.
* Uganda's Data Protection and Privacy Act, 2019 and any other applicable law: registration and obligations reviewed by counsel.

## 5. Deliverables

| # | Deliverable |
|---|---|
| 1 | Data-rights review outcome (§3), recorded |
| 2 | Authentication, MFA, sessions; authorization dependency on all routes |
| 3 | Tenancy model, migrations, row-level security, cross-tenant tests |
| 4 | Plans, billing integration, entitlements |
| 5 | Multi-instance readiness: shared rate limit, ingestion leader election |
| 6 | Production deployment with backups, monitoring, runbooks |
| 7 | Legal documents and in-product disclaimers |
| 8 | External penetration test and fixes |
| 9 | ADRs (auth provider, tenancy, billing provider, rate-limit store, leader election), THREAT_MODEL rewrite, SECURITY, README, report |

## 6. Acceptance criteria
- [ ] No route except health/readiness/auth is reachable without authentication (tested by enumerating routes).
- [ ] A user can never read or change another tenant's data (automated cross-tenant tests on every endpoint, plus RLS tests).
- [ ] Entitlements are enforced server-side.
- [ ] Two API instances run without double ingestion or rate-limit bypass (tested).
- [ ] Backup restore drill completed and timed.
- [ ] Penetration test findings resolved or accepted in writing.
- [ ] Data-rights gate (§3) passed.
- [ ] Full verification list passes.

## 7. Risks and open questions
* Data-rights outcome may change the product (§3).
* Payment provider availability and fees for UGX/mobile money: **UNKNOWN**, to be researched.
* Operating costs grow with users (database, hosting, AI); pricing must cover them. A cost model goes into the report.
* Regulatory position of a paid crypto market-intelligence service in Uganda: legal review required.

## 8. Cost
First phase with material recurring costs (hosting, database tier, billing fees, monitoring, pen test). Each requires approval with an estimate.
