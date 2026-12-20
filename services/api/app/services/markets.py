"""Supported-market reporting with a short cache to respect provider request limits."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from app.domain.market import MarketAvailability, TradingPair
from app.domain.provider import DataFreshness
from app.providers.errors import ProviderError
from app.schemas.markets import MarketError, SupportedMarket
from app.services.provider_registry import ProviderRegistry


class MarketService:
    def __init__(
        self,
        registry: ProviderRegistry,
        *,
        cache_seconds: int,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._registry = registry
        self._ttl = timedelta(seconds=cache_seconds)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._cache: dict[tuple[str, str], tuple[datetime, MarketAvailability]] = {}
        self._lock = asyncio.Lock()

    async def supported_markets(self) -> list[SupportedMarket]:
        provider = self._registry.active()
        results: list[SupportedMarket] = []
        for pair in provider.supported_pairs():
            key = (provider.provider_id, pair.symbol)
            try:
                availability = await self._availability(key, pair)
            except ProviderError as exc:
                results.append(
                    SupportedMarket(
                        pair=pair,
                        symbol=pair.symbol,
                        provider_id=provider.provider_id,
                        data_mode=provider.data_mode,
                        availability="UNAVAILABLE",
                        payment_methods=[],
                        freshness=DataFreshness.unavailable(),
                        error=MarketError(
                            code=exc.code, message=exc.public_message, retryable=exc.retryable
                        ),
                    )
                )
                continue
            results.append(
                SupportedMarket(
                    pair=pair,
                    symbol=pair.symbol,
                    provider_id=provider.provider_id,
                    data_mode=provider.data_mode,
                    availability="AVAILABLE" if availability.available else "UNAVAILABLE",
                    payment_methods=list(availability.payment_methods),
                    freshness=availability.freshness.evaluated_at(self._clock()),
                    note=availability.note,
                )
            )
        return results

    async def _availability(self, key: tuple[str, str], pair: TradingPair) -> MarketAvailability:
        async with self._lock:
            now = self._clock()
            cached = self._cache.get(key)
            if cached is not None and now - cached[0] < self._ttl:
                return cached[1]
            provider = self._registry.active()
            availability = await provider.market_availability(pair)
            self._cache[key] = (now, availability)
            return availability
