"""Binance P2P market-data adapter (read-only, public Skill endpoints only).

Verification status of every capability is recorded in :meth:`capabilities` and explained in
docs/api/BINANCE_P2P_FEASIBILITY.md. Only VERIFIED_LIVE capabilities are implemented.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import ClassVar, Final

import httpx
from pydantic import TypeAdapter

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
from app.providers.binance.client import (
    PATH_AD_LIST,
    PATH_TRADE_METHODS,
    PROVIDER_ID,
    BinancePublicP2PClient,
)
from app.providers.binance.schemas import RawAdItem, RawAdList, RawTradeMethod
from app.providers.errors import (
    MarketNotSupportedError,
    ProviderError,
    ProviderResponseError,
)

VERIFIED_ON: Final = "2026-12-20"
#: Documented maximum of ``limit`` for the public ad-list endpoint (larger values are capped).
AD_LIST_MAX_LIMIT: Final = 20

_TRADE_METHODS = TypeAdapter(list[RawTradeMethod])
_AD_LIST = TypeAdapter(RawAdList)

# Binance ``tradeType`` is expressed from the *user's* (taker's) perspective. Verified live on
# 2026-12-20: tradeType=BUY returns ads sorted by ascending price (the cheapest offer to buy
# USDT first) and tradeType=SELL returns ads sorted by descending price. The P2P Skill states:
# "User wants to buy crypto (pay fiat, receive USDT/BTC) -> tradeType=BUY".
_TRADE_TYPE: Final = {
    TradeDirection.USER_BUYS_ASSET: "BUY",
    TradeDirection.USER_SELLS_ASSET: "SELL",
}


def binance_trade_type(direction: TradeDirection) -> str:
    return _TRADE_TYPE[direction]


class BinanceP2PProvider(MarketDataProvider):
    provider_id: ClassVar[str] = PROVIDER_ID
    display_name: ClassVar[str] = "Binance P2P"
    data_mode: ClassVar[DataMode] = DataMode.LIVE

    def __init__(
        self,
        *,
        pairs: tuple[TradingPair, ...],
        base_url: str,
        timeout_seconds: float,
        max_age_seconds: int,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._pairs = pairs
        self._max_age = max_age_seconds
        self._client = BinancePublicP2PClient(base_url, timeout_seconds, transport)
        self._clock = clock or (lambda: datetime.now(UTC))

    async def aclose(self) -> None:
        await self._client.aclose()

    @classmethod
    def capabilities(cls) -> tuple[ProviderCapability, ...]:
        def cap(
            capability: Capability,
            status: CapabilityStatus,
            implemented: bool,
            notes: str,
        ) -> ProviderCapability:
            verified = VERIFIED_ON if status is CapabilityStatus.VERIFIED_LIVE else None
            return ProviderCapability(
                capability=capability,
                status=status,
                implemented=implemented,
                notes=notes,
                verified_on=verified,
            )

        s = CapabilityStatus
        return (
            cap(
                Capability.PAYMENT_METHODS,
                s.VERIFIED_LIVE,
                True,
                "Public Skill endpoint trade-methods; UGX returned 10 methods.",
            ),
            cap(
                Capability.PRICE_QUOTE,
                s.VERIFIED_LIVE,
                False,
                "Public Skill endpoint quote-price; returns the best ad price. Not used yet.",
            ),
            cap(
                Capability.ADVERTISEMENT_SEARCH,
                s.VERIFIED_LIVE,
                True,
                "Public Skill endpoint ad-list; top 20 ads per query, filter by one method.",
            ),
            cap(
                Capability.MERCHANT_STATISTICS,
                s.VERIFIED_LIVE,
                True,
                "monthOrderCount, monthFinishRate, positiveRate, userType from ad-list.",
            ),
            cap(
                Capability.ADVERTISEMENT_SEARCH_PAGINATED,
                s.REQUIRES_AUTHENTICATION,
                False,
                "Public ad-list has no paging (max 20). SAPI POST /sapi/v1/c2c/agent/ads/search "
                "pages but needs a signed API key.",
            ),
            cap(
                Capability.MERCHANT_PROFILE,
                s.REQUIRES_AUTHENTICATION,
                False,
                "SAPI GET /sapi/v1/c2c/agent/merchant/getAdDetails (signed).",
            ),
            cap(
                Capability.PERSONAL_TRADE_HISTORY,
                s.REQUIRES_AUTHENTICATION,
                False,
                "SAPI GET /sapi/v1/c2c/orderMatch/listUserOrderHistory (USER_DATA, signed).",
            ),
            cap(
                Capability.SUPPORTED_FIAT_LIST,
                s.REQUIRES_AUTHENTICATION,
                False,
                "SAPI POST /sapi/v1/c2c/agent/fiatCurrency/list (signed).",
            ),
            cap(
                Capability.ADVERTISEMENT_MANAGEMENT,
                s.REQUIRES_MERCHANT_APPROVAL,
                False,
                "Write operation. Out of scope until Phase 09; never enabled in Phase 01.",
            ),
            cap(
                Capability.ORDER_PLACEMENT,
                s.UNSUPPORTED,
                False,
                "No documented API; the Skill explicitly does not place orders.",
            ),
        )

    def supported_pairs(self) -> tuple[TradingPair, ...]:
        return self._pairs

    def _require_pair(self, pair: TradingPair) -> None:
        if pair not in self._pairs:
            raise MarketNotSupportedError(self.provider_id, f"pair {pair.symbol} not configured")

    async def list_payment_methods(self, pair: TradingPair) -> tuple[PaymentMethod, ...]:
        self._require_pair(pair)
        raw = await self._client.get(PATH_TRADE_METHODS, {"fiat": pair.fiat}, _TRADE_METHODS)
        return tuple(PaymentMethod(identifier=m.identifier, name=m.trade_method_name) for m in raw)

    async def get_advertisements(self, query: AdvertisementQuery) -> AdvertisementPage:
        self._require_pair(query.pair)
        params: dict[str, str | int] = {
            "fiat": query.pair.fiat,
            "asset": query.pair.asset,
            "tradeType": binance_trade_type(query.direction),
            "limit": min(query.limit, AD_LIST_MAX_LIMIT),
        }
        if query.payment_method_id:
            # Documented: a plain string, one identifier per request (not a JSON array).
            params["tradeMethodIdentifiers"] = query.payment_method_id
        raw = await self._client.get(PATH_AD_LIST, params, _AD_LIST)
        observed_at = self._clock()
        ads = tuple(self._normalize(item, query) for item in raw.items)
        return AdvertisementPage(
            query=query,
            advertisements=ads,
            freshness=DataFreshness.live(observed_at, self._max_age),
            truncated_by_provider=len(ads) >= min(query.limit, AD_LIST_MAX_LIMIT),
        )

    def _normalize(self, item: RawAdItem, query: AdvertisementQuery) -> MarketAdvertisement:
        if item.fiat != query.pair.fiat or item.asset != query.pair.asset:
            raise ProviderResponseError(
                self.provider_id,
                f"ad {item.ad_no} is {item.asset}/{item.fiat}, expected {query.pair.symbol}",
            )
        if query.payment_method_id and query.payment_method_id not in item.trade_methods:
            raise ProviderResponseError(
                self.provider_id, f"ad {item.ad_no} does not match the payment filter"
            )
        adv = item.advertiser
        return MarketAdvertisement(
            provider_id=self.provider_id,
            advertisement_id=item.ad_no,
            pair=query.pair,
            direction=query.direction,
            price=item.price,
            available_quantity=item.tradable_amount,
            # Unit not documented. Observed values equal the fiat limit divided by the ad price
            # (e.g. 4.63 USDT x 4313 UGX ~= 20,000 UGX), i.e. asset units. Unverified.
            limits=OrderLimits(
                minimum=item.min_trans_amount,
                maximum=item.max_trans_amount,
                unit=LimitUnit.ASSET,
                unit_verified=False,
            ),
            payment_method_ids=tuple(item.trade_methods),
            payment_window_minutes=item.pay_time_limit,
            merchant=MerchantStatistics(
                nickname=adv.nick_name,
                is_merchant=(adv.user_type == "merchant"),
                month_order_count=adv.month_order_count,
                month_completion_ratio=adv.month_finish_rate,
                positive_feedback_ratio=adv.positive_rate,
            ),
            data_mode=DataMode.LIVE,
        )

    async def market_availability(self, pair: TradingPair) -> MarketAvailability:
        methods = await self.list_payment_methods(pair)
        return MarketAvailability(
            pair=pair,
            available=bool(methods),
            payment_methods=methods,
            freshness=DataFreshness.live(self._clock(), self._max_age),
            note=None if methods else "Provider returned no payment methods for this fiat.",
        )

    async def check_health(self) -> ProviderHealth:
        """Probe with the lightest documented call: payment methods for the first pair."""

        started = time.perf_counter()
        try:
            if not self._pairs:
                raise MarketNotSupportedError(self.provider_id, "no pairs configured")
            await self.list_payment_methods(self._pairs[0])
        except ProviderError as exc:
            return ProviderHealth(
                provider_id=self.provider_id,
                status=HealthStatus.UNAVAILABLE,
                data_mode=DataMode.LIVE,
                checked_at=self._clock(),
                latency_ms=int((time.perf_counter() - started) * 1000),
                error_code=exc.code,
                message=exc.public_message,
            )
        return ProviderHealth(
            provider_id=self.provider_id,
            status=HealthStatus.HEALTHY,
            data_mode=DataMode.LIVE,
            checked_at=self._clock(),
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
