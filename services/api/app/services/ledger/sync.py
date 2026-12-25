"""Fetch the operator's Binance P2P orders into the ledger (Phase 07, docs/decisions/0018).

Run by the operator CLI only. Before every fetch the key's permissions are read and checked: a key
that can do anything but read, or that is not IP-restricted, is refused and nothing is fetched.
The fetch is idempotent: orders already stored are counted, never written twice.
"""

from __future__ import annotations

from datetime import datetime

from app.domain.ledger_sources import KeyPermissions
from app.providers.account_history import AccountHistoryProvider
from app.services.ledger.repository import LedgerRepository, OrderImport


class UnsafeKeyError(RuntimeError):
    """The API key has more than read permission, or no IP restriction. Nothing was fetched."""

    def __init__(self, problems: tuple[str, ...]) -> None:
        super().__init__("the Binance API key is not read-only: " + "; ".join(problems))
        self.problems = problems


async def check_key(provider: AccountHistoryProvider) -> KeyPermissions:
    permissions = await provider.key_permissions()
    problems = permissions.problems()
    if problems:
        raise UnsafeKeyError(problems)
    return permissions


async def sync_orders(
    provider: AccountHistoryProvider,
    repository: LedgerRepository,
    *,
    start: datetime,
    end: datetime,
    by: str,
    now: datetime,
) -> OrderImport:
    await check_key(provider)
    orders = await provider.order_history(start, end)
    return repository.store_orders(orders, by=by, now=now)
