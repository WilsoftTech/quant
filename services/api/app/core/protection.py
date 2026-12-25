"""Encryption of personal fields at rest (Phase 07, docs/decisions/0018).

Statement lines can carry personal data of third parties: names, phone numbers and free-text
references. Those fields are encrypted with Fernet (AES-128-CBC with HMAC-SHA256, from the
``cryptography`` package) before they reach the database, under keys from
``LEDGER_ENCRYPTION_KEYS``. The first key encrypts; every key decrypts, so a key is rotated by
putting a new one first and keeping the old one until its rows are purged or re-imported.

The keys never leave the process, are never logged, and are not needed to read the books: only
the operator CLI decrypts, on request.
"""

from __future__ import annotations

from typing import Final

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

MAX_KEYS: Final = 5


class FieldProtectionError(ValueError):
    """Keys are missing or invalid, or a value cannot be decrypted. Never contains a key."""


def parse_keys(value: str) -> tuple[bytes, ...]:
    keys = tuple(part.strip().encode("ascii") for part in value.split(",") if part.strip())
    if not keys:
        raise FieldProtectionError("no key given")
    if len(keys) > MAX_KEYS:
        raise FieldProtectionError(f"at most {MAX_KEYS} keys")
    if len(set(keys)) != len(keys):
        raise FieldProtectionError("a key is listed twice")
    for position, key in enumerate(keys, start=1):
        try:
            Fernet(key)
        except (ValueError, TypeError) as exc:
            raise FieldProtectionError(
                f"key {position} is not a Fernet key (32 url-safe base64-encoded bytes)"
            ) from exc
    return keys


def generate_key() -> str:
    return Fernet.generate_key().decode("ascii")


class FieldProtector:
    def __init__(self, keys: str) -> None:
        self._fernet = MultiFernet([Fernet(k) for k in parse_keys(keys)])

    def encrypt(self, value: str | None) -> bytes | None:
        if value is None or not value.strip():
            return None
        return self._fernet.encrypt(value.encode("utf-8"))

    def decrypt(self, token: bytes | None) -> str | None:
        if token is None:
            return None
        try:
            return self._fernet.decrypt(bytes(token)).decode("utf-8")
        except InvalidToken as exc:
            raise FieldProtectionError("cannot decrypt: no configured key matches") from exc
