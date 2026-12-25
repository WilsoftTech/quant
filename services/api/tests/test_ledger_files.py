"""Phase 07: ledger files, statement parsing, field encryption and settings (no database)."""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.core.protection import FieldProtectionError, FieldProtector, generate_key, parse_keys
from app.domain.ledger import EntrySource, trial_balance
from app.services.ledger.files import (
    Columns,
    LedgerFileError,
    StatementSource,
    load_entry_file,
    parse_ledger_config,
    parse_statement,
)
from tests.conftest import make_settings
from tests.ledger_helpers import EXAMPLE_OPENING, config

D = Decimal

MTN = config().source("mtn-momo")
# Fictitious rows. Names and numbers are invented.
MTN_CSV = (
    b"Date,Transaction ID,Amount,Fee,Status,Description,From/To\n"
    b'2026-12-20 12:30:00,TX1,"-380,000",500,SUCCESSFUL,Payment to seller,Jane Example\n'
    b"2026-12-20 13:00:00,TX2,192500,0,SUCCESSFUL,Payment received,0700000000\n"
    b"2026-12-20 13:05:00,TX3,1000,0,FAILED,Reversed,\n"
)


def test_the_example_configuration_and_opening_file_are_valid() -> None:
    c = config()
    assert {s.key for s in c.statement_source} == {"mtn-momo", "airtel-money", "bank"}
    assert c.reconciliation.window_minutes == 120
    opening = load_entry_file(EXAMPLE_OPENING).entry
    assert opening[0].source is EntrySource.OPENING
    assert all(v == 0 for v in trial_balance(opening).values())


def test_a_statement_parses_signed_amounts_fees_and_statuses() -> None:
    parsed = parse_statement(MTN_CSV, MTN)
    assert (parsed.rows, parsed.skipped_by_status, len(parsed.lines)) == (3, 1, 2)
    first, second = parsed.lines
    assert (first.amount, first.fee, first.transaction_id) == (D(-380000), D(500), "TX1")
    assert first.occurred_at.utcoffset() is not None
    assert first.occurred_at.hour == 12  # local time, Africa/Kampala attached
    assert first.memo == "Payment to seller"
    assert second.amount == D(192500)
    assert len(parsed.file_sha256) == 64


def test_credit_and_debit_columns_and_date_only_lines() -> None:
    bank = config().source("bank")
    content = (
        b"Value Date,Money In,Money Out,Narrative\n"
        b"20-12-2026,,50000,Withdrawal\n"
        b"20-12-2026,250000,,Deposit\n"
        b"20-12-2026,,50000,Withdrawal\n"
    )
    lines = parse_statement(content, bank).lines
    assert [line.amount for line in lines] == [D(-50000), D(250000), D(-50000)]
    assert not lines[0].has_time
    # Identical rows without a transaction id stay distinct (occurrence) ...
    assert lines[0].key != lines[2].key
    # ... and the same rows in another export get the same keys (overlap is not double counted).
    again = parse_statement(content.replace(b"Withdrawal\n2", b"Withdrawal \n2"), bank).lines
    assert [line.key for line in again] == [line.key for line in lines]


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"Date,Amount\n2026-12-20 12:00:00,5\n", "columns missing"),
        (MTN_CSV.replace(b"2026-12-20 13:00:00", b"20/12/2026"), "row 3, Date: unreadable date"),
        (MTN_CSV.replace(b"192500", b"1925O0"), "row 3, Amount: not a plain decimal number"),
        (MTN_CSV.replace(b"192500", b"0"), "row 3: no amount"),
        (MTN_CSV.replace(b"TX2", b"TX1"), "share a transaction id"),
    ],
)
def test_bad_rows_fail_the_whole_file_without_echoing_values(content: bytes, message: str) -> None:
    with pytest.raises(LedgerFileError) as caught:
        parse_statement(content, MTN)
    assert message in str(caught.value)
    assert "Jane" not in str(caught.value)
    assert "0700000000" not in str(caught.value)


def test_mapping_rules() -> None:
    with pytest.raises(ValidationError, match="either amount"):
        Columns(occurred_at="d", occurred_at_format="%Y", amount="a", credit="c", debit="d")
    with pytest.raises(ValidationError, match="either amount"):
        Columns(occurred_at="d", occurred_at_format="%Y", credit="c")
    with pytest.raises(ValidationError, match="status column"):
        StatementSource.model_validate(
            {**MTN.model_dump(), "columns": {**MTN.columns.model_dump(), "status": None}}
        )
    with pytest.raises(LedgerFileError, match="unique"):
        parse_ledger_config(
            b'[[statement_source]]\nkey="a1"\ndescription="x"\naccount="assets:a:ugx"\n'
            b'currency="UGX"\n[statement_source.columns]\noccurred_at="d"\n'
            b'occurred_at_format="%Y"\namount="a"\n'
            b'[[statement_source]]\nkey="a1"\ndescription="x"\naccount="assets:a:ugx"\n'
            b'currency="UGX"\n[statement_source.columns]\noccurred_at="d"\n'
            b'occurred_at_format="%Y"\namount="a"\n'
        )


def test_field_encryption_round_trip_and_rotation() -> None:
    old, new = generate_key(), generate_key()
    token = FieldProtector(old).encrypt("Jane Example")
    assert token is not None
    assert b"Jane" not in token
    assert FieldProtector(f"{new},{old}").decrypt(token) == "Jane Example"
    with pytest.raises(FieldProtectionError):
        FieldProtector(new).decrypt(token)
    assert FieldProtector(new).encrypt("  ") is None


@pytest.mark.parametrize("value", ["", "not-a-key", "{k},{k}"])
def test_invalid_keys_are_refused(value: str) -> None:
    key = generate_key()
    with pytest.raises(FieldProtectionError) as caught:
        parse_keys(value.format(k=key))
    assert key not in str(caught.value)


def test_settings_fail_closed() -> None:
    with pytest.raises(ValidationError, match="BINANCE_API_KEY"):
        make_settings(binance_account_history_enabled=True)
    with pytest.raises(ValidationError, match="LEDGER_ENCRYPTION_KEYS"):
        make_settings(ledger_encryption_keys="not-a-key")
    ok = make_settings(
        binance_account_history_enabled=True,
        binance_api_key="k" * 64,
        binance_api_secret="s" * 64,
        ledger_encryption_keys=generate_key(),
    )
    assert ok.binance_recv_window_ms == 5000
    assert "k" * 64 not in repr(ok)
    with pytest.raises(ValidationError):
        make_settings(binance_recv_window_ms=60_001)
