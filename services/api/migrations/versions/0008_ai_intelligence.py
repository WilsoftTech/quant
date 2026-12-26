"""AI market intelligence: statistical anomalies and audited model outputs (Phase 08).

Revision ID: 0008_ai_intelligence
Revises: 0007_ledger_accounting
Create Date: 2026-12-26

Reversible. ``anomalies`` holds hours the statistical detector found unusual (written once per
key). ``ai_outputs`` records every model call with its fact sheet, output and verification
result, including rejected outputs. Both are purged by age (``ANOMALY_RETENTION_DAYS``,
``AI_OUTPUT_RETENTION_DAYS``).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008_ai_intelligence"
down_revision: str | None = "0007_ledger_accounting"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.DateTime(timezone=True)
_RATE = sa.Numeric(38, 18)
_RATIO = sa.Numeric(20, 10)
_JSON = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    a = "anomalies"
    op.create_table(
        a,
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("public_id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("anomaly_key", sa.String(length=300), nullable=False),
        sa.Column("provider_id", sa.String(length=32), nullable=False),
        sa.Column("data_mode", sa.String(length=8), nullable=False),
        sa.Column("asset_code", sa.String(length=10), nullable=False),
        sa.Column("fiat_code", sa.String(length=3), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("severity", sa.String(length=8), nullable=False),
        sa.Column("series", sa.String(length=140), nullable=False),
        sa.Column("payment_method_id", sa.String(length=64), nullable=True),
        sa.Column("direction", sa.String(length=16), nullable=True),
        sa.Column("buy_method", sa.String(length=64), nullable=True),
        sa.Column("sell_method", sa.String(length=64), nullable=True),
        sa.Column("bucket_start", _TS, nullable=False),
        sa.Column("value", _RATE, nullable=False),
        sa.Column("baseline_median", _RATE, nullable=False),
        sa.Column("baseline_mad", _RATE, nullable=False),
        sa.Column("score", _RATIO, nullable=False),
        sa.Column("threshold", _RATIO, nullable=False),
        sa.Column("baseline_points", sa.Integer(), nullable=False),
        sa.Column("detected_at", _TS, nullable=False),
        sa.CheckConstraint(
            "kind IN ('PRICE_OUTLIER', 'SPREAD_OUTLIER', 'LIQUIDITY_DROP', "
            "'PROVIDER_INSTABILITY', 'MERCHANT_SHARE_SHIFT')",
            name=f"ck_{a}_kind",
        ),
        sa.CheckConstraint("severity IN ('MEDIUM', 'HIGH')", name=f"ck_{a}_severity"),
        sa.CheckConstraint("data_mode IN ('LIVE', 'MOCK')", name=f"ck_{a}_data_mode"),
        sa.CheckConstraint(
            "(kind = 'SPREAD_OUTLIER') = (buy_method IS NOT NULL AND sell_method IS NOT NULL "
            "AND payment_method_id IS NULL AND direction IS NULL)",
            name=f"ck_{a}_series_fields",
        ),
        sa.CheckConstraint("baseline_points >= 3 AND threshold > 0", name=f"ck_{a}_baseline"),
        sa.ForeignKeyConstraint(
            ["provider_id"],
            ["data_providers.id"],
            name=f"fk_{a}_provider_id_data_providers",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=f"pk_{a}"),
        sa.UniqueConstraint("public_id", name=f"uq_{a}_public_id"),
        sa.UniqueConstraint("anomaly_key", name=f"uq_{a}_anomaly_key"),
    )
    op.create_index("ix_anomalies_bucket_start", a, ["bucket_start"])

    o = "ai_outputs"
    op.create_table(
        o,
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("public_id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("prompt_version", sa.String(length=32), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("model", sa.String(length=100), nullable=False),
        sa.Column("local", sa.Boolean(), nullable=False),
        sa.Column("question", sa.String(length=500), nullable=True),
        sa.Column("fact_sheet", _JSON, nullable=False),
        sa.Column("fact_sheet_sha256", sa.String(length=64), nullable=False),
        sa.Column("output", sa.String(length=8000), nullable=True),
        sa.Column("verification", _JSON, nullable=True),
        sa.Column("error_code", sa.String(length=32), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("model_called", sa.Boolean(), nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.CheckConstraint("kind IN ('COMMENTARY', 'ANSWER')", name=f"ck_{o}_kind"),
        sa.CheckConstraint(
            "status IN ('VERIFIED', 'NOT_IN_DATA', 'REJECTED', 'FAILED')", name=f"ck_{o}_status"
        ),
        sa.CheckConstraint("provider IN ('ollama', 'openai')", name=f"ck_{o}_provider"),
        sa.CheckConstraint("(kind = 'ANSWER') = (question IS NOT NULL)", name=f"ck_{o}_question"),
        sa.CheckConstraint("(status = 'FAILED') = (error_code IS NOT NULL)", name=f"ck_{o}_error"),
        sa.CheckConstraint("fact_sheet_sha256 ~ '^[0-9a-f]{64}$'", name=f"ck_{o}_sha256"),
        sa.CheckConstraint(
            "(input_tokens IS NULL OR input_tokens >= 0) "
            "AND (output_tokens IS NULL OR output_tokens >= 0)",
            name=f"ck_{o}_tokens",
        ),
        sa.PrimaryKeyConstraint("id", name=f"pk_{o}"),
        sa.UniqueConstraint("public_id", name=f"uq_{o}_public_id"),
    )
    op.create_index("ix_ai_outputs_kind_created", o, ["kind", "created_at"])
    op.create_index("ix_ai_outputs_created_at", o, ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_ai_outputs_created_at", table_name="ai_outputs")
    op.drop_index("ix_ai_outputs_kind_created", table_name="ai_outputs")
    op.drop_table("ai_outputs")
    op.drop_index("ix_anomalies_bucket_start", table_name="anomalies")
    op.drop_table("anomalies")
