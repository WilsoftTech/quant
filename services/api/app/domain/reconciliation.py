"""Reconciliation of Binance P2P orders against statement lines (Phase 07).

A completed order's fiat leg must appear on the statement of the account its payment rail settles
through. Taker BUY: money out of that account. Taker SELL: money in. A match needs:

* the line's account settles the order's payment method (``Account.rails``);
* the same currency and **exactly** the same amount (no tolerance: a difference is an exception);
* the opposite direction, as above;
* a line time within ``window_minutes`` of the order's creation. A line with a date only matches
  orders created on that local date, widened by the same window.

Matching is one-to-one and deterministic. Orders are taken oldest first (then by order number), and
each takes the closest unmatched line in time (then the smallest line key). The result does not
depend on the order of the inputs. Everything not matched is an exception, until it is matched
later or the operator explains it.

Pure: no I/O.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from zoneinfo import ZoneInfo

from pydantic import Field

from app.domain.costs import CostModel
from app.domain.ledger import Account
from app.domain.ledger_sources import NotPostedReason, OrderSide


class ReconciliationRules(CostModel):
    window_minutes: int = Field(default=120, ge=0, le=7 * 24 * 60)
    #: Local time zone of date-only statement lines.
    timezone: str = "Africa/Kampala"


@dataclass(frozen=True, slots=True)
class OrderItem:
    key: str
    side: OrderSide
    currency: str
    amount: Decimal
    at: datetime
    payment_method: str | None
    #: Set when the order has no entry (and therefore nothing to match).
    not_posted: NotPostedReason | None = None


@dataclass(frozen=True, slots=True)
class LineItem:
    key: str
    account: str
    currency: str
    #: Signed: positive money in, negative money out.
    amount: Decimal
    at: datetime
    has_time: bool


@dataclass(frozen=True, slots=True)
class Match:
    order_key: str
    line_key: str
    #: Line time minus order time, in seconds (0 for a date-only line on the same day).
    delta_seconds: int


class ExceptionKind(StrEnum):
    #: A completed order whose payment no statement line shows (yet).
    ORDER_WITHOUT_STATEMENT_LINE = "ORDER_WITHOUT_STATEMENT_LINE"
    #: A statement line no order explains: a deposit, a withdrawal, a fee or an unknown movement.
    STATEMENT_LINE_WITHOUT_ORDER = "STATEMENT_LINE_WITHOUT_ORDER"
    #: An order's payment method settles through no account of the chart.
    UNMAPPED_PAYMENT_METHOD = "UNMAPPED_PAYMENT_METHOD"
    #: A stored order that was not posted (maker side, unknown role, unsupported currency).
    ORDER_NOT_POSTED = "ORDER_NOT_POSTED"


@dataclass(frozen=True, slots=True)
class OpenItem:
    record_key: str
    kind: ExceptionKind
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class Reconciliation:
    matches: tuple[Match, ...]
    open_items: tuple[OpenItem, ...]


def _window(line: LineItem, rules: ReconciliationRules) -> tuple[datetime, datetime]:
    margin = timedelta(minutes=rules.window_minutes)
    if line.has_time:
        return line.at - margin, line.at + margin
    zone = ZoneInfo(rules.timezone)
    start = line.at.astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0)
    return start - margin, start + timedelta(days=1) + margin


def _fits(order: OrderItem, line: LineItem, rules: ReconciliationRules) -> bool:
    if line.currency != order.currency:
        return False
    expected = order.amount.copy_negate() if order.side is OrderSide.BUY else order.amount
    if line.amount != expected:
        return False
    start, end = _window(line, rules)
    if line.has_time:
        return start <= order.at <= end
    return start <= order.at < end


def _delta(order: OrderItem, line: LineItem) -> int:
    if not line.has_time:
        return 0
    return int((line.at - order.at).total_seconds())


def reconcile(
    orders: Iterable[OrderItem],
    lines: Iterable[LineItem],
    accounts: Mapping[str, Account],
    rules: ReconciliationRules,
    *,
    already_matched: Iterable[Match] = (),
) -> Reconciliation:
    """New matches, and every item that stays open, given the matches stored before."""

    order_list = sorted(orders, key=lambda o: (o.at, o.key))
    line_list = sorted(lines, key=lambda line: line.key)
    previous = tuple(already_matched)
    taken_orders = {m.order_key for m in previous}
    taken_lines = {m.line_key for m in previous}
    rails = {rail: code for code, account in accounts.items() for rail in account.rails}

    matches: list[Match] = []
    open_items: list[OpenItem] = []
    for order in order_list:
        if order.key in taken_orders:
            continue
        if order.not_posted is not None:
            if order.not_posted is not NotPostedReason.NOT_COMPLETED:
                open_items.append(
                    OpenItem(order.key, ExceptionKind.ORDER_NOT_POSTED, order.not_posted.value)
                )
            continue
        account = rails.get(order.payment_method or "")
        if account is None:
            open_items.append(
                OpenItem(order.key, ExceptionKind.UNMAPPED_PAYMENT_METHOD, order.payment_method)
            )
            continue
        candidates: Sequence[LineItem] = [
            line
            for line in line_list
            if line.key not in taken_lines and line.account == account and _fits(order, line, rules)
        ]
        if not candidates:
            open_items.append(OpenItem(order.key, ExceptionKind.ORDER_WITHOUT_STATEMENT_LINE))
            continue
        best = min(candidates, key=lambda line: (abs(_delta(order, line)), line.key))
        taken_lines.add(best.key)
        taken_orders.add(order.key)
        matches.append(Match(order.key, best.key, _delta(order, best)))
    open_items += [
        OpenItem(line.key, ExceptionKind.STATEMENT_LINE_WITHOUT_ORDER)
        for line in line_list
        if line.key not in taken_lines
    ]
    return Reconciliation(matches=tuple(matches), open_items=tuple(open_items))
