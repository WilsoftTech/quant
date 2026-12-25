"""API schemas for the ledger, reconciliation and portfolio (Phase 07). Read only.

These figures are the operator's **real** books, never simulated (``PAPER``) results and never
market data. Personal fields of statement lines are never returned: the API only says whether a
record has any (they are stored encrypted and read with the operator CLI). Decimals serialize as
strings.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict

from app.domain.ledger import AccountRole, AccountType, CycleState, EntrySource
from app.domain.ledger_sources import NotPostedReason, OrderSide, SourceKind
from app.domain.portfolio import BidQuote, ValuationState
from app.domain.provider import DataMode
from app.domain.reconciliation import ExceptionKind, ReconciliationRules


class _Schema(BaseModel):
    model_config = ConfigDict(extra="forbid")


BooksMode = Literal["REAL"]


class AccountView(_Schema):
    code: str
    name: str
    type: AccountType
    currency: str
    role: AccountRole
    rails: list[str]
    #: As the operator reads it: debit-normal for assets and expenses, credit-normal otherwise.
    balance: Decimal
    #: Sum of postings, debits positive.
    net: Decimal
    postings: int


class PostingView(_Schema):
    account: str
    currency: str
    amount: Decimal


class EntryView(_Schema):
    id: str
    key: str
    occurred_at: AwareDatetime
    recorded_at: AwareDatetime
    source: EntrySource
    description: str
    reverses: str | None
    reversed_by: str | None
    cycle: str | None
    created_by: str
    postings: list[PostingView]


class EntryListView(_Schema):
    books: BooksMode = "REAL"
    total: int
    entries: list[EntryView]


class CurrencyTotal(_Schema):
    currency: str
    total: Decimal
    balanced: bool


class TrialBalanceView(_Schema):
    books: BooksMode = "REAL"
    #: True when the postings of every currency sum to zero.
    balanced: bool
    currencies: list[CurrencyTotal]
    accounts: list[AccountView]


class AmountView(_Schema):
    currency: str
    amount: Decimal


class CycleView(_Schema):
    key: str
    description: str
    created_at: AwareDatetime
    state: CycleState
    entries: int
    realised: list[AmountView]
    residual: list[AmountView]
    costs: list[AmountView]


class RecordView(_Schema):
    id: str
    kind: SourceKind
    occurred_at: AwareDatetime
    has_time: bool
    account: str | None
    currency: str
    #: Orders: fiat total (positive). Statement lines: signed, money in positive.
    amount: Decimal
    side: OrderSide | None
    status: str | None
    payment_method: str | None
    not_posted_reason: NotPostedReason | None
    entry_key: str | None
    warnings: list[str]
    #: Encrypted personal fields exist (never returned by the API).
    has_personal_data: bool


class MatchItemView(_Schema):
    order: RecordView
    line: RecordView
    delta_seconds: int
    matched_at: AwareDatetime


class OpenItemView(_Schema):
    record: RecordView
    kind: ExceptionKind
    detail: str | None


class ExplanationItemView(_Schema):
    record: RecordView
    note: str
    reclass_entry_key: str | None
    explained_at: AwareDatetime
    explained_by: str


class ReconciliationView(_Schema):
    books: BooksMode = "REAL"
    rules: ReconciliationRules
    orders: int
    lines: int
    matched: int
    open: int
    explained: int
    unrecorded_matches: int
    clearing: list[AmountView]
    matches: list[MatchItemView]
    open_items: list[OpenItemView]
    explanations: list[ExplanationItemView]


class HoldingView(_Schema):
    account: str
    name: str
    currency: str
    balance: Decimal
    #: In the valuation fiat; None when unknown.
    value: Decimal | None
    value_state: ValuationState
    #: Share of the valued capital; None when any holding is unknown.
    share: Decimal | None


class ValuationView(_Schema):
    asset: str
    fiat: str
    quantity: Decimal
    state: ValuationState
    value: Decimal | None
    quote: BidQuote | None
    exceeds_visible_depth: bool
    reason: str | None


class PortfolioView(_Schema):
    books: BooksMode = "REAL"
    as_of: AwareDatetime
    fiat: str
    valuation_policy: str
    holdings: list[HoldingView]
    valuations: list[ValuationView]
    #: Sum of the valued holdings; None when a holding cannot be valued.
    capital: Decimal | None
    capital_complete: bool
    #: Fiat still in clearing (orders and statement lines not reconciled).
    clearing: list[AmountView]
    realised: list[AmountView]
    closed_cycles: int
    open_cycles: int
    costs: list[AmountView]
    #: Data mode of the snapshot that priced the asset, if any.
    valuation_data_mode: DataMode | None
    limitations: list[str]
