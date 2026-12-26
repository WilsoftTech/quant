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
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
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
    """A set of verified costs the engine has used, identified by its fingerprint.

    ``composition`` lists the settlement-profile version and every tariff version (key, version,
    hash) in the set. Those rows are immutable, so any stored result can be recomputed.
    """

    __tablename__ = "cost_profiles"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    version: Mapped[str] = mapped_column(String(64))
    content_sha256: Mapped[str] = mapped_column(String(64), unique=True)
    source: Mapped[str] = mapped_column(String(500))
    as_of: Mapped[date] = mapped_column(Date)
    first_loaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    composition: Mapped[dict[str, object] | None] = mapped_column(JSONB)

    __table_args__ = (
        CheckConstraint("content_sha256 ~ '^[0-9a-f]{64}$'", name="content_sha256_format"),
    )


class TariffVersionRecord(Base):
    """One immutable version of a tariff (docs/decisions/0012). Append-only: a trigger rejects
    UPDATE and DELETE. Its review status is derived from ``cost_reviews``, never stored here."""

    __tablename__ = "tariff_versions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tariff_key: Mapped[str] = mapped_column(String(80))
    version: Mapped[int] = mapped_column(Integer)
    provider: Mapped[str] = mapped_column(String(64))
    service: Mapped[str] = mapped_column(String(32))
    payment_method_id: Mapped[str | None] = mapped_column(String(64))
    description: Mapped[str] = mapped_column(String(300))
    amount_currency: Mapped[str] = mapped_column(String(10))
    fee_currency: Mapped[str] = mapped_column(String(10))
    deduction: Mapped[str | None] = mapped_column(String(24))
    tax_inclusive: Mapped[bool | None] = mapped_column(Boolean)
    zero_evidence: Mapped[str | None] = mapped_column(String(1000))
    effective_from: Mapped[date | None] = mapped_column(Date)
    effective_to: Mapped[date | None] = mapped_column(Date)
    source_url: Mapped[str] = mapped_column(String(500))
    source_title: Mapped[str] = mapped_column(String(300))
    source_retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    source_published_on: Mapped[date | None] = mapped_column(Date)
    source_sha256: Mapped[str | None] = mapped_column(String(64))
    source_excerpt: Mapped[str] = mapped_column(String(1000))
    open_questions: Mapped[list[str]] = mapped_column(JSONB)
    content_sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(String(100))

    brackets: Mapped[list[TariffBracketRecord]] = relationship(
        order_by="TariffBracketRecord.position"
    )
    reviews: Mapped[list[CostReviewRecord]] = relationship(order_by="CostReviewRecord.id")

    __table_args__ = (
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("content_sha256 ~ '^[0-9a-f]{64}$'", name="content_sha256"),
        CheckConstraint(
            "source_sha256 IS NULL OR source_sha256 ~ '^[0-9a-f]{64}$'", name="source_sha256"
        ),
        CheckConstraint(
            "effective_to IS NULL OR effective_from IS NULL OR effective_to >= effective_from",
            name="effective_order",
        ),
        UniqueConstraint("tariff_key", "version", name="uq_tariff_versions_key_version"),
    )


class TariffBracketRecord(Base):
    """Charge for one amount range. NUMERIC only: UGX and USDT charges share the columns."""

    __tablename__ = "tariff_brackets"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tariff_version_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("tariff_versions.id", ondelete="RESTRICT")
    )
    position: Mapped[int] = mapped_column(SmallInteger)
    min_amount: Mapped[Decimal] = mapped_column(CryptoAmount)
    max_amount: Mapped[Decimal | None] = mapped_column(CryptoAmount)
    fixed: Mapped[Decimal] = mapped_column(CryptoAmount)
    ratio: Mapped[Decimal] = mapped_column(RatioValue)
    minimum: Mapped[Decimal | None] = mapped_column(CryptoAmount)
    maximum: Mapped[Decimal | None] = mapped_column(CryptoAmount)

    __table_args__ = (
        CheckConstraint(
            "min_amount >= 0 AND (max_amount IS NULL OR max_amount >= min_amount)", name="amounts"
        ),
        CheckConstraint(
            "fixed >= 0 AND ratio >= 0 AND ratio < 1 AND (minimum IS NULL OR minimum >= 0) "
            "AND (maximum IS NULL OR maximum >= COALESCE(minimum, 0))",
            name="charges",
        ),
        UniqueConstraint(
            "tariff_version_id", "position", name="uq_tariff_brackets_version_position"
        ),
    )


class SettlementProfileRecord(Base):
    """One immutable version of the operator's settlement profile. Append-only."""

    __tablename__ = "settlement_profiles"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    profile_key: Mapped[str] = mapped_column(String(80))
    version: Mapped[int] = mapped_column(Integer, unique=True)
    description: Mapped[str] = mapped_column(String(300))
    asset_code: Mapped[str] = mapped_column(String(10))
    fiat_code: Mapped[str] = mapped_column(String(3))
    p2p_tariffs: Mapped[dict[str, object]] = mapped_column(JSONB)
    routes: Mapped[list[dict[str, object]]] = mapped_column(JSONB)
    capital_ceiling: Mapped[Decimal] = mapped_column(FiatAmount)
    max_ad_share: Mapped[Decimal] = mapped_column(RatioValue)
    min_counterparty_orders: Mapped[int] = mapped_column(Integer)
    accept_unverified_ad_limits: Mapped[bool] = mapped_column(Boolean)
    slippage_ratio: Mapped[Decimal] = mapped_column(RatioValue)
    risk_ratio: Mapped[Decimal] = mapped_column(RatioValue)
    fixed_buffer: Mapped[Decimal] = mapped_column(FiatAmount)
    content_sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(String(100))

    reviews: Mapped[list[CostReviewRecord]] = relationship(order_by="CostReviewRecord.id")

    __table_args__ = (
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("content_sha256 ~ '^[0-9a-f]{64}$'", name="content_sha256"),
        CheckConstraint(
            "capital_ceiling > 0 AND max_ad_share > 0 AND max_ad_share <= 1 "
            "AND min_counterparty_orders >= 0",
            name="limits",
        ),
        CheckConstraint(
            "slippage_ratio >= 0 AND slippage_ratio < 1 AND risk_ratio >= 0 AND risk_ratio < 1 "
            "AND fixed_buffer >= 0",
            name="buffers",
        ),
    )


class CostReviewRecord(Base):
    """A reviewer's decision about one exact content hash. Append-only: the newest one counts."""

    __tablename__ = "cost_reviews"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tariff_version_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("tariff_versions.id", ondelete="RESTRICT")
    )
    settlement_profile_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("settlement_profiles.id", ondelete="RESTRICT")
    )
    decision: Mapped[str] = mapped_column(String(16))
    reviewer: Mapped[str] = mapped_column(String(100))
    reviewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    content_sha256: Mapped[str] = mapped_column(String(64))
    note: Mapped[str] = mapped_column(String(1000))
    effective_from: Mapped[date | None] = mapped_column(Date)
    reverify_by: Mapped[date | None] = mapped_column(Date)
    evidence_sha256: Mapped[str | None] = mapped_column(String(64))

    __table_args__ = (
        CheckConstraint(
            "(tariff_version_id IS NULL) <> (settlement_profile_id IS NULL)", name="one_subject"
        ),
        CheckConstraint("decision IN ('VERIFIED', 'REJECTED')", name="decision"),
        CheckConstraint(
            "decision <> 'VERIFIED' OR (effective_from IS NOT NULL AND reverify_by IS NOT NULL)",
            name="verification_dates",
        ),
        CheckConstraint("content_sha256 ~ '^[0-9a-f]{64}$'", name="content_sha256"),
        CheckConstraint(
            "evidence_sha256 IS NULL OR evidence_sha256 ~ '^[0-9a-f]{64}$'", name="evidence_sha256"
        ),
        Index("ix_cost_reviews_tariff_version_id", "tariff_version_id"),
        Index("ix_cost_reviews_settlement_profile_id", "settlement_profile_id"),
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
    gate_status: Mapped[str] = mapped_column(String(8), server_default="BLOCKED")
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
        CheckConstraint("gate_status IN ('PASSED', 'BLOCKED')", name="gate_status"),
        CheckConstraint(
            "(net_profit IS NULL AND net_return_ratio IS NULL AND total_costs IS NULL) OR "
            "(gate_status = 'PASSED' AND data_mode = 'LIVE' AND cost_profile_sha256 IS NOT NULL)",
            name="net_needs_gate",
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


class NotificationDelivery(Base):
    """One alert decision: sent, suppressed (and why) or failed (and why). Phase 05.

    ``dedup_key`` makes every decision happen once: one "new" and one "ended" message per
    opportunity, one per provider-alert transition, one digest a day. Only a hash of the text is
    stored, with a short title; the text itself can be rebuilt from the opportunity row.
    """

    __tablename__ = "notification_deliveries"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    dedup_key: Mapped[str] = mapped_column(String(200), unique=True)
    channel: Mapped[str] = mapped_column(String(16))
    kind: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16))
    #: Suppression reason or delivery error code. Never Telegram's free text.
    reason: Mapped[str | None] = mapped_column(String(48))
    subject: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(200))
    data_mode: Mapped[str | None] = mapped_column(String(8))
    payload_sha256: Mapped[str | None] = mapped_column(String(64))
    attempts: Mapped[int] = mapped_column(SmallInteger, default=0)
    http_status: Mapped[int | None] = mapped_column(SmallInteger)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(
            "kind IN ('OPPORTUNITY_NEW', 'OPPORTUNITY_ENDED', 'PROVIDER_ALERT_OPENED', "
            "'PROVIDER_ALERT_RESOLVED', 'DAILY_DIGEST', 'TEST')",
            name="kind",
        ),
        CheckConstraint("status IN ('SENT', 'SUPPRESSED', 'FAILED')", name="status"),
        CheckConstraint(
            "(status = 'SENT' AND sent_at IS NOT NULL AND reason IS NULL) OR "
            "(status <> 'SENT' AND sent_at IS NULL AND reason IS NOT NULL)",
            name="status_fields",
        ),
        CheckConstraint("data_mode IS NULL OR data_mode IN ('LIVE', 'MOCK')", name="mode"),
        CheckConstraint("payload_sha256 IS NULL OR payload_sha256 ~ '^[0-9a-f]{64}$'", name="sha"),
        CheckConstraint("attempts >= 0", name="attempts"),
        Index("ix_notification_deliveries_decided_at", "decided_at"),
    )


# ----------------------------------------------------------------------------------------
# Phase 06: paper trading and backtesting. Everything here is simulated and labelled PAPER.
# ----------------------------------------------------------------------------------------

_TRADE_OUTCOMES = "'COMPLETED', 'MISSED', 'CANCELLED', 'TIMED_OUT', 'STRANDED', 'ABANDONED'"


class StrategyRecord(Base):
    """One immutable version of a strategy (append-only: a trigger rejects UPDATE and DELETE)."""

    __tablename__ = "strategies"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    strategy_key: Mapped[str] = mapped_column(String(80))
    version: Mapped[int] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(String(300))
    content: Mapped[dict[str, object]] = mapped_column(JSONB)
    content_sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(String(100))

    __table_args__ = (
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("content_sha256 ~ '^[0-9a-f]{64}$'", name="content_sha256"),
        UniqueConstraint("strategy_key", "version", name="uq_strategies_key_version"),
    )


class SimulationRun(Base):
    """A backtest or a paper-trading run: its inputs, seed, data window and results.

    Retention: ``SIMULATION_RETENTION_DAYS`` (default 180) after it finished; its trades go with it.
    """

    __tablename__ = "simulation_runs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    public_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), unique=True)
    kind: Mapped[str] = mapped_column(String(16))
    result_mode: Mapped[str] = mapped_column(String(8), server_default="PAPER")
    status: Mapped[str] = mapped_column(String(16))
    end_reason: Mapped[str | None] = mapped_column(String(32))
    strategy_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("strategies.id", ondelete="RESTRICT")
    )
    provider_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("data_providers.id", ondelete="RESTRICT")
    )
    source_data_mode: Mapped[str] = mapped_column(String(8))
    seed: Mapped[int] = mapped_column(BigInteger)
    assumptions: Mapped[dict[str, object]] = mapped_column(JSONB)
    assumptions_sha256: Mapped[str] = mapped_column(String(64))
    stale_after_seconds: Mapped[int] = mapped_column(Integer)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    window_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    snapshots: Mapped[int] = mapped_column(Integer, server_default="0")
    ticks: Mapped[int] = mapped_column(Integer, server_default="0")
    inputs_sha256: Mapped[str | None] = mapped_column(String(64))
    results_sha256: Mapped[str | None] = mapped_column(String(64))
    cost_fingerprints: Mapped[list[str]] = mapped_column(JSONB)
    trades: Mapped[int] = mapped_column(Integer, server_default="0")
    filled: Mapped[int] = mapped_column(Integer, server_default="0")
    net_profit: Mapped[Decimal | None] = mapped_column(FiatAmount)
    return_on_capital: Mapped[Decimal | None] = mapped_column(RatioValue)
    metrics: Mapped[dict[str, object] | None] = mapped_column(JSONB)
    sensitivity: Mapped[list[dict[str, object]] | None] = mapped_column(JSONB)
    created_by: Mapped[str] = mapped_column(String(100))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("kind IN ('BACKTEST', 'PAPER')", name="kind"),
        CheckConstraint("result_mode = 'PAPER'", name="result_mode"),
        CheckConstraint("status IN ('RUNNING', 'COMPLETED', 'STOPPED', 'FAILED')", name="status"),
        CheckConstraint("(status = 'RUNNING') = (finished_at IS NULL)", name="finished"),
        CheckConstraint("source_data_mode IN ('LIVE', 'MOCK')", name="source_data_mode"),
        CheckConstraint("window_end IS NULL OR window_end >= window_start", name="window_order"),
        CheckConstraint("assumptions_sha256 ~ '^[0-9a-f]{64}$'", name="assumptions_sha256"),
        CheckConstraint(
            "trades >= 0 AND filled >= 0 AND filled <= trades AND snapshots >= 0 AND ticks >= 0",
            name="counts",
        ),
        Index("ix_simulation_runs_kind_started", "kind", "started_at"),
    )


class PaperTrade(Base):
    """One simulated cycle of a run. Never a real trade; never mixed with real books (Phase 07)."""

    __tablename__ = "paper_trades"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("simulation_runs.id", ondelete="CASCADE")
    )
    sequence: Mapped[int] = mapped_column(Integer)
    result_mode: Mapped[str] = mapped_column(String(8), server_default="PAPER")
    opportunity_key: Mapped[str] = mapped_column(String(300))
    outcome: Mapped[str] = mapped_column(String(16))
    miss_reason: Mapped[str | None] = mapped_column(String(32))
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    buy_payment_method_id: Mapped[str] = mapped_column(String(64))
    sell_payment_method_id: Mapped[str] = mapped_column(String(64))
    buy_price: Mapped[Decimal | None] = mapped_column(ExchangeRateValue)
    sell_price: Mapped[Decimal | None] = mapped_column(ExchangeRateValue)
    quantity: Mapped[Decimal | None] = mapped_column(CryptoAmount)
    fiat_paid: Mapped[Decimal | None] = mapped_column(FiatAmount)
    capital_required: Mapped[Decimal | None] = mapped_column(FiatAmount)
    net_profit: Mapped[Decimal | None] = mapped_column(FiatAmount)
    details: Mapped[dict[str, object]] = mapped_column(JSONB)

    __table_args__ = (
        CheckConstraint("result_mode = 'PAPER'", name="result_mode"),
        CheckConstraint(f"outcome IN ({_TRADE_OUTCOMES})", name="outcome"),
        CheckConstraint("(outcome = 'ABANDONED') = (net_profit IS NULL)", name="net_known"),
        CheckConstraint("(outcome = 'MISSED') = (miss_reason IS NOT NULL)", name="miss_reason"),
        CheckConstraint("sequence >= 1", name="sequence_positive"),
        CheckConstraint("decided_at >= detected_at", name="decided_order"),
        UniqueConstraint("run_id", "sequence", name="uq_paper_trades_run_sequence"),
        Index("ix_paper_trades_run_decided", "run_id", "decided_at"),
    )


# ----------------------------------------------------------------------------------------
# Phase 07: double-entry ledger, sources and reconciliation (migration 0007)
# ----------------------------------------------------------------------------------------
# Every table below except source_record_personal is append-only (trigger). The database also
# checks at commit that each journal entry has >= 2 postings balancing per currency.


class LedgerAccount(Base):
    __tablename__ = "ledger_accounts"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(200), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    account_type: Mapped[str] = mapped_column(String(16))
    currency: Mapped[str] = mapped_column(String(10))
    role: Mapped[str] = mapped_column(String(16))
    rails: Mapped[list[str]] = mapped_column(ARRAY(String(64)))
    content_sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(String(100))

    __table_args__ = (
        CheckConstraint(
            "account_type IN ('ASSET', 'LIABILITY', 'EQUITY', 'INCOME', 'EXPENSE')",
            name="account_type",
        ),
        CheckConstraint(
            "role IN ('GENERAL', 'EXCHANGE', 'EXCHANGE_FEE', 'CLEARING', 'CONVERSION')",
            name="role",
        ),
        CheckConstraint("content_sha256 ~ '^[0-9a-f]{64}$'", name="content_sha256"),
        UniqueConstraint("id", "currency", name="uq_ledger_accounts_id_currency"),
        Index(
            "uq_ledger_accounts_role_currency",
            "role",
            "currency",
            unique=True,
            postgresql_where=text("role <> 'GENERAL'"),
        ),
    )


class JournalEntryRecord(Base):
    __tablename__ = "journal_entries"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    public_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), unique=True)
    entry_key: Mapped[str] = mapped_column(String(160), unique=True)
    content_sha256: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(20))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    description: Mapped[str] = mapped_column(String(300))
    reverses_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("journal_entries.id", ondelete="RESTRICT"), unique=True
    )
    created_by: Mapped[str] = mapped_column(String(100))

    postings: Mapped[list[PostingRecord]] = relationship(
        back_populates="entry", order_by="PostingRecord.line"
    )

    __table_args__ = (
        CheckConstraint(
            "source IN ('MANUAL', 'OPENING', 'BINANCE_ORDER', 'STATEMENT_LINE', "
            "'RECLASSIFICATION', 'REVERSAL')",
            name="source",
        ),
        CheckConstraint("(source = 'REVERSAL') = (reverses_id IS NOT NULL)", name="reversal"),
        CheckConstraint("reverses_id IS NULL OR reverses_id <> id", name="not_self"),
        CheckConstraint("content_sha256 ~ '^[0-9a-f]{64}$'", name="content_sha256"),
        Index("ix_journal_entries_occurred", "occurred_at", "id"),
    )


class PostingRecord(Base):
    __tablename__ = "postings"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    entry_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("journal_entries.id", ondelete="RESTRICT")
    )
    line: Mapped[int] = mapped_column(SmallInteger)
    account_id: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(10))
    amount: Mapped[Decimal] = mapped_column(CryptoAmount)

    entry: Mapped[JournalEntryRecord] = relationship(back_populates="postings")
    account: Mapped[LedgerAccount] = relationship(
        primaryjoin="PostingRecord.account_id == LedgerAccount.id",
        foreign_keys="PostingRecord.account_id",
        viewonly=True,
    )

    __table_args__ = (
        CheckConstraint("amount <> 0", name="amount_nonzero"),
        CheckConstraint("line >= 1", name="line_positive"),
        ForeignKeyConstraint(
            ["account_id", "currency"],
            ["ledger_accounts.id", "ledger_accounts.currency"],
            name="fk_postings_account_id_ledger_accounts",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("entry_id", "line", name="uq_postings_entry_line"),
        Index("ix_postings_account", "account_id"),
    )


class TradeCycleRecord(Base):
    __tablename__ = "trade_cycles"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    cycle_key: Mapped[str] = mapped_column(String(80), unique=True)
    description: Mapped[str] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(String(100))


class TradeCycleEntry(Base):
    __tablename__ = "trade_cycle_entries"

    cycle_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("trade_cycles.id", ondelete="RESTRICT"), primary_key=True
    )
    entry_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("journal_entries.id", ondelete="RESTRICT"),
        primary_key=True,
        unique=True,
    )


class StatementImport(Base):
    __tablename__ = "statement_imports"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    public_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), unique=True)
    source_key: Mapped[str] = mapped_column(String(80))
    account_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("ledger_accounts.id", ondelete="RESTRICT")
    )
    file_sha256: Mapped[str] = mapped_column(String(64))
    mapping_sha256: Mapped[str] = mapped_column(String(64))
    rows: Mapped[int] = mapped_column(Integer)
    created_records: Mapped[int] = mapped_column(Integer)
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    imported_by: Mapped[str] = mapped_column(String(100))

    __table_args__ = (
        CheckConstraint("file_sha256 ~ '^[0-9a-f]{64}$'", name="file_sha256"),
        CheckConstraint("mapping_sha256 ~ '^[0-9a-f]{64}$'", name="mapping_sha256"),
        CheckConstraint(
            "rows >= 0 AND created_records >= 0 AND created_records <= rows", name="counts"
        ),
        UniqueConstraint("source_key", "file_sha256", name="uq_statement_imports_source_file"),
    )


class SourceRecord(Base):
    """A Binance order or a statement line, without personal data (see SourceRecordPersonal)."""

    __tablename__ = "source_records"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    public_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), unique=True)
    kind: Mapped[str] = mapped_column(String(16))
    record_key: Mapped[str] = mapped_column(String(160), unique=True)
    content_sha256: Mapped[str] = mapped_column(String(64))
    import_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("statement_imports.id", ondelete="RESTRICT")
    )
    account_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("ledger_accounts.id", ondelete="RESTRICT")
    )
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    has_time: Mapped[bool] = mapped_column(Boolean)
    currency: Mapped[str] = mapped_column(String(10))
    amount: Mapped[Decimal] = mapped_column(CryptoAmount)
    side: Mapped[str | None] = mapped_column(String(4))
    status: Mapped[str | None] = mapped_column(String(24))
    payment_method: Mapped[str | None] = mapped_column(String(64))
    not_posted_reason: Mapped[str | None] = mapped_column(String(32))
    details: Mapped[dict[str, object]] = mapped_column(JSONB)
    entry_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("journal_entries.id", ondelete="RESTRICT"), unique=True
    )
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    recorded_by: Mapped[str] = mapped_column(String(100))

    __table_args__ = (
        CheckConstraint("kind IN ('BINANCE_ORDER', 'STATEMENT_LINE')", name="kind"),
        CheckConstraint("content_sha256 ~ '^[0-9a-f]{64}$'", name="content_sha256"),
        CheckConstraint(
            "(kind = 'STATEMENT_LINE') = (account_id IS NOT NULL AND import_id IS NOT NULL)",
            name="line_fields",
        ),
        CheckConstraint(
            "(kind = 'BINANCE_ORDER') = (side IS NOT NULL AND status IS NOT NULL)",
            name="order_fields",
        ),
        CheckConstraint("side IS NULL OR side IN ('BUY', 'SELL')", name="side"),
        CheckConstraint("kind = 'BINANCE_ORDER' OR amount <> 0", name="line_amount_nonzero"),
        CheckConstraint("kind = 'STATEMENT_LINE' OR amount > 0", name="order_amount"),
        CheckConstraint("(entry_id IS NULL) = (not_posted_reason IS NOT NULL)", name="posted"),
        Index("ix_source_records_kind_occurred", "kind", "occurred_at"),
    )


class SourceRecordPersonal(Base):
    """Encrypted personal fields of a source record. Purged after the personal-data retention."""

    __tablename__ = "source_record_personal"

    record_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("source_records.id", ondelete="RESTRICT"), primary_key=True
    )
    memo_enc: Mapped[bytes | None] = mapped_column(LargeBinary)
    counterparty_enc: Mapped[bytes | None] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("memo_enc IS NOT NULL OR counterparty_enc IS NOT NULL", name="not_empty"),
    )


class ReconciliationMatch(Base):
    __tablename__ = "reconciliation_matches"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    order_record_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("source_records.id", ondelete="RESTRICT"), unique=True
    )
    line_record_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("source_records.id", ondelete="RESTRICT"), unique=True
    )
    delta_seconds: Mapped[int] = mapped_column(Integer)
    rules: Mapped[dict[str, object]] = mapped_column(JSONB)
    matched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    matched_by: Mapped[str] = mapped_column(String(100))


class ReconciliationExplanation(Base):
    __tablename__ = "reconciliation_explanations"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    record_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("source_records.id", ondelete="RESTRICT"), unique=True
    )
    note: Mapped[str] = mapped_column(String(300))
    reclass_entry_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("journal_entries.id", ondelete="RESTRICT"), unique=True
    )
    explained_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    explained_by: Mapped[str] = mapped_column(String(100))


# ----------------------------------------------------------------------------------------
# AI market intelligence (Phase 08, docs/decisions/0020, 0021)
# ----------------------------------------------------------------------------------------


class AnomalyRecord(Base):
    """A statistically unusual hour of one series (no model involved). Written once per key."""

    __tablename__ = "anomalies"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    public_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), unique=True)
    anomaly_key: Mapped[str] = mapped_column(String(300), unique=True)
    provider_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("data_providers.id", ondelete="RESTRICT")
    )
    data_mode: Mapped[str] = mapped_column(String(8))
    asset_code: Mapped[str] = mapped_column(String(10))
    fiat_code: Mapped[str] = mapped_column(String(3))
    kind: Mapped[str] = mapped_column(String(32))
    severity: Mapped[str] = mapped_column(String(8))
    series: Mapped[str] = mapped_column(String(140))
    payment_method_id: Mapped[str | None] = mapped_column(String(64))
    direction: Mapped[str | None] = mapped_column(String(16))
    buy_method: Mapped[str | None] = mapped_column(String(64))
    sell_method: Mapped[str | None] = mapped_column(String(64))
    bucket_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    value: Mapped[Decimal] = mapped_column(ExchangeRateValue)
    baseline_median: Mapped[Decimal] = mapped_column(ExchangeRateValue)
    baseline_mad: Mapped[Decimal] = mapped_column(ExchangeRateValue)
    score: Mapped[Decimal] = mapped_column(RatioValue)
    threshold: Mapped[Decimal] = mapped_column(RatioValue)
    baseline_points: Mapped[int] = mapped_column(Integer)
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(
            "kind IN ('PRICE_OUTLIER', 'SPREAD_OUTLIER', 'LIQUIDITY_DROP', "
            "'PROVIDER_INSTABILITY', 'MERCHANT_SHARE_SHIFT')",
            name="kind",
        ),
        CheckConstraint("severity IN ('MEDIUM', 'HIGH')", name="severity"),
        CheckConstraint("data_mode IN ('LIVE', 'MOCK')", name="data_mode"),
        CheckConstraint(
            "(kind = 'SPREAD_OUTLIER') = (buy_method IS NOT NULL AND sell_method IS NOT NULL "
            "AND payment_method_id IS NULL AND direction IS NULL)",
            name="series_fields",
        ),
        CheckConstraint("baseline_points >= 3 AND threshold > 0", name="baseline"),
        Index("ix_anomalies_bucket_start", "bucket_start"),
    )


class AIOutput(Base):
    """One model call: its prompt version, fact sheet, output and verification result.

    Kept for audit, including rejected outputs (which are never shown as commentary). Purged
    after ``AI_OUTPUT_RETENTION_DAYS``. Holds no secret and no personal data: fact sheets are
    built from aggregated, pseudonymised figures only.
    """

    __tablename__ = "ai_outputs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    public_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), unique=True)
    kind: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16))
    prompt_version: Mapped[str] = mapped_column(String(32))
    provider: Mapped[str] = mapped_column(String(16))
    model: Mapped[str] = mapped_column(String(100))
    local: Mapped[bool] = mapped_column(Boolean)
    question: Mapped[str | None] = mapped_column(String(500))
    fact_sheet: Mapped[dict[str, object]] = mapped_column(JSONB)
    fact_sheet_sha256: Mapped[str] = mapped_column(String(64))
    output: Mapped[str | None] = mapped_column(String(8000))
    verification: Mapped[dict[str, object] | None] = mapped_column(JSONB)
    error_code: Mapped[str | None] = mapped_column(String(32))
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    #: True when a model was called (refusals without a matching fact are not).
    model_called: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("kind IN ('COMMENTARY', 'ANSWER')", name="kind"),
        CheckConstraint(
            "status IN ('VERIFIED', 'NOT_IN_DATA', 'REJECTED', 'FAILED')", name="status"
        ),
        CheckConstraint("provider IN ('ollama', 'openai')", name="provider"),
        CheckConstraint("(kind = 'ANSWER') = (question IS NOT NULL)", name="question"),
        CheckConstraint("(status = 'FAILED') = (error_code IS NOT NULL)", name="error"),
        CheckConstraint("fact_sheet_sha256 ~ '^[0-9a-f]{64}$'", name="sha256"),
        CheckConstraint(
            "(input_tokens IS NULL OR input_tokens >= 0) "
            "AND (output_tokens IS NULL OR output_tokens >= 0)",
            name="tokens",
        ),
        Index("ix_ai_outputs_kind_created", "kind", "created_at"),
        Index("ix_ai_outputs_created_at", "created_at"),
    )


class MerchantOperator(Base):
    """The enrolled operator who confirms merchant actions (Phase 09, ADR 0023).

    The TOTP secret is stored only encrypted under a key derived from the operator's passphrase
    (scrypt). Enrolment fields never change; re-enrolment revokes the row and adds a new one.
    """

    __tablename__ = "merchant_operators"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(80))
    totp_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    kdf_salt: Mapped[bytes] = mapped_column(LargeBinary)
    kdf_n: Mapped[int] = mapped_column(Integer)
    kdf_r: Mapped[int] = mapped_column(Integer)
    kdf_p: Mapped[int] = mapped_column(Integer)
    last_totp_step: Mapped[int | None] = mapped_column(BigInteger)
    failed_attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    first_failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    enrolled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("failed_attempts >= 0", name="failures"),
        CheckConstraint(
            "kdf_n >= 16384 AND kdf_r >= 1 AND kdf_p >= 1 AND length(kdf_salt) >= 16", name="kdf"
        ),
        Index(
            "uq_merchant_operators_active",
            text("(true)"),
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )


class MerchantControl(Base):
    """The single kill-switch row. Created ON by migration 0009."""

    __tablename__ = "merchant_controls"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    kill_switch: Mapped[bool] = mapped_column(Boolean)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    changed_by: Mapped[str] = mapped_column(String(80))
    reason: Mapped[str] = mapped_column(String(300))

    __table_args__ = (CheckConstraint("id = 1", name="single_row"),)


_MERCHANT_IN_FLIGHT_STATES = (
    "CONFIRMED", "TAKING_OFFLINE", "REPRICING", "VERIFYING", "PUBLISHING", "CHECKING", "FAILSAFE",
)  # fmt: skip
_MERCHANT_IN_FLIGHT = ", ".join(f"'{s}'" for s in _MERCHANT_IN_FLIGHT_STATES)
_MERCHANT_OPEN = ", ".join(
    f"'{s}'"
    for s in (
        "PROPOSED",
        *_MERCHANT_IN_FLIGHT_STATES,
        "UNKNOWN",
        "FAILSAFE_FAILED",
        "FAILSAFE_OFFLINE",
    )
)


class MerchantActionRecord(Base):
    """One proposed ad action and its state (ADR 0022 §3). The proposal never changes."""

    __tablename__ = "merchant_actions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    public_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), unique=True)
    kind: Mapped[str] = mapped_column(String(16))
    state: Mapped[str] = mapped_column(String(20))
    adv_no: Mapped[str] = mapped_column(String(64))
    side: Mapped[str] = mapped_column(String(4))
    asset_code: Mapped[str] = mapped_column(String(10))
    fiat_code: Mapped[str] = mapped_column(String(3))
    payment_method_id: Mapped[str | None] = mapped_column(String(64))
    publish_after: Mapped[bool] = mapped_column(Boolean)
    original_status: Mapped[str] = mapped_column(String(8))
    current_price: Mapped[Decimal] = mapped_column(ExchangeRateValue)
    new_price: Mapped[Decimal | None] = mapped_column(ExchangeRateValue)
    reference_price: Mapped[Decimal | None] = mapped_column(ExchangeRateValue)
    reference_snapshot_id: Mapped[int | None] = mapped_column(BigInteger)
    reference_observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    guardrails: Mapped[dict[str, object] | None] = mapped_column(JSONB)
    ad_read: Mapped[dict[str, object]] = mapped_column(JSONB)
    ad_fingerprint: Mapped[str] = mapped_column(String(64))
    request_body: Mapped[dict[str, object] | None] = mapped_column(JSONB)
    body_sha256: Mapped[str | None] = mapped_column(String(64))
    dry_run: Mapped[bool] = mapped_column(Boolean)
    proposed_by: Mapped[str] = mapped_column(String(80))
    proposed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    confirmed_by: Mapped[str | None] = mapped_column(String(80))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    totp_step: Mapped[int | None] = mapped_column(BigInteger)
    reprice_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outcome_code: Mapped[str | None] = mapped_column(String(40))
    outcome_detail: Mapped[str | None] = mapped_column(String(300))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        # Emergency containment (GO_OFFLINE) is exempt from both: it is never blocked.
        Index(
            "uq_merchant_actions_open_per_ad",
            "adv_no",
            unique=True,
            postgresql_where=text(f"kind = 'REPRICE' AND state IN ({_MERCHANT_OPEN})"),
        ),
        Index(
            "uq_merchant_actions_one_in_flight",
            text("(true)"),
            unique=True,
            postgresql_where=text(f"kind = 'REPRICE' AND state IN ({_MERCHANT_IN_FLIGHT})"),
        ),
        Index("ix_merchant_actions_reprice_sent_at", "reprice_sent_at"),
    )


class MerchantEvent(Base):
    """Append-only audit log of every merchant step, read and decision (no secrets)."""

    __tablename__ = "merchant_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    action_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("merchant_actions.id", ondelete="RESTRICT")
    )
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    event: Mapped[str] = mapped_column(String(40))
    state: Mapped[str | None] = mapped_column(String(20))
    actor: Mapped[str] = mapped_column(String(80))
    detail: Mapped[dict[str, object]] = mapped_column(JSONB)

    __table_args__ = (Index("ix_merchant_events_action", "action_id", "id"),)
