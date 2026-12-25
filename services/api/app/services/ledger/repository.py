"""Storage of the ledger, its sources and reconciliation (Phase 07, migration 0007).

Writes come from the operator CLI only, never from the API. They are serialized by an advisory
lock and idempotent: an entry, a source record or a statement file that is already stored creates
nothing new, and one stored with different content is refused, never overwritten.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Final

from sqlalchemy import CursorResult, delete, func, select, text
from sqlalchemy.orm import Session, selectinload

from app.core.protection import FieldProtector
from app.database.models import (
    JournalEntryRecord,
    LedgerAccount,
    PostingRecord,
    ReconciliationExplanation,
    ReconciliationMatch,
    SourceRecord,
    SourceRecordPersonal,
    StatementImport,
    TradeCycleEntry,
    TradeCycleRecord,
)
from app.database.session import Database
from app.domain.costs import content_hash
from app.domain.ledger import (
    Account,
    AccountRole,
    AccountType,
    Chart,
    CycleResult,
    EntrySource,
    JournalEntry,
    LedgerError,
    Posting,
    check_entry,
    cycle_result,
    reversal,
    role_account,
)
from app.domain.ledger_sources import (
    C2COrder,
    NotPostedReason,
    OrderSide,
    SourceKind,
    line_entry,
    order_entry,
    reclassification,
)
from app.domain.reconciliation import (
    ExceptionKind,
    LineItem,
    Match,
    OrderItem,
    Reconciliation,
    ReconciliationRules,
    reconcile,
)
from app.services.ledger.files import ParsedStatement, StatementSource

#: Serializes ledger writes ("WQL0").
_LEDGER_LOCK: Final = 0x57514C30
RETENTION_BATCH_SIZE: Final = 1000


class LedgerStoreError(ValueError):
    """The change is not allowed. The message is safe to show the operator."""


def _rowcount(result: object) -> int:
    return result.rowcount if isinstance(result, CursorResult) else 0


def _account(row: LedgerAccount) -> Account:
    return Account(
        code=row.code,
        name=row.name,
        type=AccountType(row.account_type),
        currency=row.currency,
        role=AccountRole(row.role),
        rails=tuple(row.rails),
    )


def _entry(
    row: JournalEntryRecord, codes: dict[int, str], reversed_keys: dict[int, str]
) -> JournalEntry:
    return JournalEntry(
        key=row.entry_key,
        occurred_at=row.occurred_at,
        description=row.description,
        source=EntrySource(row.source),
        reverses=reversed_keys.get(row.reverses_id) if row.reverses_id else None,
        postings=tuple(
            Posting(account=codes[p.account_id], currency=p.currency, amount=p.amount.normalize())
            for p in row.postings
        ),
    )


@dataclass(frozen=True, slots=True)
class StoredEntry:
    public_id: str
    entry: JournalEntry
    recorded_at: datetime
    created_by: str
    reversed_by: str | None
    cycle_key: str | None


@dataclass(frozen=True, slots=True)
class PostResult:
    key: str
    created: bool


@dataclass(slots=True)
class OrderImport:
    created: int = 0
    unchanged: int = 0
    #: Stored before with other content: refused and reported, never overwritten.
    conflicts: list[str] = field(default_factory=list)
    #: Not final yet (PENDING, TRADING, ...): not stored, fetched again on a later sync.
    pending: int = 0
    not_posted: int = 0


@dataclass(frozen=True, slots=True)
class StatementImportResult:
    public_id: str
    already_imported: bool
    rows: int
    skipped_by_status: int
    created: int
    duplicates: int


@dataclass(frozen=True, slots=True)
class StoredRecord:
    public_id: str
    kind: SourceKind
    key: str
    occurred_at: datetime
    has_time: bool
    account: str | None
    currency: str
    amount: Decimal
    side: OrderSide | None
    status: str | None
    payment_method: str | None
    not_posted_reason: NotPostedReason | None
    entry_key: str | None
    details: dict[str, object]
    has_personal_data: bool


@dataclass(frozen=True, slots=True)
class MatchView:
    order: StoredRecord
    line: StoredRecord
    delta_seconds: int
    matched_at: datetime


@dataclass(frozen=True, slots=True)
class ExplanationView:
    record: StoredRecord
    note: str
    reclass_entry_key: str | None
    explained_at: datetime
    explained_by: str


@dataclass(frozen=True, slots=True)
class OpenView:
    record: StoredRecord
    kind: ExceptionKind
    detail: str | None


@dataclass(frozen=True, slots=True)
class ReconciliationReport:
    matches: list[MatchView]
    open_items: list[OpenView]
    #: Matches the rules find that are not stored yet (``reconcile`` stores them).
    unrecorded_matches: int
    explained: list[ExplanationView]
    #: Balance of the clearing account per fiat currency: what reconciliation has not settled.
    clearing: dict[str, Decimal]
    orders: int
    lines: int


@dataclass(frozen=True, slots=True)
class ReconcileOutcome:
    new_matches: int
    open_items: int


@dataclass(frozen=True, slots=True)
class AccountBalance:
    account: Account
    #: Net of postings, debits positive.
    net: Decimal
    postings: int


@dataclass(frozen=True, slots=True)
class _State:
    records: list[StoredRecord]
    ids: dict[str, int]
    by_id: dict[int, StoredRecord]
    matches: list[ReconciliationMatch]
    explanations: list[ReconciliationExplanation]
    accounts: dict[str, Account]

    def run(self, rules: ReconciliationRules) -> Reconciliation:
        """Matching over every unexplained record, given the stored matches."""

        keys = {v: k for k, v in self.ids.items()}
        explained = {keys[x.record_id] for x in self.explanations}
        stored = [
            Match(keys[m.order_record_id], keys[m.line_record_id], m.delta_seconds)
            for m in self.matches
        ]
        orders, lines = _items(self.records)
        return reconcile(
            [o for o in orders if o.key not in explained],
            [line for line in lines if line.key not in explained],
            self.accounts,
            rules,
            already_matched=stored,
        )


def _items(records: Sequence[StoredRecord]) -> tuple[list[OrderItem], list[LineItem]]:
    orders = [
        OrderItem(
            key=r.key,
            side=r.side,
            currency=r.currency,
            amount=r.amount,
            at=r.occurred_at,
            payment_method=r.payment_method,
            not_posted=r.not_posted_reason,
        )
        for r in records
        if r.kind is SourceKind.BINANCE_ORDER and r.side is not None
    ]
    lines = [
        LineItem(
            key=r.key,
            account=r.account or "",
            currency=r.currency,
            amount=r.amount,
            at=r.occurred_at,
            has_time=r.has_time,
        )
        for r in records
        if r.kind is SourceKind.STATEMENT_LINE
    ]
    return orders, lines


class LedgerRepository:
    def __init__(self, db: Database, protector: FieldProtector | None = None) -> None:
        self._db = db
        self._protector = protector

    @staticmethod
    def _lock(session: Session) -> None:
        session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _LEDGER_LOCK})

    # --- accounts ---------------------------------------------------------------------------
    def import_chart(self, chart: Chart, *, by: str, now: datetime) -> tuple[int, int]:
        """Store new accounts. (created, unchanged); a changed account is refused."""

        if not by.strip():
            raise LedgerStoreError("name who imports the chart")
        created = unchanged = 0
        with self._db.transaction() as session:
            self._lock(session)
            existing = {row.code: row for row in session.execute(select(LedgerAccount)).scalars()}
            merged = [_account(row) for row in existing.values()]
            for account in chart.accounts:
                row = existing.get(account.code)
                if row is not None:
                    if row.content_sha256 != content_hash(account):
                        raise LedgerStoreError(
                            f"account {account.code} exists with other content: accounts are "
                            "immutable, add a new code instead"
                        )
                    unchanged += 1
                    continue
                merged.append(account)
                session.add(
                    LedgerAccount(
                        code=account.code,
                        name=account.name,
                        account_type=account.type.value,
                        currency=account.currency,
                        role=account.role.value,
                        rails=list(account.rails),
                        content_sha256=content_hash(account),
                        created_at=now,
                        created_by=by.strip(),
                    )
                )
                created += 1
            try:
                Chart(accounts=tuple(merged))
            except ValueError as exc:
                raise LedgerStoreError(f"the chart would become invalid: {exc}") from exc
        return created, unchanged

    def accounts(self) -> list[Account]:
        with self._db.transaction() as session:
            rows = session.execute(select(LedgerAccount).order_by(LedgerAccount.code)).scalars()
            return [_account(row) for row in rows]

    @staticmethod
    def _account_rows(session: Session) -> dict[str, LedgerAccount]:
        return {row.code: row for row in session.execute(select(LedgerAccount)).scalars()}

    # --- entries ----------------------------------------------------------------------------
    def _post(
        self,
        session: Session,
        entry: JournalEntry,
        accounts: dict[str, LedgerAccount],
        *,
        by: str,
        now: datetime,
    ) -> tuple[JournalEntryRecord, bool]:
        check_entry(entry, {code: _account(row) for code, row in accounts.items()})
        digest = entry.sha256
        found = session.execute(
            select(JournalEntryRecord).where(JournalEntryRecord.entry_key == entry.key)
        ).scalar_one_or_none()
        if found is not None:
            if found.content_sha256 != digest:
                raise LedgerStoreError(
                    f"entry {entry.key} exists with other content: entries are immutable, "
                    "reverse it and post a new one"
                )
            return found, False
        reverses_id: int | None = None
        if entry.reverses is not None:
            target = session.execute(
                select(JournalEntryRecord).where(JournalEntryRecord.entry_key == entry.reverses)
            ).scalar_one_or_none()
            if target is None:
                raise LedgerStoreError(f"no entry {entry.reverses} to reverse")
            reverses_id = target.id
        row = JournalEntryRecord(
            public_id=str(uuid.uuid4()),
            entry_key=entry.key,
            content_sha256=digest,
            source=entry.source.value,
            occurred_at=entry.occurred_at,
            recorded_at=now,
            description=entry.description,
            reverses_id=reverses_id,
            created_by=by,
        )
        session.add(row)
        session.flush()
        session.add_all(
            PostingRecord(
                entry_id=row.id,
                line=line,
                account_id=accounts[p.account].id,
                currency=p.currency,
                amount=p.amount,
            )
            for line, p in enumerate(entry.postings, start=1)
        )
        session.flush()
        return row, True

    def post(self, entries: Sequence[JournalEntry], *, by: str, now: datetime) -> list[PostResult]:
        """Post entries in one transaction (all or nothing). Re-posting is a no-op."""

        if not by.strip():
            raise LedgerStoreError("name who posts the entries")
        results: list[PostResult] = []
        with self._db.transaction() as session:
            self._lock(session)
            accounts = self._account_rows(session)
            for entry in entries:
                if entry.source in (
                    EntrySource.BINANCE_ORDER,
                    EntrySource.STATEMENT_LINE,
                    EntrySource.RECLASSIFICATION,
                ):
                    raise LedgerStoreError(f"{entry.source} entries come from their sources only")
                try:
                    _, created = self._post(session, entry, accounts, by=by.strip(), now=now)
                except LedgerError as exc:
                    raise LedgerStoreError(f"{entry.key}: {exc}") from exc
                results.append(PostResult(entry.key, created))
        return results

    def reverse(self, key: str, *, reason: str, by: str, now: datetime) -> PostResult:
        if not reason.strip() or not by.strip():
            raise LedgerStoreError("give a reason and who reverses the entry")
        original = self.entry(key)
        if original is None:
            raise LedgerStoreError(f"no entry {key}")
        if original.reversed_by is not None:
            raise LedgerStoreError(f"{key} is already reversed by {original.reversed_by}")
        try:
            entry = reversal(
                original.entry, key=f"reversal:{key}"[:160], at=now, reason=reason.strip()
            )
        except LedgerError as exc:
            raise LedgerStoreError(str(exc)) from exc
        with self._db.transaction() as session:
            self._lock(session)
            _, created = self._post(session, entry, self._account_rows(session), by=by, now=now)
        return PostResult(entry.key, created)

    def _load_entries(self, session: Session, statement: object) -> list[StoredEntry]:
        return list(self._entry_map(session, statement).values())

    def _entry_map(self, session: Session, statement: object) -> dict[int, StoredEntry]:
        """Entries by database id, in the statement's order."""

        rows = list(session.execute(statement).scalars())  # type: ignore[call-overload]
        if not rows:
            return {}
        codes = {row.id: row.code for row in session.execute(select(LedgerAccount)).scalars()}
        ids = [row.id for row in rows]
        targets = [row.reverses_id for row in rows if row.reverses_id is not None]
        keys = dict(
            session.execute(
                select(JournalEntryRecord.id, JournalEntryRecord.entry_key).where(
                    JournalEntryRecord.id.in_(targets)
                )
            ).all()
        )
        reversed_by = dict(
            session.execute(
                select(JournalEntryRecord.reverses_id, JournalEntryRecord.entry_key).where(
                    JournalEntryRecord.reverses_id.in_(ids)
                )
            ).all()
        )
        cycles = dict(
            session.execute(
                select(TradeCycleEntry.entry_id, TradeCycleRecord.cycle_key)
                .join(TradeCycleRecord, TradeCycleRecord.id == TradeCycleEntry.cycle_id)
                .where(TradeCycleEntry.entry_id.in_(ids))
            ).all()
        )
        return {
            row.id: StoredEntry(
                public_id=str(row.public_id),
                entry=_entry(row, codes, keys),
                recorded_at=row.recorded_at,
                created_by=row.created_by,
                reversed_by=reversed_by.get(row.id),
                cycle_key=cycles.get(row.id),
            )
            for row in rows
        }

    def entries(self, *, limit: int | None = None, account: str | None = None) -> list[StoredEntry]:
        """Entries newest first (all of them without ``limit``)."""

        statement = select(JournalEntryRecord).options(selectinload(JournalEntryRecord.postings))
        if account is not None:
            statement = statement.where(
                JournalEntryRecord.id.in_(
                    select(PostingRecord.entry_id)
                    .join(LedgerAccount, LedgerAccount.id == PostingRecord.account_id)
                    .where(LedgerAccount.code == account)
                )
            )
        statement = statement.order_by(
            JournalEntryRecord.occurred_at.desc(), JournalEntryRecord.id.desc()
        )
        if limit is not None:
            statement = statement.limit(limit)
        with self._db.transaction() as session:
            return self._load_entries(session, statement)

    def entry_count(self) -> int:
        with self._db.transaction() as session:
            return int(session.execute(select(func.count(JournalEntryRecord.id))).scalar_one())

    def entry(self, key: str) -> StoredEntry | None:
        statement = (
            select(JournalEntryRecord)
            .options(selectinload(JournalEntryRecord.postings))
            .where(JournalEntryRecord.entry_key == key)
        )
        with self._db.transaction() as session:
            found = self._load_entries(session, statement)
        return found[0] if found else None

    def balances(self) -> list[AccountBalance]:
        """Every account with its net balance, computed by the database."""

        statement = (
            select(
                LedgerAccount,
                func.coalesce(func.sum(PostingRecord.amount), 0),
                func.count(PostingRecord.id),
            )
            .outerjoin(PostingRecord, PostingRecord.account_id == LedgerAccount.id)
            .group_by(LedgerAccount.id)
            .order_by(LedgerAccount.code)
        )
        with self._db.transaction() as session:
            return [
                AccountBalance(_account(row), Decimal(net).normalize() + 0, int(count))
                for row, net, count in session.execute(statement).all()
            ]

    def trial_balance(self) -> dict[str, Decimal]:
        statement = select(PostingRecord.currency, func.sum(PostingRecord.amount)).group_by(
            PostingRecord.currency
        )
        with self._db.transaction() as session:
            return {
                currency: Decimal(total).normalize() + 0
                for currency, total in session.execute(statement).all()
            }

    # --- trade cycles -----------------------------------------------------------------------
    def create_cycle(
        self, key: str, *, description: str, entry_keys: Sequence[str], by: str, now: datetime
    ) -> int:
        if not entry_keys:
            raise LedgerStoreError("a cycle groups at least one entry")
        with self._db.transaction() as session:
            self._lock(session)
            if session.execute(
                select(TradeCycleRecord.id).where(TradeCycleRecord.cycle_key == key)
            ).scalar_one_or_none():
                raise LedgerStoreError(f"cycle {key} exists: cycles are immutable")
            rows = {
                row.entry_key: row
                for row in session.execute(
                    select(JournalEntryRecord).where(
                        JournalEntryRecord.entry_key.in_(list(entry_keys))
                    )
                ).scalars()
            }
            missing = [k for k in entry_keys if k not in rows]
            if missing:
                raise LedgerStoreError(f"unknown entries: {', '.join(missing)}")
            cycle = TradeCycleRecord(
                cycle_key=key, description=description, created_at=now, created_by=by
            )
            session.add(cycle)
            session.flush()
            taken = session.execute(
                select(JournalEntryRecord.entry_key)
                .join(TradeCycleEntry, TradeCycleEntry.entry_id == JournalEntryRecord.id)
                .where(TradeCycleEntry.entry_id.in_([r.id for r in rows.values()]))
            ).scalars()
            already = list(taken)
            if already:
                raise LedgerStoreError(f"already in a cycle: {', '.join(already)}")
            session.add_all(
                TradeCycleEntry(cycle_id=cycle.id, entry_id=rows[k].id)
                for k in dict.fromkeys(entry_keys)
            )
        return len(set(entry_keys))

    def cycles(self) -> list[tuple[str, str, datetime, CycleResult]]:
        """(key, description, created_at, result) of every cycle, newest first."""

        with self._db.transaction() as session:
            cycles = list(
                session.execute(
                    select(TradeCycleRecord).order_by(
                        TradeCycleRecord.created_at.desc(), TradeCycleRecord.id.desc()
                    )
                ).scalars()
            )
            members: dict[int, list[int]] = defaultdict(list)
            for cycle_id, entry_id in session.execute(
                select(TradeCycleEntry.cycle_id, TradeCycleEntry.entry_id)
            ).all():
                members[cycle_id].append(entry_id)
            stored = self._entry_map(
                session,
                select(JournalEntryRecord)
                .options(selectinload(JournalEntryRecord.postings))
                .where(JournalEntryRecord.id.in_([i for ids in members.values() for i in ids]))
                .order_by(JournalEntryRecord.occurred_at, JournalEntryRecord.id),
            )
            accounts = {
                row.code: _account(row) for row in session.execute(select(LedgerAccount)).scalars()
            }
        return [
            (
                c.cycle_key,
                c.description,
                c.created_at,
                cycle_result(c.cycle_key, [stored[i].entry for i in members[c.id]], accounts),
            )
            for c in cycles
        ]

    # --- sources: Binance orders ------------------------------------------------------------
    def store_orders(self, orders: Iterable[C2COrder], *, by: str, now: datetime) -> OrderImport:
        """Store final orders and post completed taker orders, in one transaction."""

        result = OrderImport()
        with self._db.transaction() as session:
            self._lock(session)
            rows = self._account_rows(session)
            accounts = {code: _account(row) for code, row in rows.items()}
            for order in orders:
                if not order.is_final:
                    result.pending += 1
                    continue
                digest = content_hash(order)
                found = session.execute(
                    select(SourceRecord.content_sha256).where(SourceRecord.record_key == order.key)
                ).scalar_one_or_none()
                if found is not None:
                    if found == digest:
                        result.unchanged += 1
                    else:
                        result.conflicts.append(order.order_number)
                    continue
                reason = order.not_posted_reason()
                entry_id: int | None = None
                if reason is None:
                    entry = order_entry(order, accounts)
                    assert entry is not None
                    try:
                        row, _ = self._post(session, entry, rows, by=by, now=now)
                    except LedgerError as exc:
                        raise LedgerStoreError(f"order {order.order_number}: {exc}") from exc
                    entry_id = row.id
                else:
                    result.not_posted += 1
                session.add(
                    SourceRecord(
                        public_id=str(uuid.uuid4()),
                        kind=SourceKind.BINANCE_ORDER.value,
                        record_key=order.key,
                        content_sha256=digest,
                        occurred_at=order.created_at,
                        has_time=True,
                        currency=order.fiat,
                        amount=order.fiat_total,
                        side=order.side.value,
                        status=order.status.value,
                        payment_method=order.payment_method,
                        not_posted_reason=reason.value if reason else None,
                        details={
                            **order.model_dump(mode="json"),
                            "warnings": [w.value for w in order.warnings()],
                        },
                        entry_id=entry_id,
                        recorded_at=now,
                        recorded_by=by,
                    )
                )
                session.flush()
                result.created += 1
        return result

    # --- sources: statements ----------------------------------------------------------------
    def import_statement(
        self, source: StatementSource, parsed: ParsedStatement, *, by: str, now: datetime
    ) -> StatementImportResult:
        has_personal = any(line.memo or line.counterparty for line in parsed.lines)
        if has_personal and self._protector is None:
            raise LedgerStoreError(
                "this statement has personal fields: set LEDGER_ENCRYPTION_KEYS to import it"
            )
        with self._db.transaction() as session:
            self._lock(session)
            rows = self._account_rows(session)
            account_row = rows.get(source.account)
            if account_row is None:
                raise LedgerStoreError(f"unknown account {source.account}")
            if account_row.currency != source.currency:
                raise LedgerStoreError(f"{source.account} holds {account_row.currency}")
            if source.fee_account is not None and source.fee_account not in rows:
                raise LedgerStoreError(f"unknown fee account {source.fee_account}")
            previous = session.execute(
                select(StatementImport).where(
                    StatementImport.source_key == source.key,
                    StatementImport.file_sha256 == parsed.file_sha256,
                )
            ).scalar_one_or_none()
            if previous is not None:
                return StatementImportResult(
                    str(previous.public_id), True, previous.rows, parsed.skipped_by_status, 0, 0
                )
            accounts = {code: _account(row) for code, row in rows.items()}
            known = set(
                session.execute(
                    select(SourceRecord.record_key).where(
                        SourceRecord.record_key.in_([line.key for line in parsed.lines])
                    )
                ).scalars()
            )
            new_lines = [line for line in parsed.lines if line.key not in known]
            # statement_imports is append-only: the row is written once, with its final counts.
            imported = StatementImport(
                public_id=str(uuid.uuid4()),
                source_key=source.key,
                account_id=account_row.id,
                file_sha256=parsed.file_sha256,
                mapping_sha256=source.sha256,
                rows=len(parsed.lines),
                created_records=len(new_lines),
                imported_at=now,
                imported_by=by,
            )
            session.add(imported)
            session.flush()
            for line in new_lines:
                try:
                    entry = line_entry(line, accounts, fee_account=source.fee_account)
                    entry_row, _ = self._post(session, entry, rows, by=by, now=now)
                except LedgerError as exc:
                    raise LedgerStoreError(str(exc)) from exc
                record = SourceRecord(
                    public_id=str(uuid.uuid4()),
                    kind=SourceKind.STATEMENT_LINE.value,
                    record_key=line.key,
                    content_sha256=content_hash(
                        line.model_copy(update={"memo": None, "counterparty": None})
                    ),
                    import_id=imported.id,
                    account_id=account_row.id,
                    occurred_at=line.occurred_at,
                    has_time=line.has_time,
                    currency=line.currency,
                    amount=line.amount,
                    details={
                        "fee": format(line.fee, "f"),
                        "has_transaction_id": line.transaction_id is not None,
                    },
                    entry_id=entry_row.id,
                    recorded_at=now,
                    recorded_by=by,
                )
                session.add(record)
                session.flush()
                if (line.memo or line.counterparty) and self._protector is not None:
                    session.add(
                        SourceRecordPersonal(
                            record_id=record.id,
                            memo_enc=self._protector.encrypt(line.memo),
                            counterparty_enc=self._protector.encrypt(line.counterparty),
                            created_at=now,
                        )
                    )
            public_id = str(imported.public_id)
        return StatementImportResult(
            public_id=public_id,
            already_imported=False,
            rows=len(parsed.lines),
            skipped_by_status=parsed.skipped_by_status,
            created=len(new_lines),
            duplicates=len(parsed.lines) - len(new_lines),
        )

    def source_records(self, kind: SourceKind | None = None) -> list[StoredRecord]:
        statement = select(SourceRecord).order_by(SourceRecord.occurred_at, SourceRecord.id)
        if kind is not None:
            statement = statement.where(SourceRecord.kind == kind.value)
        with self._db.transaction() as session:
            return self._records(session, statement)

    def _records(self, session: Session, statement: object) -> list[StoredRecord]:
        rows = list(session.execute(statement).scalars())  # type: ignore[call-overload]
        codes = {row.id: row.code for row in session.execute(select(LedgerAccount)).scalars()}
        entry_keys = dict(
            session.execute(
                select(JournalEntryRecord.id, JournalEntryRecord.entry_key).where(
                    JournalEntryRecord.id.in_([r.entry_id for r in rows if r.entry_id])
                )
            ).all()
        )
        personal = set(
            session.execute(
                select(SourceRecordPersonal.record_id).where(
                    SourceRecordPersonal.record_id.in_([r.id for r in rows])
                )
            ).scalars()
        )
        return [
            StoredRecord(
                public_id=str(r.public_id),
                kind=SourceKind(r.kind),
                key=r.record_key,
                occurred_at=r.occurred_at,
                has_time=r.has_time,
                account=codes.get(r.account_id) if r.account_id else None,
                currency=r.currency,
                amount=r.amount.normalize() + 0,
                side=OrderSide(r.side) if r.side else None,
                status=r.status,
                payment_method=r.payment_method,
                not_posted_reason=NotPostedReason(r.not_posted_reason)
                if r.not_posted_reason
                else None,
                entry_key=entry_keys.get(r.entry_id) if r.entry_id else None,
                details=r.details,
                has_personal_data=r.id in personal,
            )
            for r in rows
        ]

    def personal_fields(self, public_id: str) -> tuple[str | None, str | None]:
        """Decrypted (memo, counterparty) of a record. For the operator CLI only."""

        if self._protector is None:
            raise LedgerStoreError("set LEDGER_ENCRYPTION_KEYS to read personal fields")
        with self._db.transaction() as session:
            found = session.execute(
                select(SourceRecordPersonal)
                .join(SourceRecord, SourceRecord.id == SourceRecordPersonal.record_id)
                .where(SourceRecord.public_id == public_id)
            ).scalar_one_or_none()
            if found is None:
                return None, None
            return (
                self._protector.decrypt(found.memo_enc),
                self._protector.decrypt(found.counterparty_enc),
            )

    def purge_personal(self, cutoff: datetime) -> int:
        """Delete encrypted personal fields stored before ``cutoff``, in batches."""

        total = 0
        while True:
            old = (
                select(SourceRecordPersonal.record_id)
                .where(SourceRecordPersonal.created_at < cutoff)
                .limit(RETENTION_BATCH_SIZE)
            )
            with self._db.transaction() as session:
                deleted = _rowcount(
                    session.execute(
                        delete(SourceRecordPersonal).where(
                            SourceRecordPersonal.record_id.in_(old.scalar_subquery())
                        )
                    )
                )
            total += deleted
            if deleted < RETENTION_BATCH_SIZE:
                return total

    # --- reconciliation ---------------------------------------------------------------------
    def _state(self, session: Session) -> _State:
        records = self._records(session, select(SourceRecord))
        ids = dict(session.execute(select(SourceRecord.record_key, SourceRecord.id)).all())
        by_id = {ids[r.key]: r for r in records}
        matches = list(session.execute(select(ReconciliationMatch)).scalars())
        explanations = list(session.execute(select(ReconciliationExplanation)).scalars())
        accounts = {
            row.code: _account(row) for row in session.execute(select(LedgerAccount)).scalars()
        }
        return _State(
            records=records,
            ids=ids,
            by_id=by_id,
            matches=matches,
            explanations=explanations,
            accounts=accounts,
        )

    def reconcile(self, rules: ReconciliationRules, *, by: str, now: datetime) -> ReconcileOutcome:
        """Find and store new matches under ``rules``."""

        with self._db.transaction() as session:
            self._lock(session)
            state = self._state(session)
            result = state.run(rules)
            session.add_all(
                ReconciliationMatch(
                    order_record_id=state.ids[m.order_key],
                    line_record_id=state.ids[m.line_key],
                    delta_seconds=m.delta_seconds,
                    rules={**rules.model_dump(mode="json"), "sha256": content_hash(rules)},
                    matched_at=now,
                    matched_by=by,
                )
                for m in result.matches
            )
        return ReconcileOutcome(len(result.matches), len(result.open_items))

    def explain(
        self,
        record_id: str,
        *,
        note: str,
        by: str,
        now: datetime,
        reclassify_to: str | None = None,
    ) -> str | None:
        """Close an exception with a note; optionally move its clearing amount to an account.

        Returns the reclassification entry's key, if one was posted.
        """

        if not note.strip() or not by.strip():
            raise LedgerStoreError("give a note and who explains the item")
        with self._db.transaction() as session:
            self._lock(session)
            row = session.execute(
                select(SourceRecord).where(SourceRecord.public_id == record_id)
            ).scalar_one_or_none()
            if row is None:
                raise LedgerStoreError(f"no record {record_id}")
            if session.execute(
                select(ReconciliationMatch.id).where(
                    (ReconciliationMatch.order_record_id == row.id)
                    | (ReconciliationMatch.line_record_id == row.id)
                )
            ).scalar_one_or_none():
                raise LedgerStoreError("this record is matched: there is nothing to explain")
            if session.execute(
                select(ReconciliationExplanation.id).where(
                    ReconciliationExplanation.record_id == row.id
                )
            ).scalar_one_or_none():
                raise LedgerStoreError("this record is already explained")
            reclass_id: int | None = None
            reclass_key: str | None = None
            if reclassify_to is not None:
                if row.entry_id is None:
                    raise LedgerStoreError("this record has no entry, so nothing to reclassify")
                rows = self._account_rows(session)
                accounts = {code: _account(r) for code, r in rows.items()}
                target = accounts.get(reclassify_to)
                if target is None:
                    raise LedgerStoreError(f"unknown account {reclassify_to}")
                clearing = role_account(accounts.values(), AccountRole.CLEARING, row.currency)
                left = session.execute(
                    select(func.coalesce(func.sum(PostingRecord.amount), 0)).where(
                        PostingRecord.entry_id == row.entry_id,
                        PostingRecord.account_id == rows[clearing.code].id,
                    )
                ).scalar_one()
                amount = Decimal(left).normalize() + 0
                if amount == 0:
                    raise LedgerStoreError("the record left nothing on the clearing account")
                try:
                    entry = reclassification(
                        key=f"reclass:{row.record_key}"[:160],
                        at=now,
                        clearing=clearing,
                        target=target,
                        amount=amount,
                        note=note.strip(),
                    )
                    posted, _ = self._post(session, entry, rows, by=by, now=now)
                except LedgerError as exc:
                    raise LedgerStoreError(str(exc)) from exc
                reclass_id, reclass_key = posted.id, entry.key
            session.add(
                ReconciliationExplanation(
                    record_id=row.id,
                    note=note.strip()[:300],
                    reclass_entry_id=reclass_id,
                    explained_at=now,
                    explained_by=by,
                )
            )
        return reclass_key

    def report(self, rules: ReconciliationRules) -> ReconciliationReport:
        """Stored matches and explanations, and what is open under ``rules`` (computed)."""

        with self._db.transaction() as session:
            state = self._state(session)
            entry_keys = dict(
                session.execute(
                    select(JournalEntryRecord.id, JournalEntryRecord.entry_key).where(
                        JournalEntryRecord.id.in_(
                            [x.reclass_entry_id for x in state.explanations if x.reclass_entry_id]
                        )
                    )
                ).all()
            )
            clearing_codes = [
                code for code, a in state.accounts.items() if a.role is AccountRole.CLEARING
            ]
            clearing = {
                currency: Decimal(total).normalize() + 0
                for currency, total in session.execute(
                    select(LedgerAccount.currency, func.coalesce(func.sum(PostingRecord.amount), 0))
                    .outerjoin(PostingRecord, PostingRecord.account_id == LedgerAccount.id)
                    .where(LedgerAccount.code.in_(clearing_codes))
                    .group_by(LedgerAccount.currency)
                ).all()
            }
        result = state.run(rules)
        by_key = {r.key: r for r in state.records}
        return ReconciliationReport(
            matches=[
                MatchView(
                    order=state.by_id[m.order_record_id],
                    line=state.by_id[m.line_record_id],
                    delta_seconds=m.delta_seconds,
                    matched_at=m.matched_at,
                )
                for m in state.matches
            ],
            open_items=[
                OpenView(by_key[item.record_key], item.kind, item.detail)
                for item in result.open_items
            ],
            unrecorded_matches=len(result.matches),
            explained=[
                ExplanationView(
                    record=state.by_id[x.record_id],
                    note=x.note,
                    reclass_entry_key=entry_keys.get(x.reclass_entry_id)
                    if x.reclass_entry_id
                    else None,
                    explained_at=x.explained_at,
                    explained_by=x.explained_by,
                )
                for x in state.explanations
            ],
            clearing=clearing,
            orders=sum(1 for r in state.records if r.kind is SourceKind.BINANCE_ORDER),
            lines=sum(1 for r in state.records if r.kind is SourceKind.STATEMENT_LINE),
        )
