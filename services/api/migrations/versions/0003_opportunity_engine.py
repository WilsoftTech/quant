"""Arbitrage and profitability engine: cost profiles and opportunities.

Revision ID: 0003_opportunity_engine
Revises: 0002_market_data_ingestion
Create Date: 2026-12-20

Reversible: ``alembic downgrade 0002_market_data_ingestion`` drops exactly what this revision
creates. No data is seeded. Financial columns are NUMERIC (never floating point); the full
evaluation of an opportunity is kept as JSONB with decimals as strings (docs/decisions/0010).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_opportunity_engine"
down_revision: str | None = "0002_market_data_ingestion"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RATE = sa.Numeric(38, 18, asdecimal=True)
_CRYPTO = sa.Numeric(38, 18, asdecimal=True)
_FIAT = sa.Numeric(38, 8, asdecimal=True)
_RATIO = sa.Numeric(20, 10, asdecimal=True)
_TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "cost_profiles",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("version", sa.String(length=64), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("source", sa.String(length=500), nullable=False),
        sa.Column("as_of", sa.Date(), nullable=False),
        sa.Column("first_loaded_at", _TS, nullable=False),
        sa.CheckConstraint(
            "content_sha256 ~ '^[0-9a-f]{64}$'", name="ck_cost_profiles_content_sha256_format"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_cost_profiles"),
        sa.UniqueConstraint("content_sha256", name="uq_cost_profiles_content_sha256"),
    )

    op.create_table(
        "opportunities",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("public_id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("opportunity_key", sa.String(length=300), nullable=False),
        sa.Column("provider_id", sa.String(length=32), nullable=False),
        sa.Column("data_mode", sa.String(length=8), nullable=False),
        sa.Column("asset_code", sa.String(length=10), nullable=False),
        sa.Column("fiat_code", sa.String(length=3), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("profitability", sa.String(length=16), nullable=False),
        sa.Column("buy_payment_method_id", sa.String(length=64), nullable=False),
        sa.Column("sell_payment_method_id", sa.String(length=64), nullable=False),
        sa.Column("buy_advertisement_id", sa.String(length=64), nullable=False),
        sa.Column("sell_advertisement_id", sa.String(length=64), nullable=False),
        sa.Column("buy_price", _RATE, nullable=False),
        sa.Column("sell_price", _RATE, nullable=False),
        sa.Column("quantity", _CRYPTO, nullable=False),
        sa.Column("fiat_paid", _FIAT, nullable=False),
        sa.Column("fiat_received", _FIAT, nullable=False),
        sa.Column("gross_profit", _FIAT, nullable=False),
        sa.Column("gross_spread_ratio", _RATIO, nullable=False),
        sa.Column("total_costs", _FIAT, nullable=True),
        sa.Column("net_profit", _FIAT, nullable=True),
        sa.Column("net_return_ratio", _RATIO, nullable=True),
        sa.Column("capital_required", _FIAT, nullable=False),
        sa.Column("limits_verified", sa.Boolean(), nullable=False),
        sa.Column("cost_profile_version", sa.String(length=64), nullable=True),
        sa.Column("cost_profile_sha256", sa.String(length=64), nullable=True),
        sa.Column("detected_at", _TS, nullable=False),
        sa.Column("activated_at", _TS, nullable=True),
        sa.Column("last_evaluated_at", _TS, nullable=False),
        sa.Column("ended_at", _TS, nullable=True),
        sa.Column("end_reason", sa.String(length=32), nullable=True),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.CheckConstraint("data_mode IN ('LIVE', 'MOCK')", name="ck_opportunities_data_mode"),
        sa.CheckConstraint("kind IN ('SAME_RAIL', 'CROSS_RAIL')", name="ck_opportunities_kind"),
        sa.CheckConstraint(
            "state IN ('DETECTED', 'ACTIVE', 'EXPIRED', 'INVALIDATED')",
            name="ck_opportunities_state",
        ),
        sa.CheckConstraint(
            "profitability IN ('NET_PROFITABLE', 'GROSS_ONLY')",
            name="ck_opportunities_profitability",
        ),
        sa.CheckConstraint(
            "(profitability = 'NET_PROFITABLE') = (net_profit IS NOT NULL)",
            name="ck_opportunities_net_profit_known",
        ),
        sa.CheckConstraint(
            "(state IN ('DETECTED', 'ACTIVE')) = (ended_at IS NULL)",
            name="ck_opportunities_ended_consistent",
        ),
        sa.CheckConstraint(
            "(ended_at IS NULL) = (end_reason IS NULL)",
            name="ck_opportunities_end_reason_consistent",
        ),
        sa.CheckConstraint(
            "buy_price > 0 AND sell_price > buy_price", name="ck_opportunities_prices"
        ),
        sa.CheckConstraint("quantity > 0", name="ck_opportunities_quantity_positive"),
        sa.CheckConstraint("gross_profit > 0", name="ck_opportunities_gross_profit_positive"),
        sa.CheckConstraint(
            "ended_at IS NULL OR ended_at >= detected_at", name="ck_opportunities_ended_order"
        ),
        sa.ForeignKeyConstraint(
            ["provider_id"],
            ["data_providers.id"],
            name="fk_opportunities_provider_id_data_providers",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_opportunities"),
        sa.UniqueConstraint("public_id", name="uq_opportunities_public_id"),
    )
    op.create_index("ix_opportunities_state", "opportunities", ["state"])
    op.create_index("ix_opportunities_detected_at", "opportunities", ["detected_at"])


def downgrade() -> None:
    op.drop_index("ix_opportunities_detected_at", table_name="opportunities")
    op.drop_index("ix_opportunities_state", table_name="opportunities")
    op.drop_table("opportunities")
    op.drop_table("cost_profiles")
