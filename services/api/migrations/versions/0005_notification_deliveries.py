"""Alert delivery audit log (Phase 05).

Revision ID: 0005_notification_deliveries
Revises: 0004_verified_tariffs
Create Date: 2026-12-24

Reversible. One row per alert decision: sent, suppressed (with the reason) or failed (with our
error code, never Telegram's text). ``dedup_key`` is unique, so a decision is made once.
Retention: ``NOTIFICATION_RETENTION_DAYS`` (default 90).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_notification_deliveries"
down_revision: str | None = "0004_verified_tariffs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.DateTime(timezone=True)
_T = "notification_deliveries"


def upgrade() -> None:
    op.create_table(
        _T,
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("dedup_key", sa.String(length=200), nullable=False),
        sa.Column("channel", sa.String(length=16), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.String(length=48), nullable=True),
        sa.Column("subject", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("data_mode", sa.String(length=8), nullable=True),
        sa.Column("payload_sha256", sa.String(length=64), nullable=True),
        sa.Column("attempts", sa.SmallInteger(), nullable=False),
        sa.Column("http_status", sa.SmallInteger(), nullable=True),
        sa.Column("decided_at", _TS, nullable=False),
        sa.Column("sent_at", _TS, nullable=True),
        sa.CheckConstraint(
            "kind IN ('OPPORTUNITY_NEW', 'OPPORTUNITY_ENDED', 'PROVIDER_ALERT_OPENED', "
            "'PROVIDER_ALERT_RESOLVED', 'DAILY_DIGEST', 'TEST')",
            name=f"ck_{_T}_kind",
        ),
        sa.CheckConstraint("status IN ('SENT', 'SUPPRESSED', 'FAILED')", name=f"ck_{_T}_status"),
        sa.CheckConstraint(
            "(status = 'SENT' AND sent_at IS NOT NULL AND reason IS NULL) OR "
            "(status <> 'SENT' AND sent_at IS NULL AND reason IS NOT NULL)",
            name=f"ck_{_T}_status_fields",
        ),
        sa.CheckConstraint(
            "data_mode IS NULL OR data_mode IN ('LIVE', 'MOCK')", name=f"ck_{_T}_mode"
        ),
        sa.CheckConstraint(
            "payload_sha256 IS NULL OR payload_sha256 ~ '^[0-9a-f]{64}$'", name=f"ck_{_T}_sha"
        ),
        sa.CheckConstraint("attempts >= 0", name=f"ck_{_T}_attempts"),
        sa.PrimaryKeyConstraint("id", name=f"pk_{_T}"),
        sa.UniqueConstraint("dedup_key", name=f"uq_{_T}_dedup_key"),
    )
    op.create_index(f"ix_{_T}_decided_at", _T, ["decided_at"])


def downgrade() -> None:
    op.drop_index(f"ix_{_T}_decided_at", table_name=_T)
    op.drop_table(_T)
