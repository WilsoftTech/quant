from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.domain.market import PaymentMethod, TradingPair
from app.domain.provider import DataFreshness, DataMode


class MarketError(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    message: str
    retryable: bool


class SupportedMarket(BaseModel):
    """A configured market and its current availability at the active provider.

    ``availability`` is ``UNAVAILABLE`` (with ``error``) when the provider could not be reached.
    No substitute data is ever returned in that case.
    """

    model_config = ConfigDict(extra="forbid")

    pair: TradingPair
    symbol: str
    provider_id: str
    data_mode: DataMode
    availability: Literal["AVAILABLE", "UNAVAILABLE"]
    payment_methods: list[PaymentMethod]
    freshness: DataFreshness
    note: str | None = None
    error: MarketError | None = None
