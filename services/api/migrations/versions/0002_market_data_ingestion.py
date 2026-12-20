"""Market-data ingestion: market snapshots, advertisement snapshots, provider alerts.

Revision ID: 0002_market_data_ingestion
Revises: 0001_initial_foundation
Create Date: 2026-12-20

Reversible: ``alembic downgrade 0001_initial_foundation`` drops exactly what this revision
creates. No data is seeded. Financial columns are NUMERIC (never floating point). Advertiser
nicknames are not stored; ``advertiser_key`` holds a keyed pseudonym (docs/decisions/0008).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_market_data_ingestion"
down_revision: str | None = "0001_initial_foundation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RATE = sa.Numeric(38, 18, asdecimal=True)
_CRYPTO = sa.Numeric(38, 18, asdecimal=True)
_RATIO = sa.Numeric(20, 10, asdecimal=True)


def upgrade() -> None:
    op.create_table(
        "market_snapshots",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("provider_id", sa.String(length=32), nullable=False),
        sa.Column("asset_code", sa.String(length=10), nullable=False),
        sa.Column("fiat_code", sa.String(length=3), nullable=False),
        sa.Column("direction", sa.String(length=16), nullable=False),
        sa.Column("payment_method_id", sa.String(length=64), nullable=False),
        sa.Column("data_mode", sa.String(length=8), nullable=False),
        sa.Column("status", sa.String(length=8), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("ad_count", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "truncated_by_provider", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("best_price", _RATE, nullable=True),
        sa.Column("worst_price", _RATE, nullable=True),
        sa.Column("total_available_quantity", _CRYPTO, nullable=True),
        sa.Column("merchant_ad_count", sa.SmallInteger(), nullable=True),
        sa.CheckConstraint(
            "direction IN ('USER_BUYS_ASSET', 'USER_SELLS_ASSET')",
            name="ck_market_snapshots_direction",
        ),
        sa.CheckConstraint("data_mode IN ('LIVE', 'MOCK')", name="ck_market_snapshots_data_mode"),
        sa.CheckConstraint("status IN ('OK', 'FAILED')", name="ck_market_snapshots_status"),
        sa.CheckConstraint(
            "(status = 'OK') = (error_code IS NULL)",
            name="ck_market_snapshots_status_error_code",
        ),
        sa.CheckConstraint(
            "ad_count >= 0 AND ad_count <= 20", name="ck_market_snapshots_ad_count_range"
        ),
        sa.CheckConstraint(
            "best_price IS NULL OR best_price > 0",
            name="ck_market_snapshots_best_price_positive",
        ),
        sa.CheckConstraint(
            "latency_ms IS NULL OR latency_ms >= 0",
            name="ck_market_snapshots_latency_non_negative",
        ),
        sa.ForeignKeyConstraint(
            ["provider_id"],
            ["data_providers.id"],
            name="fk_market_snapshots_provider_id_data_providers",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_market_snapshots"),
    )
    op.create_index(
        "ix_market_snapshots_series",
        "market_snapshots",
        [
            "provider_id",
            "asset_code",
            "fiat_code",
            "direction",
            "payment_method_id",
            "observed_at",
        ],
    )
    op.create_index("ix_market_snapshots_observed_at", "market_snapshots", ["observed_at"])

    op.create_table(
        "advertisement_snapshots",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("snapshot_id", sa.BigInteger(), nullable=False),
        sa.Column("rank", sa.SmallInteger(), nullable=False),
        sa.Column("advertisement_id", sa.String(length=64), nullable=False),
        sa.Column("price", _RATE, nullable=False),
        sa.Column("available_quantity", _CRYPTO, nullable=False),
        sa.Column("min_limit", _CRYPTO, nullable=False),
        sa.Column("max_limit", _CRYPTO, nullable=False),
        sa.Column("limit_unit", sa.String(length=8), nullable=False),
        sa.Column("limit_unit_verified", sa.Boolean(), nullable=False),
        sa.Column("payment_method_ids", postgresql.ARRAY(sa.String(length=64)), nullable=False),
        sa.Column("payment_window_minutes", sa.SmallInteger(), nullable=True),
        sa.Column("advertiser_key", sa.String(length=32), nullable=False),
        sa.Column("is_merchant", sa.Boolean(), nullable=False),
        sa.Column("month_order_count", sa.Integer(), nullable=True),
        sa.Column("month_completion_ratio", _RATIO, nullable=True),
        sa.Column("positive_feedback_ratio", _RATIO, nullable=True),
        sa.CheckConstraint(
            "rank >= 1 AND rank <= 20", name="ck_advertisement_snapshots_rank_range"
        ),
        sa.CheckConstraint("price > 0", name="ck_advertisement_snapshots_price_positive"),
        sa.CheckConstraint(
            "available_quantity >= 0 AND min_limit >= 0 AND max_limit >= min_limit",
            name="ck_advertisement_snapshots_quantities",
        ),
        sa.CheckConstraint(
            "limit_unit IN ('ASSET', 'FIAT')", name="ck_advertisement_snapshots_limit_unit"
        ),
        sa.CheckConstraint(
            "month_completion_ratio IS NULL OR "
            "(month_completion_ratio >= 0 AND month_completion_ratio <= 1)",
            name="ck_advertisement_snapshots_completion_ratio_range",
        ),
        sa.CheckConstraint(
            "positive_feedback_ratio IS NULL OR "
            "(positive_feedback_ratio >= 0 AND positive_feedback_ratio <= 1)",
            name="ck_advertisement_snapshots_positive_ratio_range",
        ),
        sa.CheckConstraint(
            "advertiser_key ~ '^[0-9a-f]{32}$'",
            name="ck_advertisement_snapshots_advertiser_key_format",
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id"],
            ["market_snapshots.id"],
            name="fk_advertisement_snapshots_snapshot_id_market_snapshots",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_advertisement_snapshots"),
        sa.UniqueConstraint("snapshot_id", "rank", name="uq_advertisement_snapshots_snapshot_rank"),
    )

    op.create_table(
        "provider_alerts",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("provider_id", sa.String(length=32), nullable=False),
        sa.Column("alert_type", sa.String(length=32), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("message", sa.String(length=500), nullable=False),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "alert_type IN ('PROVIDER_UNAVAILABLE', 'PROVIDER_RATE_LIMITED', 'DATA_STALE')",
            name="ck_provider_alerts_alert_type",
        ),
        sa.CheckConstraint(
            "severity IN ('WARNING', 'CRITICAL')", name="ck_provider_alerts_severity"
        ),
        sa.CheckConstraint(
            "resolved_at IS NULL OR resolved_at >= opened_at",
            name="ck_provider_alerts_resolved_order",
        ),
        sa.ForeignKeyConstraint(
            ["provider_id"],
            ["data_providers.id"],
            name="fk_provider_alerts_provider_id_data_providers",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_provider_alerts"),
    )
    op.create_index(
        "uq_provider_alerts_open",
        "provider_alerts",
        ["provider_id", "alert_type"],
        unique=True,
        postgresql_where=sa.text("resolved_at IS NULL"),
    )
    op.create_index("ix_provider_alerts_opened_at", "provider_alerts", ["opened_at"])


def downgrade() -> None:
    op.drop_index("ix_provider_alerts_opened_at", table_name="provider_alerts")
    op.drop_index("uq_provider_alerts_open", table_name="provider_alerts")
    op.drop_table("provider_alerts")
    op.drop_table("advertisement_snapshots")
    op.drop_index("ix_market_snapshots_observed_at", table_name="market_snapshots")
    op.drop_index("ix_market_snapshots_series", table_name="market_snapshots")
    op.drop_table("market_snapshots")
