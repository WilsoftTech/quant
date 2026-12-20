"""ORM models. Only tables required by Phase 01 functionality exist.

Timestamps are ``timestamptz`` and always written in UTC.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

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
