"""Binance account history: the user's C2C orders and the key's permissions (Phase 07).

Documented limits of ``listUserOrderHistory`` (docs/api/BINANCE_C2C_ORDER_HISTORY.md): at most
30 days between ``startTimestamp`` and ``endTimestamp``, data from the past 6 months only, and
``rows`` up to 100 per page (``page`` from 1). Longer ranges are split into windows; pages are read
until ``total`` records have arrived. Requests are spaced, never parallel.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Final

from pydantic import ValidationError

from app.domain.ledger_sources import C2COrder, KeyPermissions
from app.providers.account_history import AccountHistoryProvider
from app.providers.binance_account.client import (
    PATH_API_RESTRICTIONS,
    PATH_C2C_ORDER_HISTORY,
    PROVIDER_ID,
    BinanceSignedClient,
)
from app.providers.binance_account.schemas import RawOrderHistory, raw_object
from app.providers.errors import ProviderResponseError

#: Documented maximum between startTimestamp and endTimestamp.
MAX_WINDOW: Final = timedelta(days=30)
#: Documented: "You can only view data from the past 6 months." Read conservatively as 180 days.
MAX_HISTORY: Final = timedelta(days=180)
#: Documented maximum of ``rows``.
PAGE_ROWS: Final = 100
#: Safety stop: 10,000 orders in one 30-day window is far above any operator's activity.
MAX_PAGES: Final = 100
SUCCESS_CODE: Final = "000000"
_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)


class HistoryRangeError(ValueError):
    """The requested range is outside what the endpoint serves."""


def windows(start: datetime, end: datetime, *, now: datetime) -> list[tuple[datetime, datetime]]:
    """``[start, end]`` split into windows of at most 30 days, inside the last 180 days."""

    if start.tzinfo is None or end.tzinfo is None:
        raise HistoryRangeError("give times with a time zone")
    if end <= start:
        raise HistoryRangeError("the end must be after the start")
    if end > now:
        raise HistoryRangeError("the end is in the future")
    if start < now - MAX_HISTORY:
        raise HistoryRangeError("Binance serves the past 6 months only (180 days here)")
    found: list[tuple[datetime, datetime]] = []
    cursor = start
    while cursor < end:
        stop = min(cursor + MAX_WINDOW, end)
        found.append((cursor, stop))
        cursor = stop
    return found


def _ms(at: datetime) -> int:
    """Milliseconds since the epoch, exactly (no float)."""

    return (at - _EPOCH) // timedelta(milliseconds=1)


class BinanceAccountHistory(AccountHistoryProvider):
    provider_id = PROVIDER_ID

    def __init__(
        self,
        client: BinanceSignedClient,
        *,
        now: datetime | None = None,
        spacing_seconds: float = 1.0,
    ) -> None:
        self._client = client
        self._now = now
        self._spacing = spacing_seconds

    async def aclose(self) -> None:
        await self._client.aclose()

    async def key_permissions(self) -> KeyPermissions:
        raw = await self._client.get(PATH_API_RESTRICTIONS, {})
        try:
            return KeyPermissions.from_response(raw_object(raw))
        except (ValueError, ValidationError) as exc:
            raise ProviderResponseError(PROVIDER_ID, "malformed apiRestrictions response") from exc

    async def order_history(self, start: datetime, end: datetime) -> list[C2COrder]:
        now = self._now or datetime.now(start.tzinfo)
        orders: dict[str, C2COrder] = {}
        first = True
        for window_start, window_end in windows(start, end, now=now):
            page = 1
            received = 0
            while True:
                if not first:
                    await asyncio.sleep(self._spacing)
                first = False
                raw = await self._client.get(
                    PATH_C2C_ORDER_HISTORY,
                    {
                        "startTimestamp": _ms(window_start),
                        "endTimestamp": _ms(window_end),
                        "page": page,
                        "rows": PAGE_ROWS,
                    },
                )
                try:
                    history = RawOrderHistory.model_validate(raw_object(raw))
                except (ValueError, ValidationError) as exc:
                    raise ProviderResponseError(
                        PROVIDER_ID, "malformed listUserOrderHistory response"
                    ) from exc
                if not history.success or history.code != SUCCESS_CODE:
                    raise ProviderResponseError(
                        PROVIDER_ID, f"listUserOrderHistory reported code={history.code}"
                    )
                for item in history.data:
                    order = item.to_domain()
                    orders[order.order_number] = order
                received += len(history.data)
                if not history.data or received >= history.total or len(history.data) < PAGE_ROWS:
                    break
                page += 1
                if page > MAX_PAGES:
                    raise ProviderResponseError(PROVIDER_ID, "too many pages in one window")
        return sorted(orders.values(), key=lambda o: (o.created_at, o.order_number))
