"""Response schemas for the Binance P2P Skill public endpoints.

Source: Binance P2P Skill v1.1.0 (https://github.com/binance/binance-skills-hub,
skills/binance/p2p/SKILL.md). The skill documents the endpoint paths and parameters but not
the response schema of the public endpoints; the fields below were observed in live responses
on 2026-12-20 (see docs/api/BINANCE_P2P_FEASIBILITY.md). Unknown fields are ignored so that
additive changes by Binance do not break parsing; missing required fields fail validation.

Numbers must be parsed from JSON as ``Decimal`` (``json.loads(..., parse_float=Decimal)``)
before they reach these models; the models reject binary floats.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.domain.market import ExactDecimal


class _Raw(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class BinanceEnvelope(_Raw):
    code: str
    message: str | None = None
    success: bool
    data: Any = None


class RawTradeMethod(_Raw):
    identifier: str = Field(min_length=1)
    trade_method_name: str = Field(alias="tradeMethodName", min_length=1)


class RawAdvertiser(_Raw):
    nick_name: str = Field(alias="nickName")
    user_type: str | None = Field(default=None, alias="userType")
    month_order_count: int | None = Field(default=None, alias="monthOrderCount", ge=0)
    month_finish_rate: ExactDecimal | None = Field(
        default=None, alias="monthFinishRate", ge=0, le=1
    )
    positive_rate: ExactDecimal | None = Field(default=None, alias="positiveRate", ge=0, le=1)


class RawAdItem(_Raw):
    ad_no: str = Field(alias="adNo", min_length=1, max_length=64)
    price: ExactDecimal = Field(gt=0)
    fiat: str
    asset: str
    min_trans_amount: ExactDecimal = Field(alias="minTransAmount", ge=0)
    max_trans_amount: ExactDecimal = Field(alias="maxTransAmount", ge=0)
    tradable_amount: ExactDecimal = Field(alias="tradableAmount", ge=0)
    pay_time_limit: int | None = Field(default=None, alias="payTimeLimit", ge=0)
    trade_methods: list[str] = Field(alias="tradeMethods")
    advertiser: RawAdvertiser


class RawAdList(_Raw):
    items: list[RawAdItem]
