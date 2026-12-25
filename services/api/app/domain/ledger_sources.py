"""Where ledger entries come from: Binance C2C orders and statement lines (Phase 07).

Each source record turns into exactly one journal entry by a fixed rule, so re-importing a
record (same key) creates nothing new. The fiat side of a P2P order is posted to the **clearing**
account. The matching statement line moves it from clearing to the paying or receiving account,
so the clearing balance is exactly what reconciliation has not matched yet.

Binance semantics that the documentation does not state are listed in ``docs/api/
BINANCE_C2C_ORDER_HISTORY.md`` and handled conservatively here:

* ``tradeType`` is read from the user's side for **taker** orders, as the public ad-list documents
  it (feasibility §4). For **maker** orders the side is not documented: they are not posted
  and become reconciliation exceptions.
* Whether ``amount`` is before or after ``commission`` is not documented. The rule assumes it is
  the quantity of the order before commission, and the commission is a separate cost. Every
  order with a non-zero commission carries the ``COMMISSION_BASIS_UNVERIFIED`` warning.

Pure: no I/O.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Final

from pydantic import AwareDatetime, Field, field_validator

from app.domain.costs import CostModel
from app.domain.ledger import (
    Account,
    AccountRole,
    EntrySource,
    JournalEntry,
    LedgerError,
    Posting,
    check_amount,
    currency_code,
    is_fiat,
    role_account,
)
from app.domain.market import ExactDecimal

ORDER_NUMBER_PATTERN: Final = r"^[0-9A-Za-z]{1,64}$"


class SourceKind(StrEnum):
    BINANCE_ORDER = "BINANCE_ORDER"
    STATEMENT_LINE = "STATEMENT_LINE"


class OrderSide(StrEnum):
    """Binance ``tradeType``. For taker orders: the user's side (BUY: the user buys the asset)."""

    BUY = "BUY"
    SELL = "SELL"


class OrderStatus(StrEnum):
    """Documented values of ``orderStatus``."""

    PENDING = "PENDING"
    TRADING = "TRADING"
    BUYER_PAYED = "BUYER_PAYED"
    DISTRIBUTING = "DISTRIBUTING"
    COMPLETED = "COMPLETED"
    IN_APPEAL = "IN_APPEAL"
    CANCELLED = "CANCELLED"
    CANCELLED_BY_SYSTEM = "CANCELLED_BY_SYSTEM"


#: Orders in these states no longer change. Only they are stored; the rest are fetched again later.
FINAL_STATUSES: Final = frozenset(
    {OrderStatus.COMPLETED, OrderStatus.CANCELLED, OrderStatus.CANCELLED_BY_SYSTEM}
)


class AdvertisementRole(StrEnum):
    MAKER = "MAKER"
    TAKER = "TAKER"


class RecordWarning(StrEnum):
    COMMISSION_BASIS_UNVERIFIED = "COMMISSION_BASIS_UNVERIFIED"


class NotPostedReason(StrEnum):
    """Why a stored order has no entry. Each is a reconciliation exception."""

    MAKER_SIDE_UNVERIFIED = "MAKER_SIDE_UNVERIFIED"
    ROLE_UNKNOWN = "ROLE_UNKNOWN"
    UNSUPPORTED_CURRENCY = "UNSUPPORTED_CURRENCY"
    NOT_COMPLETED = "NOT_COMPLETED"


class C2COrder(CostModel):
    """One order of the documented ``listUserOrderHistory`` response, without personal data.

    The counterparty's nickname is in the response but is never kept (data minimisation).
    """

    order_number: str = Field(pattern=ORDER_NUMBER_PATTERN)
    advertisement_number: str | None = Field(default=None, pattern=ORDER_NUMBER_PATTERN)
    side: OrderSide
    asset: str = Field(min_length=1, max_length=16)
    fiat: str = Field(min_length=1, max_length=8)
    quantity: ExactDecimal = Field(gt=0)
    fiat_total: ExactDecimal = Field(gt=0)
    unit_price: ExactDecimal = Field(gt=0)
    status: OrderStatus
    created_at: AwareDatetime
    commission: ExactDecimal = Field(default=Decimal(0), ge=0)
    payment_method: str | None = Field(default=None, max_length=64)
    advertisement_role: AdvertisementRole | None = None

    @field_validator("quantity", "fiat_total", "commission")
    @classmethod
    def _scale(cls, value: Decimal) -> Decimal:
        return check_amount(value)

    @property
    def key(self) -> str:
        return f"binance:order:{self.order_number}"

    @property
    def is_final(self) -> bool:
        return self.status in FINAL_STATUSES

    def warnings(self) -> tuple[RecordWarning, ...]:
        if self.commission > 0:
            return (RecordWarning.COMMISSION_BASIS_UNVERIFIED,)
        return ()

    def not_posted_reason(self) -> NotPostedReason | None:
        if self.status is not OrderStatus.COMPLETED:
            return NotPostedReason.NOT_COMPLETED
        if self.advertisement_role is None:
            return NotPostedReason.ROLE_UNKNOWN
        if self.advertisement_role is AdvertisementRole.MAKER:
            return NotPostedReason.MAKER_SIDE_UNVERIFIED
        try:
            fiat, asset = currency_code(self.fiat), currency_code(self.asset)
        except ValueError:
            return NotPostedReason.UNSUPPORTED_CURRENCY
        if not is_fiat(fiat) or is_fiat(asset):
            return NotPostedReason.UNSUPPORTED_CURRENCY
        return None


def order_entry(order: C2COrder, accounts: Mapping[str, Account]) -> JournalEntry | None:
    """The entry of a completed taker order; None when the order is not posted (see the reason).

    BUY: the exchange wallet receives the quantity; the fiat is owed (clearing, credit).
    SELL: the exchange wallet delivers the quantity; the fiat is due (clearing, debit).
    A commission is paid out of the exchange wallet in the asset.
    """

    if order.not_posted_reason() is not None:
        return None
    chart = accounts.values()
    fiat, asset = currency_code(order.fiat), currency_code(order.asset)
    wallet = role_account(chart, AccountRole.EXCHANGE, asset)
    clearing = role_account(chart, AccountRole.CLEARING, fiat)
    asset_conversion = role_account(chart, AccountRole.CONVERSION, asset)
    fiat_conversion = role_account(chart, AccountRole.CONVERSION, fiat)

    # copy_negate is exact at any length; arithmetic would round to the context's 34 digits.
    def signed(value: Decimal) -> Decimal:
        return value if order.side is OrderSide.BUY else value.copy_negate()

    postings = [
        Posting(account=wallet.code, currency=asset, amount=signed(order.quantity)),
        Posting(
            account=asset_conversion.code,
            currency=asset,
            amount=signed(order.quantity).copy_negate(),
        ),
        Posting(account=fiat_conversion.code, currency=fiat, amount=signed(order.fiat_total)),
        Posting(
            account=clearing.code, currency=fiat, amount=signed(order.fiat_total).copy_negate()
        ),
    ]
    if order.commission > 0:
        fee = role_account(chart, AccountRole.EXCHANGE_FEE, asset)
        postings += [
            Posting(account=fee.code, currency=asset, amount=order.commission),
            Posting(account=wallet.code, currency=asset, amount=order.commission.copy_negate()),
        ]
    return JournalEntry(
        key=order.key,
        occurred_at=order.created_at,
        description=(
            f"Binance P2P {order.side.value} {order.quantity:f} {asset} for "
            f"{order.fiat_total:f} {fiat} via {order.payment_method or 'unknown rail'}"
        ),
        source=EntrySource.BINANCE_ORDER,
        postings=tuple(postings),
    )


class StatementLine(CostModel):
    """One row of an imported statement, as the mapping reads it.

    ``amount`` is signed from the account's side: positive money in, negative money out. ``fee``
    is charged on top and lowers the balance. Personal fields (``memo``, ``counterparty``) are
    stored encrypted and never take part in a key or an entry.
    """

    source_key: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,79}$")
    account: str
    currency: str
    occurred_at: AwareDatetime
    #: False when the statement gives a date only: ``occurred_at`` is then local midnight.
    has_time: bool = True
    amount: ExactDecimal
    fee: ExactDecimal = Field(default=Decimal(0), ge=0)
    transaction_id: str | None = Field(default=None, max_length=128)
    memo: str | None = Field(default=None, max_length=500)
    counterparty: str | None = Field(default=None, max_length=200)
    #: Position among identical rows of one file, so true duplicates in a file stay distinct.
    occurrence: int = Field(default=1, ge=1)

    @field_validator("currency")
    @classmethod
    def _currency(cls, value: str) -> str:
        return currency_code(value)

    @field_validator("amount")
    @classmethod
    def _amount(cls, value: Decimal) -> Decimal:
        if value == 0:
            raise ValueError("a statement line moves a non-zero amount")
        return check_amount(value)

    @field_validator("fee")
    @classmethod
    def _fee(cls, value: Decimal) -> Decimal:
        return check_amount(value)

    def identity(self) -> str:
        """What makes the line unique: its transaction id, or its non-personal content."""

        if self.transaction_id:
            basis = f"{self.source_key}|id|{self.transaction_id}"
        else:
            basis = "|".join(
                (
                    self.source_key,
                    "row",
                    self.occurred_at.isoformat(),
                    f"{self.amount:f}",
                    f"{self.fee:f}",
                    str(self.occurrence),
                )
            )
        return hashlib.sha256(basis.encode("utf-8")).hexdigest()

    @property
    def key(self) -> str:
        return f"statement:{self.source_key}:{self.identity()[:40]}"


def line_entry(
    line: StatementLine, accounts: Mapping[str, Account], *, fee_account: str | None
) -> JournalEntry:
    """Money in or out of the statement's account against clearing; a fee as an expense."""

    account = accounts.get(line.account)
    if account is None:
        raise LedgerError(f"unknown account {line.account!r}")
    if account.currency != line.currency:
        raise LedgerError(f"{account.code} holds {account.currency}, not {line.currency}")
    clearing = role_account(accounts.values(), AccountRole.CLEARING, line.currency)
    postings = [
        Posting(account=account.code, currency=line.currency, amount=line.amount),
        Posting(account=clearing.code, currency=line.currency, amount=line.amount.copy_negate()),
    ]
    if line.fee > 0:
        if fee_account is None:
            raise LedgerError(f"statement source {line.source_key} has fees but no fee_account")
        postings += [
            Posting(account=fee_account, currency=line.currency, amount=line.fee),
            Posting(account=account.code, currency=line.currency, amount=line.fee.copy_negate()),
        ]
    direction = "in" if line.amount > 0 else "out"
    return JournalEntry(
        key=line.key,
        occurred_at=line.occurred_at,
        description=(
            f"Statement {line.source_key}: {line.amount.copy_abs():f} {line.currency} {direction}"
        ),
        source=EntrySource.STATEMENT_LINE,
        postings=tuple(postings),
    )


def reclassification(
    *,
    key: str,
    at: datetime,
    clearing: Account,
    target: Account,
    amount: Decimal,
    note: str,
) -> JournalEntry:
    """Moves an unmatched clearing amount to the account that explains it.

    ``amount`` is the clearing balance the exception left (positive: clearing was debited).
    """

    if target.currency != clearing.currency:
        raise LedgerError(f"{target.code} holds {target.currency}, not {clearing.currency}")
    if target.code == clearing.code:
        raise LedgerError("reclassify to another account than clearing")
    return JournalEntry(
        key=key,
        occurred_at=at,
        description=f"Reclassification: {note}"[:300],
        source=EntrySource.RECLASSIFICATION,
        postings=(
            Posting(account=clearing.code, currency=clearing.currency, amount=-amount),
            Posting(account=target.code, currency=clearing.currency, amount=amount),
        ),
    )


# ----------------------------------------------------------------------------------------
# API key permissions (GET /sapi/v1/account/apiRestrictions)
# ----------------------------------------------------------------------------------------

#: Permissions a read-only key may have. Every other ``enable*`` / ``permits*`` flag must be false,
#: including flags Binance adds later (fail closed).
ALLOWED_PERMISSIONS: Final = frozenset({"enableReading", "enableFixReadOnly"})


class KeyPermissions(CostModel):
    """The documented permission flags of the API key, as returned."""

    flags: dict[str, bool]
    ip_restricted: bool

    @classmethod
    def from_response(cls, raw: Mapping[str, Any]) -> KeyPermissions:
        flags = {
            str(name): value
            for name, value in raw.items()
            if str(name).startswith(("enable", "permits"))
        }
        for name, value in flags.items():
            if not isinstance(value, bool):
                raise ValueError(f"permission {name} is not a boolean")
        ip = raw.get("ipRestrict")
        if not isinstance(ip, bool):
            raise ValueError("ipRestrict is missing or not a boolean")
        return cls(flags=flags, ip_restricted=ip)

    def problems(self) -> tuple[str, ...]:
        """Why the key must not be used; empty for a read-only, IP-restricted key."""

        found = [
            f"{name} is enabled"
            for name, value in sorted(self.flags.items())
            if value and name not in ALLOWED_PERMISSIONS
        ]
        if not self.flags.get("enableReading", False):
            found.append("enableReading is not enabled")
        if not self.ip_restricted:
            found.append("the key is not restricted to trusted IP addresses")
        return tuple(found)
