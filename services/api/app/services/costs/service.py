"""Keeps the verified costs in memory and answers "what applies today?" (docs/decisions/0012).

Reviews are recorded by the operator CLI in another process, so the copy held here must be
refreshed. It is reloaded with the engine's cycles, on the ingestion flush schedule (so a
serverless database is not woken more often), and on every read of the cost endpoints. A copy
that could not be refreshed for :data:`MAX_AGE_INTERVALS` intervals stops being usable: a
revoked tariff must not keep supporting a net figure because the database is unreachable.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Final
from zoneinfo import ZoneInfo

from anyio import Lock, to_thread

from app.domain.costs import CostBook
from app.domain.profitability import ResolvedCosts
from app.services.costs.repository import CostRepository

logger = logging.getLogger("app.costs")

MIN_REFRESH_SECONDS: Final = 60
MAX_AGE_INTERVALS: Final = 3


class CostService:
    def __init__(
        self,
        repository: CostRepository | None,
        *,
        timezone: str,
        refresh_seconds: int = MIN_REFRESH_SECONDS,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.repository = repository
        self.refresh_seconds = max(refresh_seconds, MIN_REFRESH_SECONDS)
        self._zone = ZoneInfo(timezone)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._book: CostBook | None = None
        self._resolved: ResolvedCosts | None = None
        # One reload at a time, read and install together: reloads that overlapped could finish
        # out of order, and an older copy would then undo a revocation already loaded.
        self._reload = Lock()

    @property
    def max_age(self) -> timedelta:
        return timedelta(seconds=self.refresh_seconds * MAX_AGE_INTERVALS)

    async def refresh(self) -> None:
        """Reload from the database. Raises on failure; the old copy then ages out."""

        if self.repository is None:
            return
        async with self._reload:
            book = await to_thread.run_sync(self.repository.load, self._clock())
            self._book, self._resolved = book, None

    async def refresh_if_due(self) -> None:
        """Reload when the copy is old. A failure is logged, never raised."""

        now = self._clock()
        if self._book is not None and now - self._book.loaded_at < timedelta(
            seconds=self.refresh_seconds
        ):
            return
        try:
            await self.refresh()
        except Exception as exc:
            logger.error("tariffs could not be loaded", extra={"error_class": type(exc).__name__})

    def current(self) -> ResolvedCosts:
        """The costs that apply today, in the operator's time zone."""

        now = self._clock()
        today = now.astimezone(self._zone).date()
        stale = self._book is not None and now - self._book.loaded_at > self.max_age
        if stale:
            return ResolvedCosts(self._book, today, now=now, max_age=self.max_age)
        if self._resolved is None or self._resolved.today != today:
            self._resolved = ResolvedCosts(self._book, today)
        return self._resolved
