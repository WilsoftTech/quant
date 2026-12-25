"""Ledger configuration (TOML) and statement files (CSV) for the operator CLI (Phase 07).

``ledger.toml`` holds the chart of accounts (``[[account]]``), the reconciliation rules
(``[reconciliation]``) and one mapping per statement export (``[[statement_source]]``). Journal
entry files (opening balances, manual entries) hold ``[[entry]]`` tables.

Statement formats of MTN MoMo, Airtel Money and the banks are **UNKNOWN** (no sample has been
provided). A mapping therefore names the columns of the operator's own export; the parser is strict:
a missing column, an unreadable date or amount, or a currency other than the account's fails the
whole file. Error messages give the row number and column, never the value (it may be personal).
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
import tomllib
from collections import Counter
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Final, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.domain.costs import CostModel, content_hash
from app.domain.ledger import ACCOUNT_CODE_PATTERN, Account, Chart, JournalEntry
from app.domain.ledger_sources import StatementLine
from app.domain.reconciliation import ReconciliationRules

MAX_STATEMENT_BYTES: Final = 20 * 1024 * 1024
MAX_STATEMENT_ROWS: Final = 100_000
_NUMBER: Final = re.compile(r"^[+-]?\d+(\.\d+)?$")


class LedgerFileError(ValueError):
    """The file is missing, unreadable or invalid. The message never contains row values."""


def _tuples(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _tuples(item) for key, item in value.items()}
    if isinstance(value, list):
        return tuple(_tuples(item) for item in value)
    return value


class Columns(CostModel):
    """Column names in the export's header row."""

    occurred_at: str = Field(min_length=1)
    #: ``strptime`` format of ``occurred_at``. Without ``%H`` the line has a date only.
    occurred_at_format: str = Field(min_length=2)
    #: Signed amount (money in positive) ...
    amount: str | None = None
    #: ... or two unsigned columns.
    credit: str | None = None
    debit: str | None = None
    fee: str | None = None
    transaction_id: str | None = None
    currency: str | None = None
    status: str | None = None
    #: Personal, stored encrypted.
    memo: str | None = None
    counterparty: str | None = None

    @model_validator(mode="after")
    def _amount_columns(self) -> Columns:
        single = self.amount is not None
        split = self.credit is not None or self.debit is not None
        if single is split or (split and (self.credit is None or self.debit is None)):
            raise ValueError("map either amount, or both credit and debit")
        return self


class StatementSource(CostModel):
    key: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,79}$")
    description: str = Field(min_length=1, max_length=200)
    account: str = Field(pattern=ACCOUNT_CODE_PATTERN)
    fee_account: str | None = Field(default=None, pattern=ACCOUNT_CODE_PATTERN)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    timezone: str = "Africa/Kampala"
    delimiter: str = Field(default=",", min_length=1, max_length=1)
    encoding: Literal["utf-8", "utf-8-sig", "latin-1", "cp1252"] = "utf-8-sig"
    #: Lines before the header row (titles, account details).
    skip_lines: int = Field(default=0, ge=0, le=50)
    thousands_separator: Literal["", ",", " ", "'"] = ","
    #: Statuses of rows that moved money. Other rows are skipped and counted. Empty: every row.
    accepted_statuses: tuple[str, ...] = ()
    columns: Columns

    @field_validator("timezone")
    @classmethod
    def _zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown time zone {value!r}") from exc
        return value

    @model_validator(mode="after")
    def _status(self) -> StatementSource:
        if self.accepted_statuses and self.columns.status is None:
            raise ValueError("accepted_statuses needs a status column")
        return self

    @property
    def sha256(self) -> str:
        return content_hash(self)


class LedgerConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    account: tuple[Account, ...] = ()
    reconciliation: ReconciliationRules = ReconciliationRules()
    statement_source: tuple[StatementSource, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> LedgerConfig:
        keys = [s.key for s in self.statement_source]
        if len(set(keys)) != len(keys):
            raise ValueError("statement_source keys must be unique")
        return self

    def chart(self) -> Chart:
        return Chart(accounts=self.account)

    def source(self, key: str) -> StatementSource:
        for source in self.statement_source:
            if source.key == key:
                return source
        raise LedgerFileError(f"no statement_source {key!r} in the configuration")


class EntryFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    entry: tuple[JournalEntry, ...] = Field(min_length=1)


def _problems(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}" for error in exc.errors()
    )


def _toml(content: bytes) -> dict[str, Any]:
    try:
        return tomllib.loads(content.decode("utf-8"), parse_float=Decimal)
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise LedgerFileError(f"not valid UTF-8 TOML: {exc}") from exc


def _read(path: str | Path) -> bytes:
    file = Path(path)
    try:
        return file.read_bytes()
    except OSError as exc:
        raise LedgerFileError(f"cannot read {file.name!r}: {exc.strerror}") from exc


def parse_ledger_config(content: bytes) -> LedgerConfig:
    raw = _toml(content)
    try:
        config = LedgerConfig.model_validate(_tuples(raw))
        if config.account:
            config.chart()
    except ValidationError as exc:
        raise LedgerFileError(f"invalid ledger configuration: {_problems(exc)}") from exc
    return config


def load_ledger_config(path: str | Path) -> LedgerConfig:
    return parse_ledger_config(_read(path))


def parse_entry_file(content: bytes) -> EntryFile:
    try:
        return EntryFile.model_validate(_tuples(_toml(content)))
    except ValidationError as exc:
        raise LedgerFileError(f"invalid entry file: {_problems(exc)}") from exc


def load_entry_file(path: str | Path) -> EntryFile:
    return parse_entry_file(_read(path))


# ----------------------------------------------------------------------------------------
# Statements
# ----------------------------------------------------------------------------------------


class ParsedStatement(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    file_sha256: str
    rows: int
    skipped_by_status: int
    lines: tuple[StatementLine, ...]


def _amount(text: str, source: StatementSource, where: str) -> Decimal | None:
    value = text.strip()
    if not value:
        return None
    if source.thousands_separator:
        value = value.replace(source.thousands_separator, "")
    negative = value.startswith("(") and value.endswith(")")
    if negative:
        value = value[1:-1]
    if not _NUMBER.fullmatch(value):
        raise LedgerFileError(f"{where}: not a plain decimal number")
    try:
        number = Decimal(value)
    except InvalidOperation as exc:  # pragma: no cover - guarded by the pattern
        raise LedgerFileError(f"{where}: not a decimal number") from exc
    return number.copy_negate() if negative else number


def parse_statement(content: bytes, source: StatementSource) -> ParsedStatement:
    if len(content) > MAX_STATEMENT_BYTES:
        raise LedgerFileError("the statement file is larger than 20 MiB")
    try:
        text = content.decode(source.encoding)
    except UnicodeDecodeError as exc:
        raise LedgerFileError(f"the file is not {source.encoding}") from exc
    body = io.StringIO(text)
    for _ in range(source.skip_lines):
        body.readline()
    reader = csv.DictReader(body, delimiter=source.delimiter)
    columns = source.columns
    wanted = [
        name
        for name in (
            columns.occurred_at,
            columns.amount,
            columns.credit,
            columns.debit,
            columns.fee,
            columns.transaction_id,
            columns.currency,
            columns.status,
            columns.memo,
            columns.counterparty,
        )
        if name is not None
    ]
    header = [name.strip() for name in reader.fieldnames or []]
    missing = [name for name in wanted if name not in header]
    if missing:
        raise LedgerFileError(f"columns missing from the header: {', '.join(missing)}")
    reader.fieldnames = header
    zone = ZoneInfo(source.timezone)
    has_time = "%H" in columns.occurred_at_format or "%I" in columns.occurred_at_format
    accepted = {s.strip().upper() for s in source.accepted_statuses}

    rows = 0
    skipped = 0
    lines: list[StatementLine] = []
    seen: Counter[tuple[str, str, str]] = Counter()
    for number, row in enumerate(reader, start=source.skip_lines + 2):
        if all(not (value or "").strip() for value in row.values() if isinstance(value, str)):
            continue
        rows += 1
        if rows > MAX_STATEMENT_ROWS:
            raise LedgerFileError(f"more than {MAX_STATEMENT_ROWS} rows")

        def cell(name: str | None, row: dict[str | Any, str | Any] = row) -> str:
            if name is None:
                return ""
            value = row.get(name)
            return value.strip() if isinstance(value, str) else ""

        if accepted and cell(columns.status).upper() not in accepted:
            skipped += 1
            continue
        where = f"row {number}"
        try:
            # Statements carry local times: the source's time zone is attached right below.
            parsed = datetime.strptime(  # noqa: DTZ007
                cell(columns.occurred_at), columns.occurred_at_format
            )
        except ValueError as exc:
            raise LedgerFileError(f"{where}, {columns.occurred_at}: unreadable date") from exc
        occurred = parsed.replace(tzinfo=zone) if parsed.tzinfo is None else parsed
        if columns.currency is not None and cell(columns.currency).upper() != source.currency:
            raise LedgerFileError(f"{where}, {columns.currency}: not {source.currency}")
        if columns.amount is not None:
            amount = _amount(cell(columns.amount), source, f"{where}, {columns.amount}")
        else:
            credit = _amount(cell(columns.credit), source, f"{where}, {columns.credit}")
            debit = _amount(cell(columns.debit), source, f"{where}, {columns.debit}")
            if (credit or 0) and (debit or 0):
                raise LedgerFileError(f"{where}: both credit and debit are set")
            amount = credit if credit else (debit.copy_abs().copy_negate() if debit else None)
        if amount is None or amount == 0:
            raise LedgerFileError(f"{where}: no amount")
        fee = _amount(cell(columns.fee), source, f"{where}, {columns.fee}") or Decimal(0)
        transaction_id = cell(columns.transaction_id) or None
        identity = (occurred.isoformat(), f"{amount:f}", f"{fee.copy_abs():f}")
        seen[identity] += 1
        try:
            lines.append(
                StatementLine(
                    source_key=source.key,
                    account=source.account,
                    currency=source.currency,
                    occurred_at=occurred,
                    has_time=has_time,
                    amount=amount,
                    fee=fee.copy_abs(),
                    transaction_id=transaction_id,
                    memo=cell(columns.memo) or None,
                    counterparty=cell(columns.counterparty) or None,
                    occurrence=1 if transaction_id else seen[identity],
                )
            )
        except ValidationError as exc:
            fields = ", ".join(str(e["loc"][0]) for e in exc.errors() if e["loc"])
            raise LedgerFileError(f"{where}: invalid {fields}") from exc
    keys = [line.key for line in lines]
    if len(set(keys)) != len(keys):
        raise LedgerFileError("two rows share a transaction id")
    return ParsedStatement(
        file_sha256=hashlib.sha256(content).hexdigest(),
        rows=rows,
        skipped_by_status=skipped,
        lines=tuple(lines),
    )


def load_statement(path: str | Path, source: StatementSource) -> ParsedStatement:
    return parse_statement(_read(path), source)
