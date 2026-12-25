"""The account-history provider contract (Phase 07, docs/decisions/0018).

Separate from the market-data contract (``base.MarketDataProvider``). An account-history provider
**reads** the operator's own completed P2P orders and the permissions of the key it uses. It has
no method that places, cancels, confirms, releases, transfers or withdraws anything, and adding
one requires a superseding ADR.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from typing import ClassVar

from app.domain.ledger_sources import C2COrder, KeyPermissions


class AccountHistoryProvider(ABC):
    provider_id: ClassVar[str]

    @abstractmethod
    async def key_permissions(self) -> KeyPermissions:
        """The permissions of the configured key, as the provider reports them."""

    @abstractmethod
    async def order_history(self, start: datetime, end: datetime) -> list[C2COrder]:
        """The user's P2P orders created in ``[start, end]``, every page, oldest first."""

    async def aclose(self) -> None:  # noqa: B027 - optional hook
        """Release network resources."""
