"""Time-based one-time passwords, RFC 6238 (HOTP of RFC 4226 over 30-second steps).

Standard library only (ADR 0023: no new dependency). Used for the operator's second factor on
merchant-action confirmations. HMAC here authenticates the operator; it never signs a request.

Verification returns the matched time step, so the caller can refuse a code whose step is not
newer than the last accepted one (replay protection).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from datetime import datetime
from typing import Final
from urllib.parse import quote

STEP_SECONDS: Final = 30
DIGITS: Final = 6
#: Accepted clock drift, in steps, on each side.
WINDOW: Final = 1
SECRET_BYTES: Final = 20  # 160 bits, the RFC 4226 recommendation


def generate_secret() -> bytes:
    return secrets.token_bytes(SECRET_BYTES)


def base32_secret(secret: bytes) -> str:
    """The secret as authenticator apps expect it (base32, no padding)."""

    return base64.b32encode(secret).decode("ascii").rstrip("=")


def provisioning_uri(secret: bytes, *, account: str, issuer: str = "Wilsoft Quant") -> str:
    label = quote(f"{issuer}:{account}", safe="")
    return (
        f"otpauth://totp/{label}?secret={base32_secret(secret)}&issuer={quote(issuer, safe='')}"
        f"&algorithm=SHA1&digits={DIGITS}&period={STEP_SECONDS}"
    )


def hotp(secret: bytes, counter: int, *, digits: int = DIGITS, digest: str = "sha1") -> str:
    """RFC 4226 §5.3: dynamic truncation of HMAC(secret, counter)."""

    if counter < 0:
        raise ValueError("the counter must not be negative")
    mac = hmac.new(secret, counter.to_bytes(8, "big"), getattr(hashlib, digest)).digest()
    offset = mac[-1] & 0x0F
    binary = int.from_bytes(mac[offset : offset + 4], "big") & 0x7FFFFFFF
    return str(binary % 10**digits).zfill(digits)


def time_step(at: datetime) -> int:
    if at.tzinfo is None:
        raise ValueError("give an aware time")
    return int(at.timestamp()) // STEP_SECONDS


def totp(secret: bytes, at: datetime, *, digits: int = DIGITS, digest: str = "sha1") -> str:
    return hotp(secret, time_step(at), digits=digits, digest=digest)


def verify(secret: bytes, code: str, at: datetime, *, after_step: int | None) -> int | None:
    """The time step ``code`` belongs to (within ±1 step of ``at``), or ``None``.

    Steps at or before ``after_step`` are never accepted, so a code works at most once.
    Comparison is constant-time.
    """

    candidate = code.strip()
    if len(candidate) != DIGITS or not (candidate.isascii() and candidate.isdigit()):
        return None
    now = time_step(at)
    matched: int | None = None
    for step in range(now - WINDOW, now + WINDOW + 1):
        if step < 0:
            continue
        if hmac.compare_digest(hotp(secret, step), candidate) and (
            after_step is None or step > after_step
        ):
            matched = step if matched is None else max(matched, step)
    return matched
