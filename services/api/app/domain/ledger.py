"""Double-entry ledger for the operator's real activity (Phase 07, docs/decisions/0018).

Every movement of UGX or USDT is a **journal entry** made of **postings**. A posting moves a signed
amount on one account: positive is a debit, negative a credit. An entry is valid only if, **per
currency**, its postings sum to exactly zero. Entries are immutable: a mistake is corrected by a
reversing entry, never by an edit.

Conversions between currencies (buying USDT with UGX) use one **conversion account** per currency
(the "trading accounts" method). A purchase debits the Binance USDT wallet and credits
``equity:conversion:usdt`` by the quantity, and debits ``equity:conversion:ugx`` and credits the
paying account by the fiat amount. Each currency balances on its own, so the trial balance is zero
per currency, and the conversion accounts show what was exchanged.

Pure: no I/O. The database enforces the same invariants again (migration 0007).
"""

from __future__ import annotations

import decimal
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from contextlib import AbstractContextManager
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Final

from pydantic import AwareDatetime, Field, field_validator, model_validator

from app.domain.costs import CostModel, content_hash
from app.domain.currency import (
    UnsupportedCurrencyError,
    get_crypto_asset,
    get_fiat_currency,
)
from app.domain.market import ExactDecimal
from app.domain.precision import CRYPTO_STORAGE_SCALE

#: Account codes: lower-case segments separated by ``:``, e.g. ``assets:mtn:ugx``.
ACCOUNT_CODE_PATTERN: Final = r"^[a-z][a-z0-9_-]{0,31}(:[a-z0-9][a-z0-9_-]{0,31}){1,5}$"
#: Entry keys: unique and stable, so re-posting the same source creates nothing new.
ENTRY_KEY_PATTERN: Final = r"^[a-z0-9][a-z0-9:._-]{2,159}$"
#: Every ledger amount is stored as NUMERIC(38, 18) (``app.database.types.CryptoAmount``).
LEDGER_SCALE: Final = CRYPTO_STORAGE_SCALE
#: Largest magnitude a NUMERIC(38, 18) column holds (20 integer digits).
LEDGER_MAX_ABS: Final = Decimal(10) ** 20
_RAIL: Final = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class LedgerError(ValueError):
    """The entry or account breaks a ledger rule. The message is safe to show the operator."""


class AccountType(StrEnum):
    ASSET = "ASSET"
    LIABILITY = "LIABILITY"
    EQUITY = "EQUITY"
    INCOME = "INCOME"
    EXPENSE = "EXPENSE"


class AccountRole(StrEnum):
    """What the posting rules use an account for. At most one account per role and currency,
    except ``GENERAL``."""

    GENERAL = "GENERAL"
    #: The Binance wallet that holds the asset (P2P orders settle here).
    EXCHANGE = "EXCHANGE"
    #: Binance commission on P2P orders.
    EXCHANGE_FEE = "EXCHANGE_FEE"
    #: Fiat owed or due on P2P orders until a statement line settles it (reconciliation).
    CLEARING = "CLEARING"
    #: The currency-trading account of one currency.
    CONVERSION = "CONVERSION"


class EntrySource(StrEnum):
    MANUAL = "MANUAL"
    OPENING = "OPENING"
    BINANCE_ORDER = "BINANCE_ORDER"
    STATEMENT_LINE = "STATEMENT_LINE"
    RECLASSIFICATION = "RECLASSIFICATION"
    REVERSAL = "REVERSAL"


def currency_code(value: str) -> str:
    """A supported fiat currency or crypto asset code, upper case."""

    text = value.strip().upper()
    try:
        return get_fiat_currency(text).code
    except UnsupportedCurrencyError:
        pass
    try:
        return get_crypto_asset(text).code
    except UnsupportedCurrencyError as exc:
        raise ValueError(f"unsupported currency or asset {value!r}") from exc


def is_fiat(code: str) -> bool:
    try:
        get_fiat_currency(code)
    except UnsupportedCurrencyError:
        return False
    return True


#: Ledger sums are exact: amounts have up to 38 digits, more than the 34 of financial_context().
#: 80 digits hold any realistic sum, and an inexact result raises instead of rounding.
_EXACT: Final = decimal.Context(
    prec=80,
    rounding=decimal.ROUND_HALF_EVEN,
    traps=[decimal.InvalidOperation, decimal.DivisionByZero, decimal.Overflow, decimal.Inexact],
)


def ledger_context() -> AbstractContextManager[decimal.Context]:
    """Exact arithmetic for ledger amounts; negate with ``copy_negate`` (never rounds)."""

    return decimal.localcontext(_EXACT)


def check_amount(value: Decimal) -> Decimal:
    """A ledger amount: at most 18 fractional digits and 20 integer digits."""

    exponent = value.as_tuple().exponent
    if not isinstance(exponent, int) or exponent < -LEDGER_SCALE:
        raise ValueError(f"at most {LEDGER_SCALE} fractional digits")
    if value.copy_abs() >= LEDGER_MAX_ABS:
        raise ValueError("amount too large")
    return value


class Account(CostModel):
    code: str = Field(pattern=ACCOUNT_CODE_PATTERN)
    name: str = Field(min_length=1, max_length=120)
    type: AccountType
    currency: str
    role: AccountRole = AccountRole.GENERAL
    #: Binance payment-method identifiers whose fiat legs settle through this account.
    rails: tuple[str, ...] = ()

    @field_validator("currency")
    @classmethod
    def _currency(cls, value: str) -> str:
        return currency_code(value)

    @field_validator("rails")
    @classmethod
    def _rails(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("rails contain duplicates")
        for rail in value:
            if not _RAIL.fullmatch(rail):
                raise ValueError(f"invalid payment-method identifier {rail!r}")
        return value

    @model_validator(mode="after")
    def _consistent(self) -> Account:
        if self.rails and (self.type is not AccountType.ASSET or not is_fiat(self.currency)):
            raise ValueError("only fiat asset accounts settle payment rails")
        expected = {
            AccountRole.EXCHANGE: AccountType.ASSET,
            AccountRole.EXCHANGE_FEE: AccountType.EXPENSE,
            AccountRole.CLEARING: AccountType.ASSET,
            AccountRole.CONVERSION: AccountType.EQUITY,
        }.get(self.role)
        if expected is not None and self.type is not expected:
            raise ValueError(f"a {self.role} account must be of type {expected}")
        if self.role is AccountRole.CLEARING and not is_fiat(self.currency):
            raise ValueError("clearing accounts hold fiat")
        if self.role in (AccountRole.EXCHANGE, AccountRole.EXCHANGE_FEE) and is_fiat(self.currency):
            raise ValueError(f"the {self.role} account holds the asset, not fiat")
        return self


class Chart(CostModel):
    """The chart of accounts. Codes, role-and-currency pairs and rails are unique."""

    accounts: tuple[Account, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique(self) -> Chart:
        codes = [a.code for a in self.accounts]
        if len(set(codes)) != len(codes):
            raise ValueError("account codes must be unique")
        roles = [(a.role, a.currency) for a in self.accounts if a.role is not AccountRole.GENERAL]
        if len(set(roles)) != len(roles):
            raise ValueError("at most one account per role and currency")
        rails = [rail for a in self.accounts for rail in a.rails]
        if len(set(rails)) != len(rails):
            raise ValueError("a payment rail settles through one account only")
        return self

    def by_code(self) -> dict[str, Account]:
        return {a.code: a for a in self.accounts}


def role_account(accounts: Iterable[Account], role: AccountRole, currency: str) -> Account:
    for account in accounts:
        if account.role is role and account.currency == currency:
            return account
    raise LedgerError(f"the chart has no {role} account in {currency}")


def rail_account(accounts: Iterable[Account], rail: str) -> Account | None:
    return next((a for a in accounts if rail in a.rails), None)


class Posting(CostModel):
    account: str = Field(pattern=ACCOUNT_CODE_PATTERN)
    currency: str
    #: Positive: debit. Negative: credit. Never zero.
    amount: ExactDecimal

    @field_validator("currency")
    @classmethod
    def _currency(cls, value: str) -> str:
        return currency_code(value)

    @field_validator("amount")
    @classmethod
    def _amount(cls, value: Decimal) -> Decimal:
        if value == 0:
            raise ValueError("a posting moves a non-zero amount")
        return check_amount(value)


def sums_by_currency(postings: Iterable[Posting]) -> dict[str, Decimal]:
    totals: dict[str, Decimal] = defaultdict(lambda: Decimal(0))
    with ledger_context():
        for posting in postings:
            totals[posting.currency] += posting.amount
    return dict(totals)


class JournalEntry(CostModel):
    key: str = Field(pattern=ENTRY_KEY_PATTERN)
    occurred_at: AwareDatetime
    #: Free text for the operator. Never put names, phone numbers or references here.
    description: str = Field(min_length=1, max_length=300)
    source: EntrySource
    #: The key of the entry this one reverses (``source`` is then ``REVERSAL``).
    reverses: str | None = Field(default=None, pattern=ENTRY_KEY_PATTERN)
    postings: tuple[Posting, ...] = Field(min_length=2, max_length=50)

    @model_validator(mode="after")
    def _balanced(self) -> JournalEntry:
        unbalanced = {c: s for c, s in sums_by_currency(self.postings).items() if s != 0}
        if unbalanced:
            detail = ", ".join(f"{c} {s:f}" for c, s in sorted(unbalanced.items()))
            raise ValueError(f"postings do not balance per currency: {detail}")
        if (self.source is EntrySource.REVERSAL) is (self.reverses is None):
            raise ValueError("a REVERSAL entry, and only one, names the entry it reverses")
        if self.reverses == self.key:
            raise ValueError("an entry cannot reverse itself")
        return self

    @property
    def sha256(self) -> str:
        return content_hash(self)


def check_entry(entry: JournalEntry, accounts: Mapping[str, Account]) -> None:
    """Every posting names a known account, in that account's currency."""

    for posting in entry.postings:
        account = accounts.get(posting.account)
        if account is None:
            raise LedgerError(f"unknown account {posting.account!r}")
        if account.currency != posting.currency:
            raise LedgerError(f"{posting.account} holds {account.currency}, not {posting.currency}")


def reversal(entry: JournalEntry, *, key: str, at: datetime, reason: str) -> JournalEntry:
    """The entry that cancels ``entry``: the same postings with opposite signs."""

    if entry.source is EntrySource.REVERSAL:
        raise LedgerError("a reversal is not reversed again: post a new entry instead")
    return JournalEntry(
        key=key,
        occurred_at=at,
        description=f"Reversal of {entry.key}: {reason}"[:300],
        source=EntrySource.REVERSAL,
        reverses=entry.key,
        postings=tuple(
            p.model_copy(update={"amount": p.amount.copy_negate()}) for p in entry.postings
        ),
    )


def balances(entries: Iterable[JournalEntry]) -> dict[str, Decimal]:
    """Net amount (debits positive) per account code."""

    totals: dict[str, Decimal] = defaultdict(lambda: Decimal(0))
    with ledger_context():
        for entry in entries:
            for posting in entry.postings:
                totals[posting.account] += posting.amount
    return dict(totals)


def trial_balance(entries: Iterable[JournalEntry]) -> dict[str, Decimal]:
    """Sum of every posting per currency. Zero for every currency in a valid ledger."""

    return sums_by_currency(p for entry in entries for p in entry.postings)


def normal_balance(account: Account, net: Decimal) -> Decimal:
    """The balance as the operator reads it: debit-normal for assets and expenses, credit-normal
    (sign flipped) for liabilities, equity and income."""

    if account.type in (AccountType.ASSET, AccountType.EXPENSE):
        return net
    return net.copy_negate()


# ----------------------------------------------------------------------------------------
# Trade cycles
# ----------------------------------------------------------------------------------------


class CycleState(StrEnum):
    #: Every asset bought was sold (after commissions): the fiat result is realised.
    CLOSED = "CLOSED"
    #: Some asset is still held, or more was sold than bought: no realised figure.
    OPEN = "OPEN"


class CycleResult(CostModel):
    key: str
    state: CycleState
    entries: int
    #: Realised result per fiat currency; only for a CLOSED cycle.
    realised: dict[str, Decimal]
    #: Asset quantity left over per asset (positive: still held). All zero when CLOSED.
    residual: dict[str, Decimal]
    #: Commissions and fees in the cycle, per currency (positive).
    costs: dict[str, Decimal]


def cycle_result(
    key: str, entries: Sequence[JournalEntry], accounts: Mapping[str, Account]
) -> CycleResult:
    """Realised result of a buy-and-sell cycle from its entries.

    The net amount gained in a currency is minus the sum of the cycle's postings on conversion,
    income and expense accounts: what the asset and cash accounts gained, seen from the other side.
    """

    gained: dict[str, Decimal] = defaultdict(lambda: Decimal(0))
    costs: dict[str, Decimal] = defaultdict(lambda: Decimal(0))
    with ledger_context():
        for entry in entries:
            for posting in entry.postings:
                account = accounts[posting.account]
                if account.type is AccountType.EXPENSE:
                    costs[posting.currency] += posting.amount
                if account.role is AccountRole.CONVERSION or account.type in (
                    AccountType.INCOME,
                    AccountType.EXPENSE,
                ):
                    gained[posting.currency] -= posting.amount
    residual = {c: v for c, v in gained.items() if not is_fiat(c)}
    closed = all(v == 0 for v in residual.values())
    return CycleResult(
        key=key,
        state=CycleState.CLOSED if closed else CycleState.OPEN,
        entries=len(entries),
        realised={c: v for c, v in gained.items() if is_fiat(c)} if closed else {},
        residual=residual,
        costs=dict(costs),
    )
