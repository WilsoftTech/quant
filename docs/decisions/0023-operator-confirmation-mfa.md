# ADR 0023: Operator authentication with MFA for merchant-action confirmations (interim, single operator)

**Date:** 2026-12-26 · **Status:** Accepted (with the operator's approval of Phase 09, 2026-12-26; option C)

## Context
[ADR 0022](0022-authorized-merchant-ad-management.md) lets the operator change their own Binance ads, one action at a time. The Phase 09 plan (§7.4) requires MFA in front of every confirmation, decided in an ADR. It offers three routes: pull the single-operator part of Phase 10 forward, put an access proxy with MFA in front, or something equivalent.

What exists today ([ADR 0006](0006-authentication-deferred-private-deployment.md), [ADR 0017](0017-simulation-control-surface.md)):
* The API is unauthenticated, GET-only and bound to localhost or a private tunnel.
* Every state change runs from an operator CLI on the host, attributed with `--by <name>`.

`--by` is an attribution, not authentication. Anyone with a shell on the host can pass any name.

## Options considered

| Option | For | Against |
|---|---|---|
| **A. Pull Phase 10 OIDC forward** (identity provider, sessions, roles) | The long-term design | Needs the first state-changing HTTP routes, CSRF protection, session handling and likely a hosted identity provider (a cloud resource, needs approval). A large new attack surface, built for one user. |
| **B. Web confirmation page behind an MFA access proxy** (e.g. Cloudflare Access) | Strong, phishing-resistant MFA is possible (WebAuthn) | Still adds a state-changing HTTP route to the API process, which ADR 0022 keeps free of the merchant module. Depends on an external service (approval). The proxy authenticates the network path, not the action. |
| **C. CLI confirmation with a per-action second factor** | No new HTTP surface. The merchant module stays out of the API process. No new dependency. Each action needs a fresh code. | Weaker than WebAuthn. A fully compromised host can capture both factors (residual risk below). |

## Decision: option C, until Phase 10
* **Where:** `confirm` and `send` exist only in the operator CLI (`scripts/merchant.py`) on the private host. No API route, scheduler, Telegram command or AI tool can reach them (tested by import and call-graph checks, as in ADR 0018).
* **Factor 1, possession of the host:**
  * a local account or SSH with key authentication only (no password logins);
  * the CLI refuses to run as root, and refuses when `APP_ENV` is not `production` or `development`.

  This is host configuration, recorded in the incident runbook, and not enforced by code.
* **Factor 2, per action: a passphrase plus TOTP.**
  * **The TOTP secret is enrolled once** (`merchant mfa enroll --by <name>`).
    * The CLI generates a 160-bit secret and shows the `otpauth://` URI once for an authenticator app.
    * It stores the secret encrypted with a key derived from an operator passphrase. The derivation is scrypt from `cryptography`, already a dependency, with n = 2^17, r = 8, p = 1 and a random salt. The passphrase is never stored.
    * Without the passphrase, the stored secret is useless, so a database dump or `.env` leak does not yield the second factor.
  * **Every `confirm` asks for the passphrase, a current 6-digit TOTP code, and, for a reprice, the new price typed again.** The typed price must equal the proposed `Decimal` exactly (ADR 0022 §3.2).
  * **The TOTP code** follows RFC 6238 (HMAC-SHA1, 30 s steps, ±1 step tolerance).
    * The code is implemented with the standard library (`hmac`, `hashlib`, `base64`), so no dependency is added, and tested against the RFC 6238 Appendix B vectors.
    * Codes are compared in constant time.
  * **Replay:**
    * the last accepted time step is stored per operator, and a code whose step is not newer is refused;
    * one code confirms exactly one action, bound to its id and body hash (ADR 0022 §3).
  * **Lockout:** after 5 failed attempts within 15 minutes, confirmation is refused for 15 minutes. Every failure is written to the audit log, with no codes or passphrases.
  * **Re-enrolment** needs the current passphrase and a valid code, or an explicit `mfa reset` that also sets the ADR 0022 kill switch. Every reset is audited.
* **Operator record:**
  * one enrolled operator (`operators` table: name, encrypted TOTP secret, salt, KDF parameters, last step, lockout state). It is append-only except for the counters;
  * `--by` must name the enrolled operator, so attribution becomes authenticated.
* **Settings:** none new beyond ADR 0022. `MERCHANT_ACTIONS_ENABLED=true` aborts startup of the CLI's send path unless an operator is enrolled.

## Consequences
* Confirmations are intentionally manual and local. The web UI can show pending actions and the audit log, but it cannot confirm them.
* **Residual risk:** an attacker with full control of the host (keylogger, memory access) can capture the passphrase and a code while the operator confirms. That attacker also holds the merchant key, so MFA does not protect against host compromise. The protections are the ADR 0022 guardrails (price band, step limit, daily cap, kill switch), Binance's own notifications, and the key-leak runbook. This is recorded in THREAT_MODEL.md on acceptance.
* TOTP can be phished in principle. With no web login, there is no page to phish it from.
* Phase 10 replaces this with real identity (OIDC with WebAuthn), and the CLI factor is retired or kept as step-up. ADR 0006's prepared architecture still holds.

## Approval
Accepted together with ADR 0022 when the operator approved Phase 09 on 2026-12-26. Choosing option A or B instead needs a superseding ADR, and option B also needs approval for the external service.

## Revisit when
* A second operator is needed (Phase 10).
* Confirmations must happen away from the host (for example on a phone). That needs option A or B, with WebAuthn.
