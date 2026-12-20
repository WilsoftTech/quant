"""Market domain models: trading pairs, trade direction, payment methods, advertisements.

Trade direction is always expressed from the platform *user's* point of view (the taker),
never from the advertiser's point of view. See :class:`TradeDirection`.
"""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
)

from app.domain.currency import get_crypto_asset, get_fiat_currency
from app.domain.provider import DataFreshness, DataMode


def _reject_float(value: Any) -> Any:
    # ValueError (not TypeError) so pydantic reports a ValidationError: callers such as the
    # provider adapters translate that into a structured provider error instead of a crash.
    if isinstance(value, float):
        raise ValueError(
            "Binary floats are not permitted for financial values; pass a str or Decimal."
        )
    return value


def _require_finite(value: Decimal) -> Decimal:
    if not value.is_finite():
        raise ValueError("value must be finite")
    return value


#: A Decimal that refuses floats (strings, ints and Decimals are accepted).
ExactDecimal = Annotated[Decimal, BeforeValidator(_reject_float), AfterValidator(_require_finite)]
PositiveDecimal = Annotated[ExactDecimal, Field(gt=0)]
NonNegativeDecimal = Annotated[ExactDecimal, Field(ge=0)]


def _fiat_code(value: str) -> str:
    return get_fiat_currency(value).code


def _asset_code(value: str) -> str:
    return get_crypto_asset(value).code


FiatCode = Annotated[str, AfterValidator(_fiat_code)]
AssetCode = Annotated[str, AfterValidator(_asset_code)]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class TradeDirection(StrEnum):
    """What the platform user (taker) does with the crypto asset.

    * ``USER_BUYS_ASSET``: the user pays fiat and receives the asset. The counterparty
      advertisement is an advertiser *SELL* ad. The best price is the *lowest*.
    * ``USER_SELLS_ASSET``: the user delivers the asset and receives fiat. The counterparty
      advertisement is an advertiser *BUY* ad. The best price is the *highest*.
    """

    USER_BUYS_ASSET = "USER_BUYS_ASSET"
    USER_SELLS_ASSET = "USER_SELLS_ASSET"

    @property
    def advertiser_side(self) -> str:
        return "SELL" if self is TradeDirection.USER_BUYS_ASSET else "BUY"

    @property
    def best_price_is_lowest(self) -> bool:
        return self is TradeDirection.USER_BUYS_ASSET


class TradingPair(_Frozen):
    asset: AssetCode
    fiat: FiatCode

    @property
    def symbol(self) -> str:
        return f"{self.asset}/{self.fiat}"


class PaymentMethod(_Frozen):
    identifier: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=128)


class LimitUnit(StrEnum):
    """Currency in which an advertisement's per-order limits are expressed."""

    ASSET = "ASSET"
    FIAT = "FIAT"


class OrderLimits(_Frozen):
    """Per-order limits of an advertisement.

    ``unit_verified`` is ``False`` when the unit was inferred from observed data rather than
    stated by provider documentation. Consumers must not treat unverified limits as
    authoritative.
    """

    minimum: NonNegativeDecimal
    maximum: NonNegativeDecimal
    unit: LimitUnit
    unit_verified: bool

    @field_validator("maximum")
    @classmethod
    def _max_ge_min(cls, value: Decimal, info: Any) -> Decimal:
        minimum = info.data.get("minimum")
        if minimum is not None and value < minimum:
            raise ValueError("maximum must be >= minimum")
        return value


class MerchantStatistics(_Frozen):
    """Advertiser reputation indicators as reported by the provider.

    Ratios are fractions in [0, 1] (0.978 = 97.8 %), never percentages.
    """

    nickname: str = Field(max_length=128)
    is_merchant: bool
    month_order_count: int | None = Field(default=None, ge=0)
    month_completion_ratio: ExactDecimal | None = Field(default=None, ge=0, le=1)
    positive_feedback_ratio: ExactDecimal | None = Field(default=None, ge=0, le=1)


class MarketAdvertisement(_Frozen):
    provider_id: str
    advertisement_id: str = Field(min_length=1, max_length=64)
    pair: TradingPair
    direction: TradeDirection
    price: PositiveDecimal = Field(description="Fiat per unit of asset.")
    available_quantity: NonNegativeDecimal = Field(description="Tradable asset quantity.")
    limits: OrderLimits
    payment_method_ids: tuple[str, ...]
    payment_window_minutes: int | None = Field(default=None, ge=0)
    merchant: MerchantStatistics
    data_mode: DataMode


class AdvertisementQuery(_Frozen):
    pair: TradingPair
    direction: TradeDirection
    payment_method_id: str | None = Field(default=None, min_length=1, max_length=64)
    limit: int = Field(default=10, ge=1, le=20)


class AdvertisementPage(_Frozen):
    query: AdvertisementQuery
    advertisements: tuple[MarketAdvertisement, ...]
    freshness: DataFreshness
    #: True if the provider caps results so the page may not be the whole market.
    truncated_by_provider: bool


class MarketAvailability(_Frozen):
    pair: TradingPair
    available: bool
    payment_methods: tuple[PaymentMethod, ...]
    freshness: DataFreshness
    note: str | None = None
