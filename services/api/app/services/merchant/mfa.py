"""Passphrase-protected TOTP secret for the operator's second factor (ADR 0023).

The TOTP secret is encrypted with Fernet under a key derived from the operator's passphrase with
scrypt (``cryptography``, already a dependency). The passphrase is never stored, so a database
dump or a leaked ``.env`` does not yield the second factor.
"""

from __future__ import annotations

import base64
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

#: ADR 0023: n = 2^17, r = 8, p = 1 (about 128 MiB and a fraction of a second per derivation).
KDF_N: Final = 2**17
KDF_R: Final = 8
KDF_P: Final = 1
SALT_BYTES: Final = 16
MIN_PASSPHRASE_LENGTH: Final = 12
MAX_FAILURES: Final = 5
FAILURE_WINDOW: Final = timedelta(minutes=15)
LOCKOUT: Final = timedelta(minutes=15)


class MfaError(Exception):
    """Authentication failed. The message never says which factor was wrong."""


@dataclass(frozen=True, slots=True)
class SealedSecret:
    ciphertext: bytes
    salt: bytes
    n: int
    r: int
    p: int


def _key(passphrase: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    raw = Scrypt(salt=salt, length=32, n=n, r=r, p=p).derive(passphrase.encode("utf-8"))
    return base64.urlsafe_b64encode(raw)


def check_passphrase_strength(passphrase: str) -> None:
    if len(passphrase) < MIN_PASSPHRASE_LENGTH:
        raise MfaError(f"the passphrase needs at least {MIN_PASSPHRASE_LENGTH} characters")


def seal(
    secret: bytes, passphrase: str, *, n: int = KDF_N, r: int = KDF_R, p: int = KDF_P
) -> SealedSecret:
    check_passphrase_strength(passphrase)
    salt = secrets.token_bytes(SALT_BYTES)
    token = Fernet(_key(passphrase, salt, n, r, p)).encrypt(secret)
    return SealedSecret(ciphertext=token, salt=salt, n=n, r=r, p=p)


def unseal(sealed: SealedSecret, passphrase: str) -> bytes:
    try:
        return Fernet(_key(passphrase, sealed.salt, sealed.n, sealed.r, sealed.p)).decrypt(
            sealed.ciphertext
        )
    except (InvalidToken, ValueError) as exc:
        raise MfaError("the passphrase or the code is not correct") from exc


@dataclass(frozen=True, slots=True)
class FailureState:
    failed_attempts: int
    first_failed_at: datetime | None
    locked_until: datetime | None


def after_failure(state: FailureState, now: datetime) -> FailureState:
    """Count a failure; lock for 15 minutes after 5 within 15 minutes."""

    if state.first_failed_at is None or now - state.first_failed_at > FAILURE_WINDOW:
        attempts, first = 1, now
    else:
        attempts, first = state.failed_attempts + 1, state.first_failed_at
    locked = now + LOCKOUT if attempts >= MAX_FAILURES else state.locked_until
    return FailureState(failed_attempts=attempts, first_failed_at=first, locked_until=locked)


def is_locked(state: FailureState, now: datetime) -> bool:
    return state.locked_until is not None and now < state.locked_until
