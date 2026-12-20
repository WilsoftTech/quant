"""Initial foundation: provider registry, provider health checks, trading pairs.

Revision ID: 0001_initial_foundation
Revises:
Create Date: 2026-12-20

Reversible: ``alembic downgrade base`` drops exactly what this revision creates.
Seed rows are reference data (provider identities and the supported pair), not market data.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001_initial_foundation"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    data_providers = op.create_table(
        "data_providers",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("display_name", sa.String(length=128), nullable=False),
        sa.Column("data_mode", sa.String(length=8), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("data_mode IN ('LIVE', 'MOCK')", name="ck_data_providers_data_mode"),
        sa.PrimaryKeyConstraint("id", name="pk_data_providers"),
    )

    op.create_table(
        "provider_health_checks",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("provider_id", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("data_mode", sa.String(length=8), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.CheckConstraint(
            "status IN ('HEALTHY', 'DEGRADED', 'UNAVAILABLE', 'DISABLED', 'UNKNOWN')",
            name="ck_provider_health_checks_status",
        ),
        sa.CheckConstraint(
            "latency_ms IS NULL OR latency_ms >= 0",
            name="ck_provider_health_checks_latency_non_negative",
        ),
        sa.ForeignKeyConstraint(
            ["provider_id"],
            ["data_providers.id"],
            name="fk_provider_health_checks_provider_id_data_providers",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_provider_health_checks"),
    )
    op.create_index(
        "ix_provider_health_checks_provider_checked",
        "provider_health_checks",
        ["provider_id", "checked_at"],
    )

    trading_pairs = op.create_table(
        "trading_pairs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("asset_code", sa.String(length=10), nullable=False),
        sa.Column("fiat_code", sa.String(length=3), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("fiat_code ~ '^[A-Z]{3}$'", name="ck_trading_pairs_fiat_code_iso4217"),
        sa.CheckConstraint(
            "asset_code ~ '^[A-Z0-9]{2,10}$'", name="ck_trading_pairs_asset_code_format"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_trading_pairs"),
        sa.UniqueConstraint("asset_code", "fiat_code", name="uq_trading_pairs_asset_fiat"),
    )

    op.bulk_insert(
        data_providers,
        [
            {"id": "mock", "display_name": "Simulation (mock data)", "data_mode": "MOCK"},
            {"id": "binance", "display_name": "Binance P2P", "data_mode": "LIVE"},
        ],
    )
    op.bulk_insert(trading_pairs, [{"asset_code": "USDT", "fiat_code": "UGX"}])


def downgrade() -> None:
    op.drop_table("trading_pairs")
    op.drop_index("ix_provider_health_checks_provider_checked", table_name="provider_health_checks")
    op.drop_table("provider_health_checks")
    op.drop_table("data_providers")
