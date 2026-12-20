"""Deterministic simulation provider for local development and automated tests.

Every value produced here is synthetic. Every advertisement is tagged ``DataMode.MOCK`` and
freshness ``MOCK``; the API and UI label it as simulation data. This provider is only active
when explicitly configured (``MARKET_DATA_PROVIDER=mock`` and ``MOCK_DATA_ENABLED=true``) and
is never used as a fallback for a failing live provider.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import ClassVar, Final

from app.domain.market import (
    AdvertisementPage,
    AdvertisementQuery,
    LimitUnit,
    MarketAdvertisement,
    MarketAvailability,
    MerchantStatistics,
    OrderLimits,
    PaymentMethod,
    TradeDirection,
    TradingPair,
)
from app.domain.provider import (
    Capability,
    CapabilityStatus,
    DataFreshness,
    DataMode,
    HealthStatus,
    ProviderCapability,
    ProviderHealth,
)
from app.providers.base import MarketDataProvider
from app.providers.errors import MarketNotSupportedError

# Synthetic reference rate. Deliberately a round number: it is NOT a market price.
_SIMULATED_REFERENCE_RATE: Final = Decimal("4000.00")

_PAYMENT_METHODS: Final = (
    PaymentMethod(identifier="MTNMobileMoney", name="MTN Mobile Money (simulated)"),
    PaymentMethod(identifier="airtelmoney", name="Airtel Money (simulated)"),
    PaymentMethod(identifier="BANK", name="Bank Transfer (simulated)"),
)

# (price offset, available USDT, min USDT, max USDT, payment ids, merchant?, orders, completion)
_SIMULATED_BOOK: Final = (
    ("5.00", "250.00", "5.00", "250.00", ("MTNMobileMoney",), True, 1200, "0.995"),
    ("7.50", "1200.00", "10.00", "1000.00", ("airtelmoney", "MTNMobileMoney"), True, 860, "0.990"),
    ("9.00", "80.00", "2.50", "80.00", ("MTNMobileMoney",), False, 140, "0.970"),
    ("12.00", "5000.00", "50.00", "2500.00", ("BANK",), True, 2300, "0.998"),
    ("15.25", "400.00", "5.00", "400.00", ("airtelmoney",), False, 45, "0.930"),
)


class MockMarketDataProvider(MarketDataProvider):
    provider_id: ClassVar[str] = "mock"
    display_name: ClassVar[str] = "Simulation (mock data)"
    data_mode: ClassVar[DataMode] = DataMode.MOCK

    def __init__(
        self,
        pairs: tuple[TradingPair, ...],
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._pairs = pairs
        self._clock = clock or (lambda: datetime.now(UTC))

    @classmethod
    def capabilities(cls) -> tuple[ProviderCapability, ...]:
        simulated = (
            Capability.PAYMENT_METHODS,
            Capability.ADVERTISEMENT_SEARCH,
            Capability.MERCHANT_STATISTICS,
        )
        return tuple(
            ProviderCapability(
                capability=c,
                status=CapabilityStatus.SIMULATED,
                implemented=True,
                notes="Deterministic synthetic data for development and tests.",
            )
            for c in simulated
        )

    def supported_pairs(self) -> tuple[TradingPair, ...]:
        return self._pairs

    def _require_pair(self, pair: TradingPair) -> None:
        if pair not in self._pairs:
            raise MarketNotSupportedError(self.provider_id, f"pair {pair.symbol} not simulated")

    async def list_payment_methods(self, pair: TradingPair) -> tuple[PaymentMethod, ...]:
        self._require_pair(pair)
        return _PAYMENT_METHODS

    async def get_advertisements(self, query: AdvertisementQuery) -> AdvertisementPage:
        self._require_pair(query.pair)
        buying = query.direction is TradeDirection.USER_BUYS_ASSET
        ads: list[MarketAdvertisement] = []
        for index, row in enumerate(_SIMULATED_BOOK, start=1):
            offset, available, minimum, maximum, methods, merchant, orders, completion = row
            if query.payment_method_id and query.payment_method_id not in methods:
                continue
            # Users buy above the reference and sell below it.
            price = _SIMULATED_REFERENCE_RATE + (Decimal(offset) if buying else -Decimal(offset))
            ads.append(
                MarketAdvertisement(
                    provider_id=self.provider_id,
                    advertisement_id=f"SIM-{query.direction.advertiser_side}-{index:03d}",
                    pair=query.pair,
                    direction=query.direction,
                    price=price,
                    available_quantity=Decimal(available),
                    limits=OrderLimits(
                        minimum=Decimal(minimum),
                        maximum=Decimal(maximum),
                        unit=LimitUnit.ASSET,
                        unit_verified=True,
                    ),
                    payment_method_ids=methods,
                    payment_window_minutes=15,
                    merchant=MerchantStatistics(
                        nickname=f"SIMULATED-TRADER-{index:02d}",
                        is_merchant=merchant,
                        month_order_count=orders,
                        month_completion_ratio=Decimal(completion),
                        positive_feedback_ratio=Decimal(completion),
                    ),
                    data_mode=DataMode.MOCK,
                )
            )
        # Best price first from the user's point of view.
        ads.sort(key=lambda ad: ad.price, reverse=not query.direction.best_price_is_lowest)
        return AdvertisementPage(
            query=query,
            advertisements=tuple(ads[: query.limit]),
            freshness=DataFreshness.mock(self._clock()),
            truncated_by_provider=False,
        )

    async def market_availability(self, pair: TradingPair) -> MarketAvailability:
        self._require_pair(pair)
        return MarketAvailability(
            pair=pair,
            available=True,
            payment_methods=_PAYMENT_METHODS,
            freshness=DataFreshness.mock(self._clock()),
            note="Simulation data. Not real market information.",
        )

    async def check_health(self) -> ProviderHealth:
        return ProviderHealth(
            provider_id=self.provider_id,
            status=HealthStatus.HEALTHY,
            data_mode=DataMode.MOCK,
            checked_at=self._clock(),
            latency_ms=0,
            message="Simulation provider (no network access).",
        )
