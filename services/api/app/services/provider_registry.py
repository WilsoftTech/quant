"""Provider registry: which providers exist, which are enabled, which is active, and health.

There is exactly one *active* market-data provider, chosen by configuration. If it fails, the
failure is reported; the registry never substitutes another provider (in particular, never
the mock provider) for a failing live one.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx

from app.core.config import ProviderName, Settings
from app.domain.market import TradingPair
from app.domain.provider import (
    DataMode,
    HealthStatus,
    ProviderCapability,
    ProviderHealth,
)
from app.providers.base import MarketDataProvider
from app.providers.binance.provider import BinanceP2PProvider
from app.providers.errors import ProviderNotConfiguredError
from app.providers.mock import MockMarketDataProvider

logger = logging.getLogger("app.providers")

HealthRecorder = Callable[[ProviderHealth], Awaitable[None]]

_PROVIDER_CLASSES: dict[str, type[MarketDataProvider]] = {
    ProviderName.MOCK.value: MockMarketDataProvider,
    ProviderName.BINANCE.value: BinanceP2PProvider,
}


class UnknownProviderError(LookupError):
    pass


@dataclass(frozen=True, slots=True)
class ProviderDescriptor:
    provider_id: str
    display_name: str
    data_mode: DataMode
    enabled: bool
    active: bool
    capabilities: tuple[ProviderCapability, ...]


class ProviderRegistry:
    def __init__(
        self,
        providers: dict[str, MarketDataProvider],
        active_id: str,
        *,
        health_ttl_seconds: int,
        clock: Callable[[], datetime] | None = None,
        recorder: HealthRecorder | None = None,
    ) -> None:
        if active_id not in providers:
            raise ValueError(f"active provider {active_id!r} is not enabled")
        self._providers = providers
        self._active_id = active_id
        self._ttl = timedelta(seconds=health_ttl_seconds)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._recorder = recorder
        self._health: dict[str, ProviderHealth] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    # --- lookup ------------------------------------------------------------------------
    @property
    def active_id(self) -> str:
        return self._active_id

    def active(self) -> MarketDataProvider:
        return self._providers[self._active_id]

    def get(self, provider_id: str) -> MarketDataProvider:
        if provider_id not in _PROVIDER_CLASSES:
            raise UnknownProviderError(provider_id)
        provider = self._providers.get(provider_id)
        if provider is None:
            raise ProviderNotConfiguredError(provider_id, "provider disabled by configuration")
        return provider

    def describe(self) -> tuple[ProviderDescriptor, ...]:
        return tuple(
            ProviderDescriptor(
                provider_id=pid,
                display_name=cls.display_name,
                data_mode=cls.data_mode,
                enabled=pid in self._providers,
                active=pid == self._active_id,
                capabilities=cls.capabilities(),
            )
            for pid, cls in _PROVIDER_CLASSES.items()
        )

    # --- health ------------------------------------------------------------------------
    def last_known_health(self, provider_id: str) -> ProviderHealth | None:
        return self._health.get(provider_id)

    async def health(self, provider_id: str, *, force: bool = False) -> ProviderHealth:
        """Return provider health, probing at most once per TTL (protects provider limits)."""

        cls = _PROVIDER_CLASSES.get(provider_id)
        if cls is None:
            raise UnknownProviderError(provider_id)
        provider = self._providers.get(provider_id)
        if provider is None:
            return ProviderHealth(
                provider_id=provider_id,
                status=HealthStatus.DISABLED,
                data_mode=cls.data_mode,
                checked_at=None,
                message="Disabled by configuration.",
            )

        lock = self._locks.setdefault(provider_id, asyncio.Lock())
        async with lock:
            cached = self._health.get(provider_id)
            now = self._clock()
            if (
                not force
                and cached is not None
                and cached.checked_at is not None
                and now - cached.checked_at < self._ttl
            ):
                return cached.model_copy(update={"cached": True})

            result = await provider.check_health()
            self._health[provider_id] = result
            log = logger.info if result.status is HealthStatus.HEALTHY else logger.warning
            log(
                "provider health checked",
                extra={
                    "provider": provider_id,
                    "health_status": result.status.value,
                    "latency_ms": result.latency_ms,
                    "error_class": result.error_code,
                },
            )
            if self._recorder is not None:
                try:
                    await self._recorder(result)
                except Exception:  # health recording must never break health reporting
                    logger.exception(
                        "failed to record provider health", extra={"provider": provider_id}
                    )
            return result

    async def aclose(self) -> None:
        for provider in self._providers.values():
            await provider.aclose()


def configured_pairs(settings: Settings) -> tuple[TradingPair, ...]:
    return (TradingPair(asset=settings.default_asset, fiat=settings.default_fiat),)


def build_registry(
    settings: Settings,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    recorder: HealthRecorder | None = None,
) -> ProviderRegistry:
    pairs = configured_pairs(settings)
    providers: dict[str, MarketDataProvider] = {}
    if settings.mock_data_enabled:
        providers[ProviderName.MOCK.value] = MockMarketDataProvider(pairs)
    if settings.binance_enabled:
        providers[ProviderName.BINANCE.value] = BinanceP2PProvider(
            pairs=pairs,
            base_url=settings.binance_public_base_url,
            timeout_seconds=settings.provider_request_timeout_seconds,
            max_age_seconds=settings.market_data_max_age_seconds,
            transport=transport,
        )
    return ProviderRegistry(
        providers,
        settings.market_data_provider.value,
        health_ttl_seconds=settings.provider_health_cache_seconds,
        recorder=recorder,
    )
