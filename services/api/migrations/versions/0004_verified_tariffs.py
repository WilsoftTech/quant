"""Verified tariffs, settlement profiles and the profitability gate (Phase 03A).

Revision ID: 0004_verified_tariffs
Revises: 0003_opportunity_engine
Create Date: 2026-12-21

Reversible. Adds append-only tables: tariff versions, their brackets, settlement-profile
versions and reviews. Triggers reject UPDATE and DELETE on them, so history cannot be rewritten
by the application. No tariff is seeded: ``scripts/cost_profiles.py import`` loads them as
PENDING_VERIFICATION (docs/decisions/0012).

Opportunities gain ``gate_status``. Rows evaluated before the gate existed could carry a net
profit based on self-declared costs: that column is cleared and the row marked BLOCKED (the
original figures remain in ``details``). A downgrade does not restore them.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_verified_tariffs"
down_revision: str | None = "0003_opportunity_engine"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_AMOUNT = sa.Numeric(38, 18, asdecimal=True)
_FIAT = sa.Numeric(38, 8, asdecimal=True)
_RATIO = sa.Numeric(20, 10, asdecimal=True)
_TS = sa.DateTime(timezone=True)
_SHA = "~ '^[0-9a-f]{64}$'"
_APPEND_ONLY = ("tariff_versions", "tariff_brackets", "settlement_profiles", "cost_reviews")


def upgrade() -> None:
    op.create_table(
        "tariff_versions",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("tariff_key", sa.String(length=80), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("service", sa.String(length=32), nullable=False),
        sa.Column("payment_method_id", sa.String(length=64), nullable=True),
        sa.Column("description", sa.String(length=300), nullable=False),
        sa.Column("amount_currency", sa.String(length=10), nullable=False),
        sa.Column("fee_currency", sa.String(length=10), nullable=False),
        sa.Column("deduction", sa.String(length=24), nullable=True),
        sa.Column("tax_inclusive", sa.Boolean(), nullable=True),
        sa.Column("zero_evidence", sa.String(length=1000), nullable=True),
        sa.Column("effective_from", sa.Date(), nullable=True),
        sa.Column("effective_to", sa.Date(), nullable=True),
        sa.Column("source_url", sa.String(length=500), nullable=False),
        sa.Column("source_title", sa.String(length=300), nullable=False),
        sa.Column("source_retrieved_at", _TS, nullable=False),
        sa.Column("source_published_on", sa.Date(), nullable=True),
        sa.Column("source_sha256", sa.String(length=64), nullable=True),
        sa.Column("source_excerpt", sa.String(length=1000), nullable=False),
        sa.Column("open_questions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("created_by", sa.String(length=100), nullable=False),
        sa.CheckConstraint("version >= 1", name=op.f("ck_tariff_versions_version_positive")),
        sa.CheckConstraint(
            f"content_sha256 {_SHA}", name=op.f("ck_tariff_versions_content_sha256")
        ),
        sa.CheckConstraint(
            f"source_sha256 IS NULL OR source_sha256 {_SHA}",
            name=op.f("ck_tariff_versions_source_sha256"),
        ),
        sa.CheckConstraint(
            "effective_to IS NULL OR effective_from IS NULL OR effective_to >= effective_from",
            name=op.f("ck_tariff_versions_effective_order"),
        ),
        sa.PrimaryKeyConstraint("id", name="pk_tariff_versions"),
        sa.UniqueConstraint("tariff_key", "version", name="uq_tariff_versions_key_version"),
    )
    op.create_table(
        "tariff_brackets",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("tariff_version_id", sa.BigInteger(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("min_amount", _AMOUNT, nullable=False),
        sa.Column("max_amount", _AMOUNT, nullable=True),
        sa.Column("fixed", _AMOUNT, nullable=False),
        sa.Column("ratio", _RATIO, nullable=False),
        sa.Column("minimum", _AMOUNT, nullable=True),
        sa.Column("maximum", _AMOUNT, nullable=True),
        sa.CheckConstraint(
            "min_amount >= 0 AND (max_amount IS NULL OR max_amount >= min_amount)",
            name=op.f("ck_tariff_brackets_amounts"),
        ),
        sa.CheckConstraint(
            "fixed >= 0 AND ratio >= 0 AND ratio < 1 AND (minimum IS NULL OR minimum >= 0) "
            "AND (maximum IS NULL OR maximum >= COALESCE(minimum, 0))",
            name=op.f("ck_tariff_brackets_charges"),
        ),
        sa.ForeignKeyConstraint(
            ["tariff_version_id"],
            ["tariff_versions.id"],
            name="fk_tariff_brackets_tariff_version_id_tariff_versions",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_tariff_brackets"),
        sa.UniqueConstraint(
            "tariff_version_id", "position", name="uq_tariff_brackets_version_position"
        ),
    )
    op.create_table(
        "settlement_profiles",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("profile_key", sa.String(length=80), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("description", sa.String(length=300), nullable=False),
        sa.Column("asset_code", sa.String(length=10), nullable=False),
        sa.Column("fiat_code", sa.String(length=3), nullable=False),
        sa.Column("p2p_tariffs", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("routes", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("capital_ceiling", _FIAT, nullable=False),
        sa.Column("max_ad_share", _RATIO, nullable=False),
        sa.Column("min_counterparty_orders", sa.Integer(), nullable=False),
        sa.Column("accept_unverified_ad_limits", sa.Boolean(), nullable=False),
        sa.Column("slippage_ratio", _RATIO, nullable=False),
        sa.Column("risk_ratio", _RATIO, nullable=False),
        sa.Column("fixed_buffer", _FIAT, nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("created_by", sa.String(length=100), nullable=False),
        sa.CheckConstraint("version >= 1", name=op.f("ck_settlement_profiles_version_positive")),
        sa.CheckConstraint(
            f"content_sha256 {_SHA}", name=op.f("ck_settlement_profiles_content_sha256")
        ),
        sa.CheckConstraint(
            "capital_ceiling > 0 AND max_ad_share > 0 AND max_ad_share <= 1 "
            "AND min_counterparty_orders >= 0",
            name=op.f("ck_settlement_profiles_limits"),
        ),
        sa.CheckConstraint(
            "slippage_ratio >= 0 AND slippage_ratio < 1 AND risk_ratio >= 0 AND risk_ratio < 1 "
            "AND fixed_buffer >= 0",
            name=op.f("ck_settlement_profiles_buffers"),
        ),
        sa.PrimaryKeyConstraint("id", name="pk_settlement_profiles"),
        sa.UniqueConstraint("version", name="uq_settlement_profiles_version"),
    )
    op.create_table(
        "cost_reviews",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("tariff_version_id", sa.BigInteger(), nullable=True),
        sa.Column("settlement_profile_id", sa.BigInteger(), nullable=True),
        sa.Column("decision", sa.String(length=16), nullable=False),
        sa.Column("reviewer", sa.String(length=100), nullable=False),
        sa.Column("reviewed_at", _TS, nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("note", sa.String(length=1000), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=True),
        sa.Column("reverify_by", sa.Date(), nullable=True),
        sa.Column("evidence_sha256", sa.String(length=64), nullable=True),
        sa.CheckConstraint(
            "(tariff_version_id IS NULL) <> (settlement_profile_id IS NULL)",
            name=op.f("ck_cost_reviews_one_subject"),
        ),
        sa.CheckConstraint(
            "decision IN ('VERIFIED', 'REJECTED')", name=op.f("ck_cost_reviews_decision")
        ),
        sa.CheckConstraint(
            "decision <> 'VERIFIED' OR (effective_from IS NOT NULL AND reverify_by IS NOT NULL)",
            name=op.f("ck_cost_reviews_verification_dates"),
        ),
        sa.CheckConstraint(f"content_sha256 {_SHA}", name=op.f("ck_cost_reviews_content_sha256")),
        sa.CheckConstraint(
            f"evidence_sha256 IS NULL OR evidence_sha256 {_SHA}",
            name=op.f("ck_cost_reviews_evidence_sha256"),
        ),
        sa.ForeignKeyConstraint(
            ["tariff_version_id"],
            ["tariff_versions.id"],
            name="fk_cost_reviews_tariff_version_id_tariff_versions",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["settlement_profile_id"],
            ["settlement_profiles.id"],
            name="fk_cost_reviews_settlement_profile_id_settlement_profiles",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_cost_reviews"),
    )
    op.create_index("ix_cost_reviews_tariff_version_id", "cost_reviews", ["tariff_version_id"])
    op.create_index(
        "ix_cost_reviews_settlement_profile_id", "cost_reviews", ["settlement_profile_id"]
    )

    op.execute(
        """
        CREATE FUNCTION reject_history_change() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '% is append-only: add a new version or review instead', TG_TABLE_NAME
                USING ERRCODE = 'restrict_violation';
        END;
        $$
        """
    )
    for table in _APPEND_ONLY:
        op.execute(
            f"CREATE TRIGGER trg_{table}_append_only BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION reject_history_change()"
        )

    # The engine's record of which approved profile and tariff versions it used.
    op.add_column(
        "cost_profiles",
        sa.Column("composition", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )

    op.add_column(
        "opportunities",
        sa.Column("gate_status", sa.String(length=8), nullable=False, server_default="BLOCKED"),
    )
    op.execute(
        "UPDATE opportunities SET profitability = 'GROSS_ONLY', total_costs = NULL, "
        "net_profit = NULL, net_return_ratio = NULL WHERE net_profit IS NOT NULL"
    )
    op.create_check_constraint(
        op.f("ck_opportunities_gate_status"),
        "opportunities",
        "gate_status IN ('PASSED', 'BLOCKED')",
    )
    op.create_check_constraint(
        op.f("ck_opportunities_net_needs_gate"),
        "opportunities",
        "(net_profit IS NULL AND net_return_ratio IS NULL AND total_costs IS NULL) "
        "OR (gate_status = 'PASSED' AND data_mode = 'LIVE' AND cost_profile_sha256 IS NOT NULL)",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_opportunities_net_needs_gate"), "opportunities", type_="check")
    op.drop_constraint(op.f("ck_opportunities_gate_status"), "opportunities", type_="check")
    op.drop_column("opportunities", "gate_status")
    op.drop_column("cost_profiles", "composition")
    op.drop_index("ix_cost_reviews_settlement_profile_id", table_name="cost_reviews")
    op.drop_index("ix_cost_reviews_tariff_version_id", table_name="cost_reviews")
    for table in ("cost_reviews", "settlement_profiles", "tariff_brackets", "tariff_versions"):
        op.drop_table(table)
    op.execute("DROP FUNCTION reject_history_change()")
