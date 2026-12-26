"""Merchant ad actions: operator MFA, kill switch, action state machine, audit log (Phase 09).

Revision ID: 0009_merchant_actions
Revises: 0008_ai_intelligence
Create Date: 2026-12-26

Reversible. The database enforces ADR 0022's invariants on its own, whatever writes to it:

* ``merchant_events`` is **append-only** (``reject_history_change`` of migration 0004).
* ``merchant_actions`` rows are never deleted; their proposal (ad, price, body, hash, read,
  proposer) never changes after insert; ``state`` moves only along the documented transitions.
* At most one open reprice per ad, and at most one reprice executing at a time. Emergency
  Offline actions are exempt from both, so containment is never blocked.
* ``merchant_controls`` holds exactly one row, created with the kill switch **on**.
* ``merchant_operators``: one active operator; the encrypted TOTP secret and KDF parameters of a
  row never change (re-enrolment revokes the row and adds a new one); rows are never deleted.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009_merchant_actions"
down_revision: str | None = "0008_ai_intelligence"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.DateTime(timezone=True)
_RATE = sa.Numeric(38, 18)
_JSON = postgresql.JSONB(astext_type=sa.Text())
_SHA = "~ '^[0-9a-f]{64}$'"

_STATES = (
    "PROPOSED", "CONFIRMED", "TAKING_OFFLINE", "REPRICING", "VERIFYING", "PUBLISHING",
    "CHECKING", "FAILSAFE", "PUBLISHED", "REPRICED_OFFLINE", "OFFLINE_DONE", "DRY_RUN_DONE",
    "HELD_OFFLINE", "FAILSAFE_OFFLINE", "FAILSAFE_FAILED", "ABORTED", "REJECTED", "UNKNOWN",
    "EXPIRED", "CANCELLED", "RESOLVED",
)  # fmt: skip
_IN_FLIGHT = (
    "CONFIRMED", "TAKING_OFFLINE", "REPRICING", "VERIFYING", "PUBLISHING", "CHECKING", "FAILSAFE",
)  # fmt: skip
_OPEN = ("PROPOSED", *_IN_FLIGHT, "UNKNOWN", "FAILSAFE_FAILED", "FAILSAFE_OFFLINE")
#: Mirrors app.domain.merchant_actions.TRANSITIONS as of this revision (frozen here on purpose).
_TRANSITIONS = (
    ("CHECKING", "FAILSAFE"), ("CHECKING", "PUBLISHED"), ("CHECKING", "UNKNOWN"),
    ("CONFIRMED", "ABORTED"),
    ("CONFIRMED", "DRY_RUN_DONE"), ("CONFIRMED", "OFFLINE_DONE"), ("CONFIRMED", "REPRICING"),
    ("CONFIRMED", "TAKING_OFFLINE"), ("FAILSAFE", "FAILSAFE_FAILED"),
    ("FAILSAFE", "FAILSAFE_OFFLINE"), ("FAILSAFE_FAILED", "RESOLVED"),
    ("FAILSAFE_OFFLINE", "RESOLVED"), ("PROPOSED", "CANCELLED"), ("PROPOSED", "CONFIRMED"),
    ("PROPOSED", "EXPIRED"), ("PUBLISHING", "CHECKING"), ("PUBLISHING", "FAILSAFE"),
    ("PUBLISHING", "HELD_OFFLINE"), ("PUBLISHING", "REJECTED"), ("PUBLISHING", "UNKNOWN"),
    ("REPRICING", "FAILSAFE"), ("REPRICING", "HELD_OFFLINE"), ("REPRICING", "REJECTED"),
    ("REPRICING", "UNKNOWN"), ("REPRICING", "VERIFYING"), ("TAKING_OFFLINE", "FAILSAFE"),
    ("TAKING_OFFLINE", "HELD_OFFLINE"), ("TAKING_OFFLINE", "OFFLINE_DONE"),
    ("TAKING_OFFLINE", "REJECTED"), ("TAKING_OFFLINE", "REPRICING"),
    ("TAKING_OFFLINE", "UNKNOWN"), ("UNKNOWN", "RESOLVED"), ("VERIFYING", "FAILSAFE"),
    ("VERIFYING", "HELD_OFFLINE"), ("VERIFYING", "PUBLISHING"), ("VERIFYING", "REJECTED"),
    ("VERIFYING", "REPRICED_OFFLINE"), ("VERIFYING", "UNKNOWN"),
)  # fmt: skip
#: Proposal columns: fixed at insert.
_IMMUTABLE = (
    "public_id", "kind", "adv_no", "side", "asset_code", "fiat_code", "payment_method_id",
    "publish_after", "original_status", "current_price", "new_price", "reference_price",
    "reference_snapshot_id", "reference_observed_at", "guardrails", "ad_read", "ad_fingerprint",
    "request_body", "body_sha256", "dry_run", "proposed_by", "proposed_at", "expires_at",
)  # fmt: skip


def _in(values: Sequence[str]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def upgrade() -> None:
    op.create_table(
        "merchant_operators",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("totp_ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("kdf_salt", sa.LargeBinary(), nullable=False),
        sa.Column("kdf_n", sa.Integer(), nullable=False),
        sa.Column("kdf_r", sa.Integer(), nullable=False),
        sa.Column("kdf_p", sa.Integer(), nullable=False),
        sa.Column("last_totp_step", sa.BigInteger(), nullable=True),
        # The last (at most five) failure times: a sliding 15-minute lockout window.
        sa.Column("recent_failures", postgresql.ARRAY(_TS), nullable=False, server_default="{}"),
        sa.Column("locked_until", _TS, nullable=True),
        sa.Column("enrolled_at", _TS, nullable=False),
        sa.Column("revoked_at", _TS, nullable=True),
        sa.CheckConstraint(
            "cardinality(recent_failures) <= 5", name="ck_merchant_operators_failures"
        ),
        sa.CheckConstraint(
            "kdf_n >= 16384 AND kdf_r >= 1 AND kdf_p >= 1 AND length(kdf_salt) >= 16",
            name="ck_merchant_operators_kdf",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_merchant_operators"),
    )
    op.create_index(
        "uq_merchant_operators_active",
        "merchant_operators",
        [sa.text("(true)")],
        unique=True,
        postgresql_where=sa.text("revoked_at IS NULL"),
    )

    op.create_table(
        "merchant_controls",
        sa.Column("id", sa.SmallInteger(), nullable=False),
        sa.Column("kill_switch", sa.Boolean(), nullable=False),
        sa.Column("changed_at", _TS, nullable=False),
        sa.Column("changed_by", sa.String(length=80), nullable=False),
        sa.Column("reason", sa.String(length=300), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_merchant_controls_single_row"),
        sa.PrimaryKeyConstraint("id", name="pk_merchant_controls"),
    )
    op.execute(
        "INSERT INTO merchant_controls (id, kill_switch, changed_at, changed_by, reason) "
        "VALUES (1, true, now(), 'migration 0009', 'Default: on until the operator clears it')"
    )

    a = "merchant_actions"
    op.create_table(
        a,
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("public_id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("state", sa.String(length=20), nullable=False),
        sa.Column("adv_no", sa.String(length=64), nullable=False),
        sa.Column("side", sa.String(length=4), nullable=False),
        sa.Column("asset_code", sa.String(length=10), nullable=False),
        sa.Column("fiat_code", sa.String(length=3), nullable=False),
        sa.Column("payment_method_id", sa.String(length=64), nullable=True),
        sa.Column("publish_after", sa.Boolean(), nullable=False),
        sa.Column("original_status", sa.String(length=8), nullable=False),
        sa.Column("current_price", _RATE, nullable=False),
        sa.Column("new_price", _RATE, nullable=True),
        sa.Column("reference_price", _RATE, nullable=True),
        sa.Column("reference_snapshot_id", sa.BigInteger(), nullable=True),
        sa.Column("reference_observed_at", _TS, nullable=True),
        sa.Column("guardrails", _JSON, nullable=True),
        sa.Column("ad_read", _JSON, nullable=False),
        sa.Column("ad_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("request_body", _JSON, nullable=True),
        sa.Column("body_sha256", sa.String(length=64), nullable=True),
        sa.Column("dry_run", sa.Boolean(), nullable=False),
        sa.Column("proposed_by", sa.String(length=80), nullable=False),
        sa.Column("proposed_at", _TS, nullable=False),
        sa.Column("expires_at", _TS, nullable=False),
        sa.Column("confirmed_by", sa.String(length=80), nullable=True),
        sa.Column("confirmed_at", _TS, nullable=True),
        sa.Column("totp_step", sa.BigInteger(), nullable=True),
        sa.Column("reprice_sent_at", _TS, nullable=True),
        sa.Column("outcome_code", sa.String(length=40), nullable=True),
        sa.Column("outcome_detail", sa.String(length=300), nullable=True),
        sa.Column("finished_at", _TS, nullable=True),
        sa.Column("updated_at", _TS, nullable=False),
        sa.CheckConstraint("kind IN ('REPRICE', 'GO_OFFLINE')", name=f"ck_{a}_kind"),
        sa.CheckConstraint(f"state IN ({_in(_STATES)})", name=f"ck_{a}_state"),
        sa.CheckConstraint("side IN ('BUY', 'SELL')", name=f"ck_{a}_side"),
        sa.CheckConstraint(
            "original_status IN ('ONLINE', 'OFFLINE')", name=f"ck_{a}_original_status"
        ),
        sa.CheckConstraint(
            "(kind = 'REPRICE') = (new_price IS NOT NULL AND request_body IS NOT NULL "
            "AND body_sha256 IS NOT NULL AND payment_method_id IS NOT NULL "
            "AND reference_price IS NOT NULL)",
            name=f"ck_{a}_reprice_fields",
        ),
        sa.CheckConstraint(
            "kind = 'REPRICE' OR publish_after = false", name=f"ck_{a}_offline_never_publishes"
        ),
        sa.CheckConstraint(
            "current_price > 0 AND (new_price IS NULL OR new_price > 0) "
            "AND (reference_price IS NULL OR reference_price > 0)",
            name=f"ck_{a}_prices_positive",
        ),
        sa.CheckConstraint(
            f"ad_fingerprint {_SHA} AND (body_sha256 IS NULL OR body_sha256 {_SHA})",
            name=f"ck_{a}_hashes",
        ),
        sa.CheckConstraint("expires_at > proposed_at", name=f"ck_{a}_validity"),
        sa.CheckConstraint(
            "(state IN ('PROPOSED', 'EXPIRED', 'CANCELLED')) = (confirmed_at IS NULL)",
            name=f"ck_{a}_confirmation",
        ),
        sa.PrimaryKeyConstraint("id", name=f"pk_{a}"),
        sa.UniqueConstraint("public_id", name=f"uq_{a}_public_id"),
    )
    op.create_index(
        "uq_merchant_actions_open_per_ad",
        a,
        ["adv_no"],
        unique=True,
        # Emergency containment (GO_OFFLINE) is never blocked by an open reprice.
        postgresql_where=sa.text(f"kind = 'REPRICE' AND state IN ({_in(_OPEN)})"),
    )
    op.create_index(
        "uq_merchant_actions_one_in_flight",
        a,
        [sa.text("(true)")],
        unique=True,
        # Reprices run one at a time; emergency containment is never blocked by one.
        postgresql_where=sa.text(f"kind = 'REPRICE' AND state IN ({_in(_IN_FLIGHT)})"),
    )
    op.create_index("ix_merchant_actions_reprice_sent_at", a, ["reprice_sent_at"])

    e = "merchant_events"
    op.create_table(
        e,
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("action_id", sa.BigInteger(), nullable=True),
        sa.Column("at", _TS, nullable=False),
        sa.Column("event", sa.String(length=40), nullable=False),
        sa.Column("state", sa.String(length=20), nullable=True),
        sa.Column("actor", sa.String(length=80), nullable=False),
        sa.Column("detail", _JSON, nullable=False),
        sa.ForeignKeyConstraint(
            ["action_id"],
            ["merchant_actions.id"],
            name=f"fk_{e}_action_id_merchant_actions",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=f"pk_{e}"),
    )
    op.create_index("ix_merchant_events_action", e, ["action_id", "id"])

    pairs = ", ".join(f"('{x}', '{y}')" for x, y in _TRANSITIONS)
    changed = " OR ".join(f"NEW.{c} IS DISTINCT FROM OLD.{c}" for c in _IMMUTABLE)
    op.execute(
        f"""
        CREATE FUNCTION merchant_action_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'merchant_actions rows are never deleted'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            IF {changed} THEN
                RAISE EXCEPTION 'a merchant action proposal is immutable'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            IF NEW.state IS DISTINCT FROM OLD.state
               AND (OLD.state, NEW.state) NOT IN ({pairs}) THEN
                RAISE EXCEPTION 'merchant action transition % -> % is not allowed',
                    OLD.state, NEW.state USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END;
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER trg_merchant_actions_guard BEFORE UPDATE OR DELETE ON merchant_actions "
        "FOR EACH ROW EXECUTE FUNCTION merchant_action_guard()"
    )
    op.execute(
        """
        CREATE FUNCTION merchant_operator_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'merchant operators are revoked, never deleted'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            IF NEW.name IS DISTINCT FROM OLD.name
               OR NEW.totp_ciphertext IS DISTINCT FROM OLD.totp_ciphertext
               OR NEW.kdf_salt IS DISTINCT FROM OLD.kdf_salt
               OR NEW.kdf_n IS DISTINCT FROM OLD.kdf_n OR NEW.kdf_r IS DISTINCT FROM OLD.kdf_r
               OR NEW.kdf_p IS DISTINCT FROM OLD.kdf_p
               OR NEW.enrolled_at IS DISTINCT FROM OLD.enrolled_at
               OR (OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at)
               OR (OLD.last_totp_step IS NOT NULL AND NEW.last_totp_step IS NULL)
               OR (NEW.last_totp_step IS DISTINCT FROM OLD.last_totp_step
                   AND NEW.last_totp_step <= coalesce(OLD.last_totp_step, -1)) THEN
                RAISE EXCEPTION 'operator enrolment is immutable and TOTP steps only increase'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END;
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER trg_merchant_operators_guard BEFORE UPDATE OR DELETE "
        "ON merchant_operators FOR EACH ROW EXECUTE FUNCTION merchant_operator_guard()"
    )
    op.execute(
        "CREATE TRIGGER trg_merchant_events_append_only BEFORE UPDATE OR DELETE "
        "ON merchant_events FOR EACH ROW EXECUTE FUNCTION reject_history_change()"
    )
    op.execute(
        "CREATE TRIGGER trg_merchant_controls_no_delete BEFORE DELETE "
        "ON merchant_controls FOR EACH ROW EXECUTE FUNCTION reject_history_change()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER trg_merchant_controls_no_delete ON merchant_controls")
    op.execute("DROP TRIGGER trg_merchant_events_append_only ON merchant_events")
    op.execute("DROP TRIGGER trg_merchant_operators_guard ON merchant_operators")
    op.execute("DROP FUNCTION merchant_operator_guard()")
    op.execute("DROP TRIGGER trg_merchant_actions_guard ON merchant_actions")
    op.execute("DROP FUNCTION merchant_action_guard()")
    op.drop_index("ix_merchant_events_action", table_name="merchant_events")
    op.drop_table("merchant_events")
    op.drop_index("ix_merchant_actions_reprice_sent_at", table_name="merchant_actions")
    op.drop_index("uq_merchant_actions_one_in_flight", table_name="merchant_actions")
    op.drop_index("uq_merchant_actions_open_per_ad", table_name="merchant_actions")
    op.drop_table("merchant_actions")
    op.drop_table("merchant_controls")
    op.drop_index("uq_merchant_operators_active", table_name="merchant_operators")
    op.drop_table("merchant_operators")
