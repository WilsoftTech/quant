"""Double-entry ledger, sources and reconciliation (Phase 07).

Revision ID: 0007_ledger_accounting
Revises: 0006_paper_trading
Create Date: 2026-12-25

Reversible. The database enforces the ledger's invariants on its own, whatever writes to it:

* ``ledger_accounts``, ``journal_entries``, ``postings``, ``trade_cycles``,
  ``trade_cycle_entries``, ``statement_imports``, ``source_records``, ``reconciliation_matches`` and
  ``reconciliation_explanations`` are **append-only** (``reject_history_change`` of migration 0004).
* A posting's currency is its account's currency (composite foreign key).
* At commit, every journal entry has at least two postings and they sum to zero **per currency**
  (deferred constraint triggers on both tables).
* An entry is reversed at most once, and a reversal reverses an entry that is not a reversal.

``source_record_personal`` holds encrypted personal fields only, and is the one table rows are
deleted from (``LEDGER_PERSONAL_DATA_RETENTION_DAYS``). Ledger records themselves are kept: they
are the books.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007_ledger_accounting"
down_revision: str | None = "0006_paper_trading"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.DateTime(timezone=True)
_AMOUNT = sa.Numeric(38, 18)
_JSON = postgresql.JSONB(astext_type=sa.Text())
_SHA = "~ '^[0-9a-f]{64}$'"

_APPEND_ONLY = (
    "ledger_accounts",
    "journal_entries",
    "postings",
    "trade_cycles",
    "trade_cycle_entries",
    "statement_imports",
    "source_records",
    "reconciliation_matches",
    "reconciliation_explanations",
)


def upgrade() -> None:
    a = "ledger_accounts"
    op.create_table(
        a,
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("code", sa.String(length=200), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("account_type", sa.String(length=16), nullable=False),
        sa.Column("currency", sa.String(length=10), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("rails", postgresql.ARRAY(sa.String(length=64)), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("created_by", sa.String(length=100), nullable=False),
        sa.CheckConstraint(
            "account_type IN ('ASSET', 'LIABILITY', 'EQUITY', 'INCOME', 'EXPENSE')",
            name=f"ck_{a}_account_type",
        ),
        sa.CheckConstraint(
            "role IN ('GENERAL', 'EXCHANGE', 'EXCHANGE_FEE', 'CLEARING', 'CONVERSION')",
            name=f"ck_{a}_role",
        ),
        sa.CheckConstraint(f"content_sha256 {_SHA}", name=f"ck_{a}_content_sha256"),
        sa.PrimaryKeyConstraint("id", name=f"pk_{a}"),
        sa.UniqueConstraint("code", name=f"uq_{a}_code"),
        sa.UniqueConstraint("id", "currency", name=f"uq_{a}_id_currency"),
    )
    # One account per role and currency (GENERAL excepted).
    op.create_index(
        "uq_ledger_accounts_role_currency",
        a,
        ["role", "currency"],
        unique=True,
        postgresql_where=sa.text("role <> 'GENERAL'"),
    )

    e = "journal_entries"
    op.create_table(
        e,
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("public_id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("entry_key", sa.String(length=160), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("source", sa.String(length=20), nullable=False),
        sa.Column("occurred_at", _TS, nullable=False),
        sa.Column("recorded_at", _TS, nullable=False),
        sa.Column("description", sa.String(length=300), nullable=False),
        sa.Column("reverses_id", sa.BigInteger(), nullable=True),
        sa.Column("created_by", sa.String(length=100), nullable=False),
        sa.CheckConstraint(
            "source IN ('MANUAL', 'OPENING', 'BINANCE_ORDER', 'STATEMENT_LINE', "
            "'RECLASSIFICATION', 'REVERSAL')",
            name=f"ck_{e}_source",
        ),
        sa.CheckConstraint(
            "(source = 'REVERSAL') = (reverses_id IS NOT NULL)", name=f"ck_{e}_reversal"
        ),
        sa.CheckConstraint("reverses_id IS NULL OR reverses_id <> id", name=f"ck_{e}_not_self"),
        sa.CheckConstraint(f"content_sha256 {_SHA}", name=f"ck_{e}_content_sha256"),
        sa.ForeignKeyConstraint(
            ["reverses_id"], [f"{e}.id"], name=f"fk_{e}_reverses_id_{e}", ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=f"pk_{e}"),
        sa.UniqueConstraint("public_id", name=f"uq_{e}_public_id"),
        sa.UniqueConstraint("entry_key", name=f"uq_{e}_entry_key"),
        sa.UniqueConstraint("reverses_id", name=f"uq_{e}_reverses_id"),
    )
    op.create_index("ix_journal_entries_occurred", e, ["occurred_at", "id"])

    p = "postings"
    op.create_table(
        p,
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("entry_id", sa.BigInteger(), nullable=False),
        sa.Column("line", sa.SmallInteger(), nullable=False),
        sa.Column("account_id", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(length=10), nullable=False),
        sa.Column("amount", _AMOUNT, nullable=False),
        sa.CheckConstraint("amount <> 0", name=f"ck_{p}_amount_nonzero"),
        sa.CheckConstraint("line >= 1", name=f"ck_{p}_line_positive"),
        sa.ForeignKeyConstraint(
            ["entry_id"], [f"{e}.id"], name=f"fk_{p}_entry_id_{e}", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["account_id", "currency"],
            [f"{a}.id", f"{a}.currency"],
            name=f"fk_{p}_account_id_{a}",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=f"pk_{p}"),
        sa.UniqueConstraint("entry_id", "line", name=f"uq_{p}_entry_line"),
    )
    op.create_index("ix_postings_account", p, ["account_id"])

    op.execute(
        """
        CREATE FUNCTION check_entry_balanced() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            -- NEW.entry_id does not exist on journal_entries, so read it through jsonb.
            target bigint := CASE WHEN TG_TABLE_NAME = 'postings'
                THEN (to_jsonb(NEW) ->> 'entry_id')::bigint ELSE NEW.id END;
            lines integer;
            off_currency text;
        BEGIN
            SELECT count(*) INTO lines FROM postings WHERE entry_id = target;
            IF lines < 2 THEN
                RAISE EXCEPTION 'journal entry % has % posting(s); at least 2 are required',
                    target, lines USING ERRCODE = 'check_violation';
            END IF;
            SELECT currency INTO off_currency FROM postings WHERE entry_id = target
                GROUP BY currency HAVING sum(amount) <> 0 LIMIT 1;
            IF off_currency IS NOT NULL THEN
                RAISE EXCEPTION 'journal entry % does not balance in %', target, off_currency
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NULL;
        END;
        $$
        """
    )
    for table in (e, p):
        op.execute(
            f"CREATE CONSTRAINT TRIGGER trg_{table}_balanced AFTER INSERT ON {table} "
            "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_entry_balanced()"
        )
    op.execute(
        """
        CREATE FUNCTION check_reversal_target() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.reverses_id IS NOT NULL AND EXISTS (
                SELECT 1 FROM journal_entries WHERE id = NEW.reverses_id AND source = 'REVERSAL'
            ) THEN
                RAISE EXCEPTION 'a reversal cannot be reversed' USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END;
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER trg_journal_entries_reversal_target BEFORE INSERT ON journal_entries "
        "FOR EACH ROW EXECUTE FUNCTION check_reversal_target()"
    )

    c = "trade_cycles"
    op.create_table(
        c,
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("cycle_key", sa.String(length=80), nullable=False),
        sa.Column("description", sa.String(length=300), nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("created_by", sa.String(length=100), nullable=False),
        sa.PrimaryKeyConstraint("id", name=f"pk_{c}"),
        sa.UniqueConstraint("cycle_key", name=f"uq_{c}_cycle_key"),
    )
    m = "trade_cycle_entries"
    op.create_table(
        m,
        sa.Column("cycle_id", sa.BigInteger(), nullable=False),
        sa.Column("entry_id", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["cycle_id"], [f"{c}.id"], name=f"fk_{m}_cycle_id_{c}", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["entry_id"], [f"{e}.id"], name=f"fk_{m}_entry_id_{e}", ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("cycle_id", "entry_id", name=f"pk_{m}"),
        # An entry belongs to one cycle at most.
        sa.UniqueConstraint("entry_id", name=f"uq_{m}_entry_id"),
    )

    i = "statement_imports"
    op.create_table(
        i,
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("public_id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("source_key", sa.String(length=80), nullable=False),
        sa.Column("account_id", sa.BigInteger(), nullable=False),
        sa.Column("file_sha256", sa.String(length=64), nullable=False),
        sa.Column("mapping_sha256", sa.String(length=64), nullable=False),
        sa.Column("rows", sa.Integer(), nullable=False),
        sa.Column("created_records", sa.Integer(), nullable=False),
        sa.Column("imported_at", _TS, nullable=False),
        sa.Column("imported_by", sa.String(length=100), nullable=False),
        sa.CheckConstraint(f"file_sha256 {_SHA}", name=f"ck_{i}_file_sha256"),
        sa.CheckConstraint(f"mapping_sha256 {_SHA}", name=f"ck_{i}_mapping_sha256"),
        sa.CheckConstraint(
            "rows >= 0 AND created_records >= 0 AND created_records <= rows", name=f"ck_{i}_counts"
        ),
        sa.ForeignKeyConstraint(
            ["account_id"], [f"{a}.id"], name=f"fk_{i}_account_id_{a}", ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=f"pk_{i}"),
        sa.UniqueConstraint("public_id", name=f"uq_{i}_public_id"),
        sa.UniqueConstraint("source_key", "file_sha256", name=f"uq_{i}_source_file"),
    )

    s = "source_records"
    op.create_table(
        s,
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("public_id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("record_key", sa.String(length=160), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("import_id", sa.BigInteger(), nullable=True),
        sa.Column("account_id", sa.BigInteger(), nullable=True),
        sa.Column("occurred_at", _TS, nullable=False),
        sa.Column("has_time", sa.Boolean(), nullable=False),
        sa.Column("currency", sa.String(length=10), nullable=False),
        sa.Column("amount", _AMOUNT, nullable=False),
        sa.Column("side", sa.String(length=4), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=True),
        sa.Column("payment_method", sa.String(length=64), nullable=True),
        sa.Column("not_posted_reason", sa.String(length=32), nullable=True),
        sa.Column("details", _JSON, nullable=False),
        sa.Column("entry_id", sa.BigInteger(), nullable=True),
        sa.Column("recorded_at", _TS, nullable=False),
        sa.Column("recorded_by", sa.String(length=100), nullable=False),
        sa.CheckConstraint("kind IN ('BINANCE_ORDER', 'STATEMENT_LINE')", name=f"ck_{s}_kind"),
        sa.CheckConstraint(f"content_sha256 {_SHA}", name=f"ck_{s}_content_sha256"),
        sa.CheckConstraint(
            "(kind = 'STATEMENT_LINE') = (account_id IS NOT NULL AND import_id IS NOT NULL)",
            name=f"ck_{s}_line_fields",
        ),
        sa.CheckConstraint(
            "(kind = 'BINANCE_ORDER') = (side IS NOT NULL AND status IS NOT NULL)",
            name=f"ck_{s}_order_fields",
        ),
        sa.CheckConstraint("side IS NULL OR side IN ('BUY', 'SELL')", name=f"ck_{s}_side"),
        sa.CheckConstraint(
            "kind = 'BINANCE_ORDER' OR amount <> 0", name=f"ck_{s}_line_amount_nonzero"
        ),
        sa.CheckConstraint("kind = 'STATEMENT_LINE' OR amount > 0", name=f"ck_{s}_order_amount"),
        sa.CheckConstraint(
            "(entry_id IS NULL) = (not_posted_reason IS NOT NULL)", name=f"ck_{s}_posted"
        ),
        sa.ForeignKeyConstraint(
            ["import_id"], [f"{i}.id"], name=f"fk_{s}_import_id_{i}", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["account_id"], [f"{a}.id"], name=f"fk_{s}_account_id_{a}", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["entry_id"], [f"{e}.id"], name=f"fk_{s}_entry_id_{e}", ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=f"pk_{s}"),
        sa.UniqueConstraint("public_id", name=f"uq_{s}_public_id"),
        sa.UniqueConstraint("record_key", name=f"uq_{s}_record_key"),
        sa.UniqueConstraint("entry_id", name=f"uq_{s}_entry_id"),
    )
    op.create_index("ix_source_records_kind_occurred", s, ["kind", "occurred_at"])

    pr = "source_record_personal"
    op.create_table(
        pr,
        sa.Column("record_id", sa.BigInteger(), nullable=False),
        sa.Column("memo_enc", sa.LargeBinary(), nullable=True),
        sa.Column("counterparty_enc", sa.LargeBinary(), nullable=True),
        sa.Column("created_at", _TS, nullable=False),
        sa.CheckConstraint(
            "memo_enc IS NOT NULL OR counterparty_enc IS NOT NULL", name=f"ck_{pr}_not_empty"
        ),
        sa.ForeignKeyConstraint(
            ["record_id"], [f"{s}.id"], name=f"fk_{pr}_record_id_{s}", ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("record_id", name=f"pk_{pr}"),
    )

    rm = "reconciliation_matches"
    op.create_table(
        rm,
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("order_record_id", sa.BigInteger(), nullable=False),
        sa.Column("line_record_id", sa.BigInteger(), nullable=False),
        sa.Column("delta_seconds", sa.Integer(), nullable=False),
        sa.Column("rules", _JSON, nullable=False),
        sa.Column("matched_at", _TS, nullable=False),
        sa.Column("matched_by", sa.String(length=100), nullable=False),
        sa.ForeignKeyConstraint(
            ["order_record_id"],
            [f"{s}.id"],
            name=f"fk_{rm}_order_record_id_{s}",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["line_record_id"],
            [f"{s}.id"],
            name=f"fk_{rm}_line_record_id_{s}",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=f"pk_{rm}"),
        sa.UniqueConstraint("order_record_id", name=f"uq_{rm}_order_record_id"),
        sa.UniqueConstraint("line_record_id", name=f"uq_{rm}_line_record_id"),
    )

    rx = "reconciliation_explanations"
    op.create_table(
        rx,
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("record_id", sa.BigInteger(), nullable=False),
        sa.Column("note", sa.String(length=300), nullable=False),
        sa.Column("reclass_entry_id", sa.BigInteger(), nullable=True),
        sa.Column("explained_at", _TS, nullable=False),
        sa.Column("explained_by", sa.String(length=100), nullable=False),
        sa.ForeignKeyConstraint(
            ["record_id"], [f"{s}.id"], name=f"fk_{rx}_record_id_{s}", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["reclass_entry_id"],
            [f"{e}.id"],
            name=f"fk_{rx}_reclass_entry_id_{e}",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=f"pk_{rx}"),
        sa.UniqueConstraint("record_id", name=f"uq_{rx}_record_id"),
        sa.UniqueConstraint("reclass_entry_id", name=f"uq_{rx}_reclass_entry_id"),
    )

    for table in _APPEND_ONLY:
        op.execute(
            f"CREATE TRIGGER trg_{table}_append_only BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION reject_history_change()"
        )


def downgrade() -> None:
    for table in reversed(_APPEND_ONLY):
        op.execute(f"DROP TRIGGER trg_{table}_append_only ON {table}")
    op.drop_table("reconciliation_explanations")
    op.drop_table("reconciliation_matches")
    op.drop_table("source_record_personal")
    op.drop_index("ix_source_records_kind_occurred", table_name="source_records")
    op.drop_table("source_records")
    op.drop_table("statement_imports")
    op.drop_table("trade_cycle_entries")
    op.drop_table("trade_cycles")
    op.execute("DROP TRIGGER trg_journal_entries_reversal_target ON journal_entries")
    op.execute("DROP FUNCTION check_reversal_target()")
    for table in ("journal_entries", "postings"):
        op.execute(f"DROP TRIGGER trg_{table}_balanced ON {table}")
    op.execute("DROP FUNCTION check_entry_balanced()")
    op.drop_index("ix_postings_account", table_name="postings")
    op.drop_table("postings")
    op.drop_index("ix_journal_entries_occurred", table_name="journal_entries")
    op.drop_table("journal_entries")
    op.drop_index("uq_ledger_accounts_role_currency", table_name="ledger_accounts")
    op.drop_table("ledger_accounts")
