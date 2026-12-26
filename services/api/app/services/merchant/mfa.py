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
    """The times of the recent failures (at most the last five) and any lockout."""

    recent: tuple[datetime, ...] = ()
    locked_until: datetime | None = None

    @property
    def failed_attempts(self) -> int:
        return len(self.recent)


NO_FAILURES: Final = FailureState()


def after_failure(state: FailureState, now: datetime) -> FailureState:
    """Count a failure; lock for 15 minutes once 5 fall within any 15-minute window.

    A sliding window: failures older than the window drop out one by one, so five failures
    close together always lock, wherever they fall relative to an earlier one.
    """

    recent = (*(t for t in state.recent if now - t < FAILURE_WINDOW), now)[-MAX_FAILURES:]
    locked = now + LOCKOUT if len(recent) >= MAX_FAILURES else state.locked_until
    return FailureState(recent=recent, locked_until=locked)


def is_locked(state: FailureState, now: datetime) -> bool:
    return state.locked_until is not None and now < state.locked_until
