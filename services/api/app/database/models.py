"""ORM models. Only tables required by implemented functionality exist.

Timestamps are ``timestamptz`` and always written in UTC. Financial values use the NUMERIC
aliases from ``app.database.types``; floating-point columns are never used for money.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    SmallInteger,
    String,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.database.types import CryptoAmount, ExchangeRateValue, FiatAmount, RatioValue

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class DataProvider(Base):
    """Registry of market-data providers known to the platform."""

    __tablename__ = "data_providers"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(128))
    data_mode: Mapped[str] = mapped_column(String(8))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (CheckConstraint("data_mode IN ('LIVE', 'MOCK')", name="data_mode"),)


class ProviderHealthCheck(Base):
    """One row per executed (non-cached) provider health probe."""

    __tablename__ = "provider_health_checks"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    provider_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("data_providers.id", ondelete="RESTRICT")
    )
    status: Mapped[str] = mapped_column(String(16))
    data_mode: Mapped[str] = mapped_column(String(8))
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(String(64))

    __table_args__ = (
        CheckConstraint(
            "status IN ('HEALTHY', 'DEGRADED', 'UNAVAILABLE', 'DISABLED', 'UNKNOWN')",
            name="status",
        ),
        CheckConstraint("latency_ms IS NULL OR latency_ms >= 0", name="latency_non_negative"),
        Index("ix_provider_health_checks_provider_checked", "provider_id", "checked_at"),
    )


class TradingPairRecord(Base):
    """Reference data: trading pairs the platform supports."""

    __tablename__ = "trading_pairs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    asset_code: Mapped[str] = mapped_column(String(10))
    fiat_code: Mapped[str] = mapped_column(String(3))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("asset_code", "fiat_code", name="uq_trading_pairs_asset_fiat"),
        CheckConstraint("fiat_code ~ '^[A-Z]{3}$'", name="fiat_code_iso4217"),
        CheckConstraint("asset_code ~ '^[A-Z0-9]{2,10}$'", name="asset_code_format"),
    )


_DIRECTION_CHECK = "direction IN ('USER_BUYS_ASSET', 'USER_SELLS_ASSET')"


class MarketSnapshot(Base):
    """One ingestion query attempt: a market summary (status OK) or a failure (FAILED).

    Retention: ``MARKET_SUMMARY_RETENTION_DAYS`` (default 90). See docs/decisions/0008.
    """

    __tablename__ = "market_snapshots"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    provider_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("data_providers.id", ondelete="RESTRICT")
    )
    asset_code: Mapped[str] = mapped_column(String(10))
    fiat_code: Mapped[str] = mapped_column(String(3))
    direction: Mapped[str] = mapped_column(String(16))
    payment_method_id: Mapped[str] = mapped_column(String(64))
    data_mode: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(8))
    error_code: Mapped[str | None] = mapped_column(String(64))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    ad_count: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    truncated_by_provider: Mapped[bool] = mapped_column(Boolean, server_default="false")
    best_price: Mapped[Decimal | None] = mapped_column(ExchangeRateValue)
    worst_price: Mapped[Decimal | None] = mapped_column(ExchangeRateValue)
    total_available_quantity: Mapped[Decimal | None] = mapped_column(CryptoAmount)
    merchant_ad_count: Mapped[int | None] = mapped_column(SmallInteger)

    advertisements: Mapped[list[AdvertisementSnapshot]] = relationship(
        back_populates="snapshot",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="AdvertisementSnapshot.rank",
    )

    __table_args__ = (
        CheckConstraint(_DIRECTION_CHECK, name="direction"),
        CheckConstraint("data_mode IN ('LIVE', 'MOCK')", name="data_mode"),
        CheckConstraint("status IN ('OK', 'FAILED')", name="status"),
        CheckConstraint("(status = 'OK') = (error_code IS NULL)", name="status_error_code"),
        CheckConstraint("ad_count >= 0 AND ad_count <= 20", name="ad_count_range"),
        CheckConstraint("best_price IS NULL OR best_price > 0", name="best_price_positive"),
        CheckConstraint("latency_ms IS NULL OR latency_ms >= 0", name="latency_non_negative"),
        Index(
            "ix_market_snapshots_series",
            "provider_id",
            "asset_code",
            "fiat_code",
            "direction",
            "payment_method_id",
            "observed_at",
        ),
        Index("ix_market_snapshots_observed_at", "observed_at"),
    )


class AdvertisementSnapshot(Base):
    """One advertisement inside a successful market snapshot, ranked best price first.

    Advertiser nicknames are never stored: ``advertiser_key`` is a keyed HMAC pseudonym.
    Retention: ``ADVERTISEMENT_RETENTION_DAYS`` (default 7). See docs/decisions/0008.
    """

    __tablename__ = "advertisement_snapshots"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    snapshot_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("market_snapshots.id", ondelete="CASCADE")
    )
    rank: Mapped[int] = mapped_column(SmallInteger)
    advertisement_id: Mapped[str] = mapped_column(String(64))
    price: Mapped[Decimal] = mapped_column(ExchangeRateValue)
    available_quantity: Mapped[Decimal] = mapped_column(CryptoAmount)
    min_limit: Mapped[Decimal] = mapped_column(CryptoAmount)
    max_limit: Mapped[Decimal] = mapped_column(CryptoAmount)
    limit_unit: Mapped[str] = mapped_column(String(8))
    limit_unit_verified: Mapped[bool] = mapped_column(Boolean)
    payment_method_ids: Mapped[list[str]] = mapped_column(ARRAY(String(64)))
    payment_window_minutes: Mapped[int | None] = mapped_column(SmallInteger)
    advertiser_key: Mapped[str] = mapped_column(String(32))
    is_merchant: Mapped[bool] = mapped_column(Boolean)
    month_order_count: Mapped[int | None] = mapped_column(Integer)
    month_completion_ratio: Mapped[Decimal | None] = mapped_column(RatioValue)
    positive_feedback_ratio: Mapped[Decimal | None] = mapped_column(RatioValue)

    snapshot: Mapped[MarketSnapshot] = relationship(back_populates="advertisements")

    __table_args__ = (
        UniqueConstraint("snapshot_id", "rank", name="uq_advertisement_snapshots_snapshot_rank"),
        CheckConstraint("rank >= 1 AND rank <= 20", name="rank_range"),
        CheckConstraint("price > 0", name="price_positive"),
        CheckConstraint(
            "available_quantity >= 0 AND min_limit >= 0 AND max_limit >= min_limit",
            name="quantities",
        ),
        CheckConstraint("limit_unit IN ('ASSET', 'FIAT')", name="limit_unit"),
        CheckConstraint(
            "month_completion_ratio IS NULL OR "
            "(month_completion_ratio >= 0 AND month_completion_ratio <= 1)",
            name="completion_ratio_range",
        ),
        CheckConstraint(
            "positive_feedback_ratio IS NULL OR "
            "(positive_feedback_ratio >= 0 AND positive_feedback_ratio <= 1)",
            name="positive_ratio_range",
        ),
        CheckConstraint("advertiser_key ~ '^[0-9a-f]{32}$'", name="advertiser_key_format"),
    )


class ProviderAlert(Base):
    """A provider or data-quality alert. At most one open alert per provider and type."""

    __tablename__ = "provider_alerts"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    provider_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("data_providers.id", ondelete="RESTRICT")
    )
    alert_type: Mapped[str] = mapped_column(String(32))
    severity: Mapped[str] = mapped_column(String(16))
    message: Mapped[str] = mapped_column(String(500))
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(
            "alert_type IN ('PROVIDER_UNAVAILABLE', 'PROVIDER_RATE_LIMITED', 'DATA_STALE')",
            name="alert_type",
        ),
        CheckConstraint("severity IN ('WARNING', 'CRITICAL')", name="severity"),
        CheckConstraint("resolved_at IS NULL OR resolved_at >= opened_at", name="resolved_order"),
        Index(
            "uq_provider_alerts_open",
            "provider_id",
            "alert_type",
            unique=True,
            postgresql_where=text("resolved_at IS NULL"),
        ),
        Index("ix_provider_alerts_opened_at", "opened_at"),
    )


class CostProfileRecord(Base):
    """A cost profile the engine has used, identified by the SHA-256 of its file.

    The profile values themselves stay in the operator's file; this row records which version
    (source, as-of date, hash) produced an opportunity. See docs/decisions/0009.
    """

    __tablename__ = "cost_profiles"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    version: Mapped[str] = mapped_column(String(64))
    content_sha256: Mapped[str] = mapped_column(String(64), unique=True)
    source: Mapped[str] = mapped_column(String(500))
    as_of: Mapped[date] = mapped_column(Date)
    first_loaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("content_sha256 ~ '^[0-9a-f]{64}$'", name="content_sha256_format"),
    )


_OPPORTUNITY_STATES = "'DETECTED', 'ACTIVE', 'EXPIRED', 'INVALIDATED'"


class OpportunityRecord(Base):
    """One detected arbitrage cycle and its lifecycle (docs/decisions/0010).

    Key figures are NUMERIC columns; ``details`` holds the full evaluation (legs, cost lines,
    warnings) as JSON with decimals as strings, so the opportunity can be recomputed exactly.
    Retention: ``OPPORTUNITY_RETENTION_DAYS`` (default 90) after it ended.
    """

    __tablename__ = "opportunities"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    public_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), unique=True)
    opportunity_key: Mapped[str] = mapped_column(String(300))
    provider_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("data_providers.id", ondelete="RESTRICT")
    )
    data_mode: Mapped[str] = mapped_column(String(8))
    asset_code: Mapped[str] = mapped_column(String(10))
    fiat_code: Mapped[str] = mapped_column(String(3))
    kind: Mapped[str] = mapped_column(String(16))
    state: Mapped[str] = mapped_column(String(16))
    profitability: Mapped[str] = mapped_column(String(16))
    buy_payment_method_id: Mapped[str] = mapped_column(String(64))
    sell_payment_method_id: Mapped[str] = mapped_column(String(64))
    buy_advertisement_id: Mapped[str] = mapped_column(String(64))
    sell_advertisement_id: Mapped[str] = mapped_column(String(64))
    buy_price: Mapped[Decimal] = mapped_column(ExchangeRateValue)
    sell_price: Mapped[Decimal] = mapped_column(ExchangeRateValue)
    quantity: Mapped[Decimal] = mapped_column(CryptoAmount)
    fiat_paid: Mapped[Decimal] = mapped_column(FiatAmount)
    fiat_received: Mapped[Decimal] = mapped_column(FiatAmount)
    gross_profit: Mapped[Decimal] = mapped_column(FiatAmount)
    gross_spread_ratio: Mapped[Decimal] = mapped_column(RatioValue)
    total_costs: Mapped[Decimal | None] = mapped_column(FiatAmount)
    net_profit: Mapped[Decimal | None] = mapped_column(FiatAmount)
    net_return_ratio: Mapped[Decimal | None] = mapped_column(RatioValue)
    capital_required: Mapped[Decimal] = mapped_column(FiatAmount)
    limits_verified: Mapped[bool] = mapped_column(Boolean)
    cost_profile_version: Mapped[str | None] = mapped_column(String(64))
    cost_profile_sha256: Mapped[str | None] = mapped_column(String(64))
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_evaluated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    end_reason: Mapped[str | None] = mapped_column(String(32))
    details: Mapped[dict[str, object]] = mapped_column(JSONB)

    __table_args__ = (
        CheckConstraint("data_mode IN ('LIVE', 'MOCK')", name="data_mode"),
        CheckConstraint("kind IN ('SAME_RAIL', 'CROSS_RAIL')", name="kind"),
        CheckConstraint(f"state IN ({_OPPORTUNITY_STATES})", name="state"),
        CheckConstraint("profitability IN ('NET_PROFITABLE', 'GROSS_ONLY')", name="profitability"),
        CheckConstraint(
            "(profitability = 'NET_PROFITABLE') = (net_profit IS NOT NULL)",
            name="net_profit_known",
        ),
        CheckConstraint(
            "(state IN ('DETECTED', 'ACTIVE')) = (ended_at IS NULL)", name="ended_consistent"
        ),
        CheckConstraint("(ended_at IS NULL) = (end_reason IS NULL)", name="end_reason_consistent"),
        CheckConstraint("buy_price > 0 AND sell_price > buy_price", name="prices"),
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint("gross_profit > 0", name="gross_profit_positive"),
        CheckConstraint("ended_at IS NULL OR ended_at >= detected_at", name="ended_order"),
        Index("ix_opportunities_state", "state"),
        Index("ix_opportunities_detected_at", "detected_at"),
    )
