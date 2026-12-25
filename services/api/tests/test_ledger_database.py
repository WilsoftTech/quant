"""Phase 07 storage against an isolated PostgreSQL test database (name ending in _test).

Skipped without TEST_DATABASE_URL. Proves that the database itself refuses unbalanced, edited or
deleted entries, and runs the import → reconcile → explain → report path end to end. All data
is fictitious.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.protection import FieldProtector, generate_key
from app.database.session import Database
from app.domain.ledger import EntrySource, JournalEntry, Posting
from app.domain.ledger_sources import AdvertisementRole, OrderSide, OrderStatus
from app.domain.reconciliation import ExceptionKind, ReconciliationRules
from app.services.ledger.files import load_entry_file, parse_statement
from app.services.ledger.repository import LedgerRepository, LedgerStoreError
from scripts import ledger as ledger_cli
from tests.conftest import client_for, make_settings
from tests.ledger_helpers import EXAMPLE_CONFIG, EXAMPLE_OPENING, T0, chart, config, order
from tests.test_database import migrated, test_database_url  # noqa: F401 - pytest fixtures

pytestmark = pytest.mark.database
D = Decimal
KEY = generate_key()
RULES = ReconciliationRules()
NOW = T0 + timedelta(days=1)
TABLES = (
    "reconciliation_explanations, reconciliation_matches, source_record_personal, "
    "source_records, statement_imports, trade_cycle_entries, trade_cycles, postings, "
    "journal_entries, ledger_accounts"
)

# Fictitious statement rows: the MTN payment of order 1001 and an unrelated deposit.
MTN_CSV = (
    b"Date,Transaction ID,Amount,Fee,Status,Description,From/To\n"
    b"2026-12-20 12:20:00,TX1,-380000,0,SUCCESSFUL,Payment to seller,Jane Example\n"
    b"2026-12-20 15:00:00,TX2,50000,0,SUCCESSFUL,Own top-up,0700000000\n"
)
AIRTEL_CSV = b"Transaction Date,Credit,Debit,Charges,Reference\n20/12/2026 13:10,192500,,0,AR1\n"


def clean(db: Database) -> None:
    # TRUNCATE does not fire the row-level append-only triggers; it is used on _test only.
    with db.transaction() as session:
        session.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))


@pytest.fixture
def ledger(migrated: Database) -> Iterator[LedgerRepository]:  # noqa: F811
    clean(migrated)
    repo = LedgerRepository(migrated, FieldProtector(KEY))
    repo.import_chart(chart(), by="Test Operator", now=T0)
    yield repo
    clean(migrated)


def entry(key: str, *postings: tuple[str, str, str]) -> JournalEntry:
    return JournalEntry(
        key=key,
        occurred_at=T0,
        description="test",
        source=EntrySource.MANUAL,
        postings=tuple(Posting(account=a, currency=c, amount=D(v)) for a, c, v in postings),
    )


# --- the database enforces the invariants on its own -------------------------------------------


def _raw_entry(db: Database, postings: list[tuple[str, str, str]]) -> None:
    with db.transaction() as session:
        entry_id = session.execute(
            text(
                "INSERT INTO journal_entries (public_id, entry_key, content_sha256, source, "
                "occurred_at, recorded_at, description, created_by) VALUES "
                "(gen_random_uuid(), :k, repeat('a', 64), 'MANUAL', now(), now(), 'raw', 'x') "
                "RETURNING id"
            ),
            {"k": f"raw:{len(postings)}:{postings[0][2]}"},
        ).scalar_one()
        for line, (code, currency, amount) in enumerate(postings, start=1):
            session.execute(
                text(
                    "INSERT INTO postings (entry_id, line, account_id, currency, amount) "
                    "SELECT :e, :l, id, :c, :a FROM ledger_accounts WHERE code = :code"
                ),
                {"e": entry_id, "l": line, "c": currency, "a": D(amount), "code": code},
            )


@pytest.mark.parametrize(
    "postings",
    [
        [("assets:mtn:ugx", "UGX", "100")],
        [("assets:mtn:ugx", "UGX", "100"), ("equity:owner:ugx", "UGX", "-99")],
        [("assets:mtn:ugx", "UGX", "100"), ("assets:binance:usdt", "USDT", "-100")],
    ],
)
def test_the_database_refuses_unbalanced_entries_at_commit(
    ledger: LedgerRepository,
    migrated: Database,  # noqa: F811
    postings: list[tuple[str, str, str]],
) -> None:
    with pytest.raises(DBAPIError, match=r"posting|balance"):
        _raw_entry(migrated, postings)
    assert ledger.entry_count() == 0


def test_the_database_refuses_a_posting_in_another_currency(
    ledger: LedgerRepository,
    migrated: Database,  # noqa: F811
) -> None:
    with pytest.raises(DBAPIError):
        _raw_entry(migrated, [("assets:mtn:ugx", "USDT", "1"), ("equity:owner:ugx", "USDT", "-1")])


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE postings SET amount = amount * 2",
        "DELETE FROM postings",
        "UPDATE journal_entries SET description = 'edited'",
        "DELETE FROM journal_entries",
        "UPDATE ledger_accounts SET name = 'renamed'",
        "DELETE FROM source_records",
    ],
)
def test_entries_and_sources_cannot_be_edited_or_deleted(
    ledger: LedgerRepository,
    migrated: Database,  # noqa: F811
    statement: str,
) -> None:
    ledger.post(load_entry_file(EXAMPLE_OPENING).entry, by="Test Operator", now=T0)
    ledger.store_orders([order()], by="Test Operator", now=T0)
    with pytest.raises(DBAPIError, match="append-only"), migrated.transaction() as session:
        session.execute(text(statement))


def test_reversals_happen_once_and_are_not_reversed(ledger: LedgerRepository) -> None:
    ledger.post(
        [entry("m:1", ("assets:mtn:ugx", "UGX", "250"), ("equity:owner:ugx", "UGX", "-250"))],
        by="Test Operator",
        now=T0,
    )
    result = ledger.reverse("m:1", reason="typo", by="Test Operator", now=NOW)
    assert result.created
    with pytest.raises(LedgerStoreError, match="already reversed"):
        ledger.reverse("m:1", reason="again", by="Test Operator", now=NOW)
    with pytest.raises(LedgerStoreError, match="not reversed again"):
        ledger.reverse(result.key, reason="again", by="Test Operator", now=NOW)
    assert ledger.trial_balance() == {"UGX": 0}
    stored = ledger.entry("m:1")
    assert stored is not None
    assert stored.reversed_by == result.key


def test_chart_and_entries_are_idempotent_and_immutable(ledger: LedgerRepository) -> None:
    assert ledger.import_chart(chart(), by="Test Operator", now=NOW) == (0, len(chart().accounts))
    renamed = chart().accounts[0].model_copy(update={"name": "Renamed"})
    with pytest.raises(LedgerStoreError, match="immutable"):
        ledger.import_chart(type(chart())(accounts=(renamed,)), by="Test Operator", now=NOW)
    opening = load_entry_file(EXAMPLE_OPENING).entry
    assert [r.created for r in ledger.post(opening, by="Test Operator", now=T0)] == [True]
    assert [r.created for r in ledger.post(opening, by="Test Operator", now=T0)] == [False]
    changed = opening[0].model_copy(update={"description": "changed"})
    with pytest.raises(LedgerStoreError, match="other content"):
        ledger.post([changed], by="Test Operator", now=T0)
    with pytest.raises(LedgerStoreError, match="come from their sources"):
        ledger.post(
            [changed.model_copy(update={"source": EntrySource.BINANCE_ORDER, "key": "x:1"})],
            by="Test Operator",
            now=T0,
        )


def test_order_history_is_idempotent(ledger: LedgerRepository) -> None:
    orders = [
        order("1001"),
        order("1002", role=AdvertisementRole.MAKER),
        order("1003", status=OrderStatus.CANCELLED),
        order("1004", status=OrderStatus.TRADING),
    ]
    first = ledger.store_orders(orders, by="Test Operator", now=T0)
    assert (first.created, first.pending, first.not_posted) == (3, 1, 2)
    again = ledger.store_orders(orders, by="Test Operator", now=NOW)
    assert (again.created, again.unchanged, again.conflicts) == (0, 3, [])
    changed = ledger.store_orders([order("1001", fiat_total="380001")], by="Test Operator", now=NOW)
    assert changed.conflicts == ["1001"]
    assert ledger.entry_count() == 1


def test_statements_are_idempotent_encrypted_and_purged(
    ledger: LedgerRepository,
    migrated: Database,  # noqa: F811
) -> None:
    source = config().source("mtn-momo")
    parsed = parse_statement(MTN_CSV, source)
    first = ledger.import_statement(source, parsed, by="Test Operator", now=T0)
    assert (first.created, first.duplicates, first.already_imported) == (2, 0, False)
    assert ledger.import_statement(source, parsed, by="Test Operator", now=T0).already_imported
    # An overlapping export: the known row is recognised, only the new one is stored.
    overlap = MTN_CSV + b"2026-12-21 09:00:00,TX3,-1000,0,SUCCESSFUL,x,\n"
    second = ledger.import_statement(
        source, parse_statement(overlap, source), by="Test Operator", now=T0
    )
    assert (second.created, second.duplicates) == (1, 2)

    with migrated.transaction() as session:
        raw = b"".join(
            bytes(v)
            for v in session.execute(
                text("SELECT counterparty_enc FROM source_record_personal")
            ).scalars()
            if v is not None
        )
        details = json.dumps(
            list(session.execute(text("SELECT details FROM source_records")).scalars())
        )
    assert b"Jane" not in raw
    assert b"0700000000" not in raw
    assert "Jane" not in details
    line = next(r for r in ledger.source_records() if r.has_personal_data)
    assert ledger.personal_fields(line.public_id) == ("Payment to seller", "Jane Example")

    without_key = LedgerRepository(migrated)
    with pytest.raises(LedgerStoreError, match="LEDGER_ENCRYPTION_KEYS"):
        without_key.import_statement(
            source,
            parse_statement(overlap + b"2026-12-22 09:00:00,TX4,-5,0,SUCCESSFUL,y,\n", source),
            by="Test Operator",
            now=T0,
        )
    assert ledger.purge_personal(T0 + timedelta(seconds=1)) == 3
    assert ledger.personal_fields(line.public_id) == (None, None)


def _books(ledger: LedgerRepository) -> None:
    ledger.post(load_entry_file(EXAMPLE_OPENING).entry, by="Test Operator", now=T0)
    ledger.store_orders(
        [
            order("1001", quantity="100", fiat_total="380000"),
            order(
                "1002",
                side=OrderSide.SELL,
                quantity="50",
                fiat_total="192500",
                at=T0 + timedelta(hours=1),
                rail="airtelmoney",
            ),
        ],
        by="Test Operator",
        now=T0,
    )
    for key, content in (("mtn-momo", MTN_CSV), ("airtel-money", AIRTEL_CSV)):
        source = config().source(key)
        ledger.import_statement(
            source, parse_statement(content, source), by="Test Operator", now=T0
        )


def test_reconcile_explain_and_report(ledger: LedgerRepository) -> None:
    _books(ledger)
    before = ledger.report(RULES)
    assert before.unrecorded_matches == 2
    outcome = ledger.reconcile(RULES, by="Test Operator", now=NOW)
    assert (outcome.new_matches, outcome.open_items) == (2, 1)
    assert ledger.reconcile(RULES, by="Test Operator", now=NOW).new_matches == 0

    report = ledger.report(RULES)
    assert len(report.matches) == 2
    [open_item] = report.open_items
    assert open_item.kind is ExceptionKind.STATEMENT_LINE_WITHOUT_ORDER
    # Clearing holds exactly what is unreconciled: the 50,000 top-up.
    assert report.clearing == {"UGX": D(-50000)}

    with pytest.raises(LedgerStoreError, match="matched"):
        ledger.explain(report.matches[0].line.public_id, note="x", by="Test Operator", now=NOW)
    reclass = ledger.explain(
        open_item.record.public_id,
        note="Own top-up",
        by="Test Operator",
        now=NOW,
        reclassify_to="equity:owner:ugx",
    )
    assert reclass is not None
    after = ledger.report(RULES)
    assert after.open_items == []
    assert after.clearing == {"UGX": D(0)}
    assert [x.note for x in after.explained] == ["Own top-up"]
    assert all(v == 0 for v in ledger.trial_balance().values())


def test_cycles_realise_only_when_closed(ledger: LedgerRepository) -> None:
    _books(ledger)
    ledger.create_cycle(
        "c1",
        description="half sold",
        entry_keys=["binance:order:1001", "binance:order:1002"],
        by="Test Operator",
        now=NOW,
    )
    [(key, _, _, result)] = ledger.cycles()
    assert key == "c1"
    assert result.residual == {"USDT": D(50)}
    assert result.realised == {}
    with pytest.raises(LedgerStoreError, match="already in a cycle"):
        ledger.create_cycle(
            "c2", description="x", entry_keys=["binance:order:1001"], by="Test Operator", now=NOW
        )


def test_the_api_reads_the_books_without_personal_data(
    ledger: LedgerRepository,
    test_database_url: str,  # noqa: F811
) -> None:
    _books(ledger)
    ledger.reconcile(RULES, by="Test Operator", now=NOW)
    settings = make_settings(database_url=test_database_url, ledger_config_file=str(EXAMPLE_CONFIG))
    with client_for(settings) as c:
        trial = c.get("/api/v1/ledger/trial-balance").json()["data"]
        assert trial["balanced"] is True
        assert {x["currency"] for x in trial["currencies"]} == {"UGX", "USDT"}
        entries = c.get("/api/v1/ledger/entries?limit=2").json()["data"]
        assert entries["total"] == 6
        assert len(entries["entries"]) == 2
        mtn = c.get("/api/v1/ledger/entries?account=assets:mtn:ugx").json()["data"]
        assert {e["source"] for e in mtn["entries"]} == {"OPENING", "STATEMENT_LINE"}
        rec = c.get("/api/v1/reconciliation")
        assert rec.status_code == 200
        body = rec.text
        assert "Jane" not in body
        assert "0700000000" not in body
        assert rec.json()["data"]["matched"] == 2
        portfolio = c.get("/api/v1/portfolio").json()
        # Mock ingestion is off: no fresh price, so USDT is not valued and capital is incomplete.
        assert portfolio["data"]["capital"] is None
        assert portfolio["data"]["valuations"][0]["state"] == "UNKNOWN"
        assert c.get("/api/v1/ledger/cycles").json()["data"] == []
        assert c.get("/api/v1/ledger/entries?account=../etc").status_code == 422


def test_the_cli_runs_the_whole_path(
    migrated: Database,  # noqa: F811
    test_database_url: str,  # noqa: F811
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    clean(migrated)
    settings = make_settings(database_url=test_database_url, ledger_encryption_keys=KEY)
    statement = tmp_path / "mtn.csv"
    statement.write_bytes(MTN_CSV)

    def run(*argv: str) -> int:
        return ledger_cli.run(ledger_cli.build_parser().parse_args(list(argv)), settings)

    cfg = str(EXAMPLE_CONFIG)
    assert run("accounts", "import", cfg, "--by", "Test Operator") == 0
    assert run("entries", "post", str(EXAMPLE_OPENING), "--by", "Test Operator") == 0
    assert (
        run(
            "statement",
            "import",
            str(statement),
            "--source",
            "mtn-momo",
            "--config",
            cfg,
            "--by",
            "Test Operator",
        )
        == 0
    )
    assert (
        run(
            "statement",
            "import",
            str(statement),
            "--source",
            "mtn-momo",
            "--config",
            cfg,
            "--by",
            "Test Operator",
        )
        == 0
    )
    assert run("reconcile", "--config", cfg, "--by", "Test Operator") == 0
    assert run("report", "--config", cfg) == 0
    assert run("trial-balance") == 0
    assert run("accounts", "list") == 0
    assert run("binance", "check-key") == 1  # BINANCE_ACCOUNT_HISTORY_ENABLED is off
    assert run("purge-personal") == 0
    out = capsys.readouterr()
    assert "imported before" in out.out
    assert "UGX: 0" in out.out
    assert "OPEN STATEMENT_LINE_WITHOUT_ORDER" in out.out
    assert "Jane" not in out.out
    assert "BINANCE_ACCOUNT_HISTORY_ENABLED" in out.err
    # Neither the personal fields nor the encryption key reach any log record or output.
    logged = caplog.text + "".join(str(r.__dict__) for r in caplog.records)
    for value in ("Jane", "Payment to seller", "0700000000", KEY):
        assert value not in logged
        assert value not in out.out + out.err
    clean(migrated)
