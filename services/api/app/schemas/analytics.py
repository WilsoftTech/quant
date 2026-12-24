"""API schemas for aggregated history and market analytics (Phase 04).

Every spread here is gross: best sell minus best buy, before any charge. Decimals serialize as
strings.
"""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.domain.market import TradingPair
from app.domain.market_analytics import (
    Bucket,
    DailyUptime,
    PairStats,
    RailStats,
    SpreadBucket,
)
from app.domain.provider import DataFreshness, DataMode


class _Schema(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AggregateHistory(_Schema):
    pair: TradingPair
    provider_id: str
    data_mode: DataMode
    bucket: Bucket
    hours: int
    buy_method: str = Field(description="Rail of the buy side (USER_BUYS_ASSET).")
    sell_method: str = Field(description="Rail of the sell side (USER_SELLS_ASSET).")
    #: Start of the newest bucket with any attempt. None when nothing was stored.
    latest_bucket: AwareDatetime | None
    buckets: list[SpreadBucket]


class AnalyticsSummary(_Schema):
    pair: TradingPair
    provider_id: str
    data_mode: DataMode
    days: int
    timezone: str = Field(description="Days and hours of the day are in this time zone.")
    generated_at: AwareDatetime = Field(description="When this report was computed.")
    freshness: DataFreshness = Field(
        description=(
            "Age of the data behind the report: the newest successful observation. "
            "UNAVAILABLE when nothing was stored; STALE when ingestion stopped."
        )
    )
    rails: list[RailStats]
    pairs: list[PairStats]
    uptime: list[DailyUptime]
