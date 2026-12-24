"""Paper trading and backtesting (Phase 06).

Revision ID: 0006_paper_trading
Revises: 0005_notification_deliveries
Create Date: 2026-12-24

Reversible. ``strategies`` is append-only (the ``reject_history_change`` trigger of migration
0004). ``simulation_runs`` records each run's inputs, seed, data window and results;
``paper_trades`` its simulated cycles. Every row is labelled PAPER by a check constraint.
Retention: ``SIMULATION_RETENTION_DAYS`` (default 180) after a run finished.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006_paper_trading"
down_revision: str | None = "0005_notification_deliveries"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.DateTime(timezone=True)
_FIAT = sa.Numeric(38, 8)
_CRYPTO = sa.Numeric(38, 18)
_RATE = sa.Numeric(38, 18)
_RATIO = sa.Numeric(20, 10)
_JSON = postgresql.JSONB(astext_type=sa.Text())
_OUTCOMES = "'COMPLETED', 'MISSED', 'CANCELLED', 'TIMED_OUT', 'STRANDED', 'ABANDONED'"


def upgrade() -> None:
    op.create_table(
        "strategies",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("strategy_key", sa.String(length=80), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("description", sa.String(length=300), nullable=False),
        sa.Column("content", _JSON, nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("created_by", sa.String(length=100), nullable=False),
        sa.CheckConstraint("version >= 1", name="ck_strategies_version_positive"),
        sa.CheckConstraint(
            "content_sha256 ~ '^[0-9a-f]{64}$'", name="ck_strategies_content_sha256"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_strategies"),
        sa.UniqueConstraint("strategy_key", "version", name="uq_strategies_key_version"),
    )
    op.execute(
        "CREATE TRIGGER trg_strategies_append_only BEFORE UPDATE OR DELETE ON strategies "
        "FOR EACH ROW EXECUTE FUNCTION reject_history_change()"
    )

    r = "simulation_runs"
    op.create_table(
        r,
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("public_id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("result_mode", sa.String(length=8), server_default="PAPER", nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("end_reason", sa.String(length=32), nullable=True),
        sa.Column("strategy_id", sa.BigInteger(), nullable=False),
        sa.Column("provider_id", sa.String(length=32), nullable=False),
        sa.Column("source_data_mode", sa.String(length=8), nullable=False),
        sa.Column("seed", sa.BigInteger(), nullable=False),
        sa.Column("assumptions", _JSON, nullable=False),
        sa.Column("assumptions_sha256", sa.String(length=64), nullable=False),
        sa.Column("stale_after_seconds", sa.Integer(), nullable=False),
        sa.Column("window_start", _TS, nullable=False),
        sa.Column("window_end", _TS, nullable=True),
        sa.Column("snapshots", sa.Integer(), server_default="0", nullable=False),
        sa.Column("ticks", sa.Integer(), server_default="0", nullable=False),
        sa.Column("inputs_sha256", sa.String(length=64), nullable=True),
        sa.Column("results_sha256", sa.String(length=64), nullable=True),
        sa.Column("cost_fingerprints", _JSON, nullable=False),
        sa.Column("trades", sa.Integer(), server_default="0", nullable=False),
        sa.Column("filled", sa.Integer(), server_default="0", nullable=False),
        sa.Column("net_profit", _FIAT, nullable=True),
        sa.Column("return_on_capital", _RATIO, nullable=True),
        sa.Column("metrics", _JSON, nullable=True),
        sa.Column("sensitivity", _JSON, nullable=True),
        sa.Column("created_by", sa.String(length=100), nullable=False),
        sa.Column("started_at", _TS, nullable=False),
        sa.Column("finished_at", _TS, nullable=True),
        sa.CheckConstraint("kind IN ('BACKTEST', 'PAPER')", name=f"ck_{r}_kind"),
        sa.CheckConstraint("result_mode = 'PAPER'", name=f"ck_{r}_result_mode"),
        sa.CheckConstraint(
            "status IN ('RUNNING', 'COMPLETED', 'STOPPED', 'FAILED')", name=f"ck_{r}_status"
        ),
        sa.CheckConstraint("(status = 'RUNNING') = (finished_at IS NULL)", name=f"ck_{r}_finished"),
        sa.CheckConstraint("source_data_mode IN ('LIVE', 'MOCK')", name=f"ck_{r}_source_data_mode"),
        sa.CheckConstraint(
            "window_end IS NULL OR window_end >= window_start", name=f"ck_{r}_window_order"
        ),
        sa.CheckConstraint(
            "assumptions_sha256 ~ '^[0-9a-f]{64}$'", name=f"ck_{r}_assumptions_sha256"
        ),
        sa.CheckConstraint(
            "trades >= 0 AND filled >= 0 AND filled <= trades AND snapshots >= 0 AND ticks >= 0",
            name=f"ck_{r}_counts",
        ),
        sa.ForeignKeyConstraint(
            ["strategy_id"],
            ["strategies.id"],
            name=f"fk_{r}_strategy_id_strategies",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["provider_id"],
            ["data_providers.id"],
            name=f"fk_{r}_provider_id_data_providers",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=f"pk_{r}"),
        sa.UniqueConstraint("public_id", name=f"uq_{r}_public_id"),
    )
    op.create_index("ix_simulation_runs_kind_started", r, ["kind", "started_at"])

    t = "paper_trades"
    op.create_table(
        t,
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("result_mode", sa.String(length=8), server_default="PAPER", nullable=False),
        sa.Column("opportunity_key", sa.String(length=300), nullable=False),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("miss_reason", sa.String(length=32), nullable=True),
        sa.Column("detected_at", _TS, nullable=False),
        sa.Column("decided_at", _TS, nullable=False),
        sa.Column("released_at", _TS, nullable=True),
        sa.Column("buy_payment_method_id", sa.String(length=64), nullable=False),
        sa.Column("sell_payment_method_id", sa.String(length=64), nullable=False),
        sa.Column("buy_price", _RATE, nullable=True),
        sa.Column("sell_price", _RATE, nullable=True),
        sa.Column("quantity", _CRYPTO, nullable=True),
        sa.Column("fiat_paid", _FIAT, nullable=True),
        sa.Column("capital_required", _FIAT, nullable=True),
        sa.Column("net_profit", _FIAT, nullable=True),
        sa.Column("details", _JSON, nullable=False),
        sa.CheckConstraint("result_mode = 'PAPER'", name=f"ck_{t}_result_mode"),
        sa.CheckConstraint(f"outcome IN ({_OUTCOMES})", name=f"ck_{t}_outcome"),
        sa.CheckConstraint(
            "(outcome = 'ABANDONED') = (net_profit IS NULL)", name=f"ck_{t}_net_known"
        ),
        sa.CheckConstraint(
            "(outcome = 'MISSED') = (miss_reason IS NOT NULL)", name=f"ck_{t}_miss_reason"
        ),
        sa.CheckConstraint("sequence >= 1", name=f"ck_{t}_sequence_positive"),
        sa.CheckConstraint("decided_at >= detected_at", name=f"ck_{t}_decided_order"),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["simulation_runs.id"],
            name=f"fk_{t}_run_id_simulation_runs",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
        sa.UniqueConstraint("run_id", "sequence", name="uq_paper_trades_run_sequence"),
    )
    op.create_index("ix_paper_trades_run_decided", t, ["run_id", "decided_at"])


def downgrade() -> None:
    op.drop_index("ix_paper_trades_run_decided", table_name="paper_trades")
    op.drop_table("paper_trades")
    op.drop_index("ix_simulation_runs_kind_started", table_name="simulation_runs")
    op.drop_table("simulation_runs")
    # The trigger function belongs to migration 0004 and stays.
    op.execute("DROP TRIGGER trg_strategies_append_only ON strategies")
    op.drop_table("strategies")
