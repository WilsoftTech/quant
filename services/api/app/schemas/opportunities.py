"""API schemas for the arbitrage and profitability engine (Phase 03).

Decimals serialize as JSON strings. Advertisers appear only as keyed pseudonyms. Every
opportunity carries its data mode, freshness and the cost-profile version it was computed with.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Final, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.domain.costs import CostProfile
from app.domain.market import TradeDirection, TradingPair
from app.domain.merchant import MerchantScore
from app.domain.opportunity import (
    CostLine,
    EvaluationWarning,
    OpportunityKind,
    Profitability,
    SizeBound,
    Thresholds,
)
from app.domain.opportunity_lifecycle import EndReason, OpportunityState
from app.domain.provider import DataFreshness, DataMode
from app.schemas.ingestion import AdvertisementView

#: Shown with every opportunity. The engine analyses; it never trades.
DISCLAIMER: Final = (
    "Indicative analysis of public advertisements, not financial advice. Prices and limits "
    "change within seconds: verify every figure on Binance before acting."
)


class _Schema(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LegView(_Schema):
    direction: TradeDirection
    payment_method_id: str
    observed_at: AwareDatetime
    advertisement: AdvertisementView
    counterparty: MerchantScore


class OpportunityView(_Schema):
    id: str
    state: OpportunityState
    freshness: DataFreshness = Field(description="Of the older leg, evaluated at read time.")
    detected_at: AwareDatetime
    activated_at: AwareDatetime | None
    last_evaluated_at: AwareDatetime
    ended_at: AwareDatetime | None
    end_reason: EndReason | None
    evaluations: int
    kind: OpportunityKind
    profitability: Profitability
    provider_id: str
    data_mode: DataMode
    pair: TradingPair
    buy: LegView
    sell: LegView
    quantity: Decimal = Field(description="Asset bought and sold.")
    fiat_paid: Decimal
    fiat_received: Decimal
    gross_profit: Decimal
    gross_spread_ratio: Decimal = Field(description="Fraction: 0.0125 = 1.25 %.")
    costs: list[CostLine]
    total_costs: Decimal | None = Field(description="Null when any cost is unknown.")
    net_profit: Decimal | None = Field(description="Null when any cost is unknown.")
    net_return_ratio: Decimal | None = Field(description="Net profit / capital required.")
    capital_required: Decimal
    unknown_costs: list[str]
    limits_verified: bool
    size_bound_by: list[SizeBound]
    worst_case_minutes: int | None
    warnings: list[EvaluationWarning]
    cost_profile_version: str | None
    disclaimer: str = DISCLAIMER


class CostProfileSummary(_Schema):
    version: str
    source: str
    as_of: str
    content_sha256: str | None
    capital_ceiling: Decimal | None
    unknown_items: list[str]


class OpportunityEngineStatus(_Schema):
    enabled: bool
    provider_id: str
    data_mode: DataMode
    cost_profile: CostProfileSummary | None = Field(
        description="Null when no cost profile is configured: every opportunity is GROSS_ONLY."
    )
    thresholds: Thresholds
    max_per_rail_pair: int
    retention_days: int
    evaluations: int
    last_evaluated_at: AwareDatetime | None
    fresh_slices: int
    total_slices: int
    open_opportunities: int
    active_opportunities: int = Field(description="Open and still backed by fresh data.")
    detected_total: int
    ended_total: int
    pending_writes: int
    last_flush_at: AwareDatetime | None
    last_flush_failed: bool
    disclaimer: str = DISCLAIMER


class CostProfileStatus(_Schema):
    configured: bool
    profile: CostProfile | None
    unknown_items: list[str]


class MerchantSummaryView(_Schema):
    """An advertiser currently listed in the fresh snapshots (from memory)."""

    advertiser_key: str = Field(description="Keyed pseudonym; never the nickname.")
    is_merchant: bool
    month_order_count: int | None
    month_completion_ratio: Decimal | None
    positive_feedback_ratio: Decimal | None
    score: MerchantScore
    listings: int = Field(description="Ads currently listed across the polled slices.")
    directions: list[TradeDirection]
    payment_method_ids: list[str]


class MerchantDetailView(_Schema):
    """Stored history of one advertiser (bounded by the 7-day ad retention)."""

    advertiser_key: str
    is_merchant: bool
    month_order_count: int | None
    month_completion_ratio: Decimal | None
    positive_feedback_ratio: Decimal | None
    score: MerchantScore
    ad_observations: int
    snapshots: int
    days_observed: int
    first_seen_at: AwareDatetime
    last_seen_at: AwareDatetime
    directions: list[TradeDirection]
    payment_method_ids: list[str]
    history_window_days: int


OpportunityListState = Literal["active", "all"]
