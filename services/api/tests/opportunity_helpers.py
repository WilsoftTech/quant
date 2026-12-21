"""Builders for opportunity-engine tests. All prices and tariffs here are fictitious."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, ClassVar

from app.domain.costs import BinanceP2PFees, CostProfile, FeeSchedule, RailCosts, RailTransfer
from app.domain.ingestion import AdvertisementRecord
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
from app.domain.opportunity import Leg, make_leg
from app.domain.provider import (
    DataFreshness,
    DataMode,
    HealthStatus,
    ProviderCapability,
    ProviderHealth,
)
from app.providers.base import MarketDataProvider
from app.providers.errors import ProviderUnavailableError

PAIR = TradingPair(asset="USDT", fiat="UGX")
T0 = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
D = Decimal


def ad(
    advertisement_id: str = "ad-1",
    *,
    price: str = "3700",
    available: str = "1000",
    min_limit: str = "10",
    max_limit: str = "500",
    unit: LimitUnit = LimitUnit.ASSET,
    verified: bool = False,
    window: int | None = 15,
    key: str = "a" * 32,
    orders: int | None = 250,
    completion: str | None = "0.99",
    feedback: str | None = "0.99",
    rank: int = 1,
    methods: tuple[str, ...] = ("MTNMobileMoney",),
) -> AdvertisementRecord:
    return AdvertisementRecord(
        rank=rank,
        advertisement_id=advertisement_id,
        price=D(price),
        available_quantity=D(available),
        min_limit=D(min_limit),
        max_limit=D(max_limit),
        limit_unit=unit,
        limit_unit_verified=verified,
        payment_method_ids=methods,
        payment_window_minutes=window,
        advertiser_key=key,
        is_merchant=True,
        month_order_count=orders,
        month_completion_ratio=D(completion) if completion is not None else None,
        positive_feedback_ratio=D(feedback) if feedback is not None else None,
    )


def buy_leg(record: AdvertisementRecord, rail: str = "MTNMobileMoney", at: datetime = T0) -> Leg:
    return make_leg(TradeDirection.USER_BUYS_ASSET, rail, at, record)


def sell_leg(record: AdvertisementRecord, rail: str = "MTNMobileMoney", at: datetime = T0) -> Leg:
    return make_leg(TradeDirection.USER_SELLS_ASSET, rail, at, record)


def fee(**values: Any) -> FeeSchedule:
    """A fee schedule from string amounts, e.g. ``fee(fixed="500", ratio="0.005")``."""

    return FeeSchedule.model_validate(
        {k: D(v) if isinstance(v, str) else v for k, v in values.items()}
    )


def profile(
    *,
    capital: str | None = "740000",
    buy_fee: str | None = "0",
    sell_fee: str | None = "0",
    rails: dict[str, RailCosts] | None = None,
    transfers: tuple[RailTransfer, ...] = (),
) -> CostProfile:
    return CostProfile(
        version="test-1",
        source="Fictitious test tariffs",
        as_of=T0.date(),
        asset="USDT",
        fiat="UGX",
        capital_ceiling=D(capital) if capital is not None else None,
        p2p_fees=BinanceP2PFees(
            buy_taker_fee_ratio=D(buy_fee) if buy_fee is not None else None,
            sell_taker_fee_ratio=D(sell_fee) if sell_fee is not None else None,
        ),
        rails=rails
        if rails is not None
        else {
            "MTNMobileMoney": RailCosts(
                send_fee=fee(fixed="500", ratio="0.005"), receive_fee=fee(), settlement_minutes=5
            )
        },
        transfers=transfers,
        content_sha256="0" * 64,
    )


def market_ad(
    advertisement_id: str,
    direction: TradeDirection,
    price: str,
    method: str,
    *,
    available: str = "1000",
    min_limit: str = "10",
    max_limit: str = "500",
    nickname: str = "trader",
) -> MarketAdvertisement:
    return MarketAdvertisement(
        provider_id=ScriptedProvider.provider_id,
        advertisement_id=advertisement_id,
        pair=PAIR,
        direction=direction,
        price=D(price),
        available_quantity=D(available),
        limits=OrderLimits(
            minimum=D(min_limit), maximum=D(max_limit), unit=LimitUnit.ASSET, unit_verified=False
        ),
        payment_method_ids=(method,),
        payment_window_minutes=15,
        merchant=MerchantStatistics(
            nickname=nickname,
            is_merchant=True,
            month_order_count=300,
            month_completion_ratio=D("0.98"),
            positive_feedback_ratio=D("0.99"),
        ),
        data_mode=DataMode.LIVE,
    )


Script = dict[tuple[TradeDirection, str], list[MarketAdvertisement]]


class ScriptedProvider(MarketDataProvider):
    """A LIVE provider whose pages come from a mutable script (or raise when ``down``)."""

    provider_id: ClassVar[str] = "binance"
    display_name: ClassVar[str] = "Scripted test provider"
    data_mode: ClassVar[DataMode] = DataMode.LIVE

    def __init__(self, clock: Callable[[], datetime]) -> None:
        self.clock = clock
        self.script: Script = {}
        self.down = False

    @classmethod
    def capabilities(cls) -> tuple[ProviderCapability, ...]:
        return ()

    def supported_pairs(self) -> tuple[TradingPair, ...]:
        return (PAIR,)

    async def list_payment_methods(self, pair: TradingPair) -> tuple[PaymentMethod, ...]:
        return ()

    async def get_advertisements(self, query: AdvertisementQuery) -> AdvertisementPage:
        if self.down:
            raise ProviderUnavailableError(self.provider_id, "scripted outage")
        ads = self.script.get((query.direction, query.payment_method_id or ""), [])
        return AdvertisementPage(
            query=query,
            advertisements=tuple(ads),
            freshness=DataFreshness.live(self.clock(), 60),
            truncated_by_provider=False,
        )

    async def market_availability(self, pair: TradingPair) -> MarketAvailability:
        return MarketAvailability(
            pair=pair, available=True, payment_methods=(), freshness=DataFreshness.unavailable()
        )

    async def check_health(self) -> ProviderHealth:
        return ProviderHealth(
            provider_id=self.provider_id,
            status=HealthStatus.HEALTHY,
            data_mode=self.data_mode,
            checked_at=self.clock(),
        )
