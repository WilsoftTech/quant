"""API schemas for market-data ingestion (Phase 02).

Decimal values serialize as JSON strings. Advertiser nicknames are never exposed: only the
keyed pseudonym ``advertiser_key`` (docs/decisions/0008).
"""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.domain.ingestion import (
    AlertSeverity,
    AlertType,
    CycleOutcome,
    SnapshotStatus,
    SnapshotSummary,
)
from app.domain.market import LimitUnit, TradeDirection, TradingPair
from app.domain.provider import DataFreshness, DataMode


class _Schema(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AlertView(_Schema):
    alert_type: AlertType
    severity: AlertSeverity
    message: str
    opened_at: AwareDatetime
    resolved_at: AwareDatetime | None = None
    provider_id: str


class RetentionView(_Schema):
    advertisement_days: int
    market_summary_days: int
    health_check_days: int
    alert_days: int


class RetentionRun(_Schema):
    ran_at: AwareDatetime
    advertisements: int
    market_snapshots: int
    health_checks: int
    alerts: int


class IngestionStatus(_Schema):
    """Scheduler state. ``enabled`` is false until INGESTION_ENABLED=true."""

    enabled: bool
    running: bool
    provider_id: str
    data_mode: DataMode
    pair: TradingPair
    payment_method_ids: list[str]
    queries: int
    interval_seconds: int
    request_spacing_seconds: float
    ads_per_query: int
    flush_interval_seconds: int
    stale_after_seconds: int
    storage_configured: bool
    running_since: AwareDatetime | None
    cycles_completed: int
    last_cycle_started_at: AwareDatetime | None
    last_cycle_finished_at: AwareDatetime | None
    last_cycle_outcome: CycleOutcome | None
    last_cycle_rate_limited: bool
    consecutive_failed_cycles: int
    backoff_level: int
    next_cycle_at: AwareDatetime | None
    buffered_snapshots: int
    dropped_snapshots: int
    last_flush_at: AwareDatetime | None
    last_flush_failed: bool
    retention: RetentionView
    last_retention: RetentionRun | None
    freshness_counts: dict[str, int] = Field(
        description="Number of market slices per freshness state (LIVE, STALE, MOCK, ...)."
    )
    active_alerts: list[AlertView]


class AdvertisementView(_Schema):
    rank: int
    advertisement_id: str
    price: Decimal = Field(description="Fiat per unit of asset.")
    available_quantity: Decimal = Field(description="Tradable asset quantity.")
    min_limit: Decimal
    max_limit: Decimal
    limit_unit: LimitUnit
    limit_unit_verified: bool
    payment_method_ids: list[str]
    payment_window_minutes: int | None
    advertiser_key: str = Field(description="Keyed pseudonym; never the advertiser nickname.")
    is_merchant: bool
    month_order_count: int | None
    month_completion_ratio: Decimal | None = Field(description="Fraction in [0, 1].")
    positive_feedback_ratio: Decimal | None = Field(description="Fraction in [0, 1].")


class LatestSnapshot(_Schema):
    """Newest data for one market slice (pair, direction, payment method), from memory."""

    key: str
    pair: TradingPair
    direction: TradeDirection
    payment_method_id: str
    provider_id: str
    data_mode: DataMode
    freshness: DataFreshness
    truncated_by_provider: bool
    summary: SnapshotSummary | None
    advertisements: list[AdvertisementView]
    last_attempt_at: AwareDatetime | None
    last_attempt_status: SnapshotStatus | None
    last_error_code: str | None


class HistoryPointView(_Schema):
    observed_at: AwareDatetime
    status: SnapshotStatus
    error_code: str | None
    ad_count: int
    best_price: Decimal | None
    worst_price: Decimal | None
    total_available_quantity: Decimal | None
    merchant_ad_count: int | None


class MarketHistory(_Schema):
    pair: TradingPair
    direction: TradeDirection
    payment_method_id: str
    provider_id: str
    data_mode: DataMode
    hours: int
    truncated: bool = Field(description="True when the point limit cut the window short.")
    points: list[HistoryPointView]


AlertState = Literal["active", "all"]
