"""Verified tariffs and the operator's settlement profile (Phase 03A, docs/decisions/0012).

Three ideas keep a cost honest:

* A :class:`Tariff` is *evidence*: what one provider charges for one service, in which currency,
  by amount bracket, how the charge is deducted, and which official source says so. Its content
  is immutable: a change is a new version with a new SHA-256.
* A :class:`Review` is a *decision* by a named person about one exact content hash. Without a
  VERIFIED review a tariff is ``PENDING_VERIFICATION`` and unusable. Reviews are append-only.
* A :class:`SettlementProfile` is the operator's own situation: which tariffs apply to their
  account, how money really moves after a sale (kept in the wallet, moved, or withdrawn as cash),
  the trade-size limits they accept and their safety buffers. It is reviewed the same way.

An unknown fee is never zero. A tariff with no brackets is unknown; an amount outside every
bracket has no published fee; and a free service needs a statement from the source saying so.

Nothing here does I/O or computes profit: only ``app/domain/profitability.py`` may do that.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any, Final

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    field_serializer,
    model_validator,
)

from app.domain.market import AssetCode, FiatCode, NonNegativeDecimal, PositiveDecimal
from app.domain.precision import financial_context

Key = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{2,79}$")]
RailId = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]
CurrencyCode = Annotated[str, Field(pattern=r"^[A-Z0-9]{3,10}$")]
Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Text = Annotated[str, Field(min_length=1, max_length=1000)]
Ratio = Annotated[NonNegativeDecimal, Field(lt=1)]


class CostModel(BaseModel):
    """Immutable, closed, and with plain decimals in JSON: ``"0"``, never ``"0E-18"``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    @field_serializer("*", mode="wrap", when_used="json", check_fields=False)
    def _plain_decimal(self, value: Any, handler: SerializerFunctionWrapHandler) -> Any:
        return format(value, "f") if isinstance(value, Decimal) else handler(value)


def _normalized(value: object) -> object:
    """Canonical JSON content: equal numbers hash equally however they were written."""

    if isinstance(value, Decimal):
        with financial_context():
            return format(value.normalize() if value else Decimal(0), "f")
    if isinstance(value, datetime):  # one instant, one text, whatever the time zone
        return value.astimezone(UTC).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _normalized(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_normalized(v) for v in value]
    return value


def content_hash(model: BaseModel) -> str:
    payload = json.dumps(
        _normalized(model.model_dump()), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# ----------------------------------------------------------------------------------------
# Tariffs
# ----------------------------------------------------------------------------------------


class TariffService(StrEnum):
    """What a tariff prices. One tariff covers exactly one service."""

    P2P_TAKER = "P2P_TAKER"
    P2P_MAKER = "P2P_MAKER"
    WALLET_SEND = "WALLET_SEND"
    WALLET_RECEIVE = "WALLET_RECEIVE"
    WALLET_TO_BANK = "WALLET_TO_BANK"
    AGENT_WITHDRAWAL = "AGENT_WITHDRAWAL"
    WITHDRAWAL_TAX = "WITHDRAWAL_TAX"
    BANK_SEND = "BANK_SEND"
    BANK_RECEIVE = "BANK_RECEIVE"
    BANK_TO_WALLET = "BANK_TO_WALLET"
    BANK_CASH_WITHDRAWAL = "BANK_CASH_WITHDRAWAL"


class Deduction(StrEnum):
    """Who bears the charge, and on top of what. It decides the arithmetic, so it is evidence."""

    ADDED_TO_DEBIT = "ADDED_TO_DEBIT"  # the account is debited amount + charge
    DEDUCTED_FROM_AMOUNT = "DEDUCTED_FROM_AMOUNT"  # the charge is taken out of the amount


class TariffBracket(CostModel):
    """``fixed + ratio * amount`` clamped to [minimum, maximum], for min <= amount <= max."""

    min_amount: NonNegativeDecimal
    max_amount: PositiveDecimal | None = None
    fixed: NonNegativeDecimal = Decimal(0)
    ratio: Ratio = Decimal(0)
    minimum: NonNegativeDecimal | None = None
    maximum: NonNegativeDecimal | None = None

    @model_validator(mode="after")
    def _consistent(self) -> TariffBracket:
        if self.max_amount is not None and self.max_amount < self.min_amount:
            raise ValueError("bracket max_amount must be >= min_amount")
        if self.minimum is not None and self.maximum is not None and self.maximum < self.minimum:
            raise ValueError("maximum charge must be >= minimum charge")
        return self

    @property
    def is_free(self) -> bool:
        """Whether every covered amount is charged zero, including through a zero ``maximum``."""

        return self.maximum == 0 or not (self.fixed or self.ratio or self.minimum)

    def covers(self, amount: Decimal) -> bool:
        return self.min_amount <= amount and (self.max_amount is None or amount <= self.max_amount)

    def charge(self, amount: Decimal) -> Decimal:
        with financial_context():
            value = self.fixed + self.ratio * amount
        if self.minimum is not None:
            value = max(value, self.minimum)
        if self.maximum is not None:
            value = min(value, self.maximum)
        return value


class TariffSource(CostModel):
    """Where the numbers come from.

    ``sha256`` identifies the evidence that was read, computed by ``services/costs/evidence.py``:
    the visible text of a web page (its bytes change on every request), the bytes of any other file.
    """

    url: str = Field(min_length=1, max_length=500, pattern=r"^(https://|operator:)")
    title: str = Field(min_length=1, max_length=300)
    retrieved_at: AwareDatetime
    published_on: date | None = None
    sha256: Sha256 | None = None
    excerpt: Text


class Tariff(CostModel):
    """One version of a tariff. Everything here is covered by its content hash."""

    key: Key
    provider: str = Field(min_length=1, max_length=64)
    service: TariffService
    #: Provider payment-method identifier (the rail). None for exchange fees.
    payment_method_id: RailId | None = None
    description: str = Field(min_length=1, max_length=300)
    #: Currency the bracket amounts are expressed in, and the currency actually charged.
    amount_currency: CurrencyCode
    fee_currency: CurrencyCode
    #: None: the source does not say. An undocumented mechanism cannot be verified.
    deduction: Deduction | None = None
    #: Whether a withdrawal fee already contains the withdrawal tax. None: not stated.
    tax_inclusive: bool | None = None
    #: Empty: the charge is unknown.
    brackets: tuple[TariffBracket, ...] = ()
    #: The source's own statement that the service is free. Required for any zero charge.
    zero_evidence: Text | None = None
    #: As published. None: the source states no effective date.
    effective_from: date | None = None
    effective_to: date | None = None
    source: TariffSource
    #: What the evidence leaves open. Shown to the reviewer; never resolved silently.
    open_questions: tuple[Text, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> Tariff:
        previous: TariffBracket | None = None
        for bracket in self.brackets:
            if previous is not None and (
                previous.max_amount is None or bracket.min_amount <= previous.max_amount
            ):
                raise ValueError("contradictory tariff: brackets overlap or are out of order")
            previous = bracket
        if (
            self.effective_from is not None
            and self.effective_to is not None
            and self.effective_to < self.effective_from
        ):
            raise ValueError("effective_to must be >= effective_from")
        exchange = self.service in {TariffService.P2P_TAKER, TariffService.P2P_MAKER}
        if exchange is (self.payment_method_id is not None):
            raise ValueError("payment_method_id is required for rail tariffs, and only for them")
        return self

    def bracket_for(self, amount: Decimal) -> TariffBracket | None:
        return next((b for b in self.brackets if b.covers(amount)), None)

    @property
    def largest_amount(self) -> Decimal | None:
        """Largest amount with a published charge. None: unbounded (or no brackets)."""

        return self.brackets[-1].max_amount if self.brackets else None

    def verification_gaps(self) -> list[str]:
        """Why this content cannot be verified as it stands."""

        gaps: list[str] = []
        if not self.brackets:
            gaps.append("the charge itself is unknown (no brackets)")
        if self.deduction is None:
            gaps.append("how the charge is deducted is not stated")
        if self.service is TariffService.AGENT_WITHDRAWAL and self.tax_inclusive is None:
            gaps.append("whether the fee includes the withdrawal tax is not stated")
        if any(b.is_free for b in self.brackets) and self.zero_evidence is None:
            gaps.append("a zero charge needs a statement from the source (zero_evidence)")
        return gaps


# ----------------------------------------------------------------------------------------
# The operator's settlement profile
# ----------------------------------------------------------------------------------------


class RouteAction(StrEnum):
    PAY_SELLER = "PAY_SELLER"
    RECEIVE_PAYMENT = "RECEIVE_PAYMENT"
    MOVE_FUNDS = "MOVE_FUNDS"  # one sending charge and one receiving charge
    CASH_WITHDRAWAL = "CASH_WITHDRAWAL"  # a fee and, unless included, the withdrawal tax


class SettlementOutcome(StrEnum):
    """Where the proceeds end up. Stated, never assumed: cash withdrawal costs money."""

    WALLET_RETAINED = "WALLET_RETAINED"
    RETURNED_TO_BUY_RAIL = "RETURNED_TO_BUY_RAIL"
    MOVED_ELSEWHERE = "MOVED_ELSEWHERE"
    CASH_WITHDRAWN = "CASH_WITHDRAWN"


_SENDING: Final = frozenset(
    {
        TariffService.WALLET_SEND,
        TariffService.WALLET_TO_BANK,
        TariffService.BANK_SEND,
        TariffService.BANK_TO_WALLET,
    }
)
_RECEIVING: Final = frozenset({TariffService.WALLET_RECEIVE, TariffService.BANK_RECEIVE})
_WITHDRAWING: Final = frozenset(
    {TariffService.AGENT_WITHDRAWAL, TariffService.BANK_CASH_WITHDRAWAL}
)

#: For each action: the services it needs, one tariff per group.
REQUIRED_SERVICES: Final[dict[RouteAction, tuple[frozenset[TariffService], ...]]] = {
    RouteAction.PAY_SELLER: (_SENDING,),
    RouteAction.RECEIVE_PAYMENT: (_RECEIVING,),
    RouteAction.MOVE_FUNDS: (_SENDING, _RECEIVING),
    RouteAction.CASH_WITHDRAWAL: (_WITHDRAWING,),
}


class RouteStep(CostModel):
    action: RouteAction
    #: The rail the money is on. For MOVE_FUNDS, the rail it leaves.
    rail: RailId
    #: MOVE_FUNDS only: the rail it arrives on.
    to_rail: RailId | None = None
    #: Tariff keys, in the order the charges apply.
    tariffs: tuple[Key, ...] = Field(min_length=1, max_length=2)
    minutes: int | None = Field(default=None, ge=0, le=10_080)

    @model_validator(mode="after")
    def _consistent(self) -> RouteStep:
        if (self.action is RouteAction.MOVE_FUNDS) is (self.to_rail is None):
            raise ValueError("to_rail is required for MOVE_FUNDS, and only for it")
        if self.to_rail == self.rail:
            raise ValueError("MOVE_FUNDS connects two different rails")
        if len(set(self.tariffs)) != len(self.tariffs):
            raise ValueError("a tariff may be charged only once per step (double counting)")
        return self


class SettlementRoute(CostModel):
    """Everything the money does between paying the seller and its final resting place."""

    buy_rail: RailId
    sell_rail: RailId
    outcome: SettlementOutcome
    steps: tuple[RouteStep, ...] = Field(min_length=2, max_length=6)

    @model_validator(mode="after")
    def _consistent(self) -> SettlementRoute:
        first, second, *rest = self.steps
        if first.action is not RouteAction.PAY_SELLER or first.rail != self.buy_rail:
            raise ValueError("a route starts by paying the seller on the buy rail")
        if second.action is not RouteAction.RECEIVE_PAYMENT or second.rail != self.sell_rail:
            raise ValueError("a route then receives the buyer's payment on the sell rail")
        position, withdrawn = self.sell_rail, False
        for step in rest:
            if step.action not in {RouteAction.MOVE_FUNDS, RouteAction.CASH_WITHDRAWAL}:
                raise ValueError("the seller is paid once and the buyer pays once")
            if withdrawn:
                raise ValueError("nothing can follow a cash withdrawal")
            if step.rail != position:
                raise ValueError(f"a step uses {step.rail} but the money is on {position}")
            if step.action is RouteAction.CASH_WITHDRAWAL:
                withdrawn = True
            else:
                position = step.to_rail or position
        moved = any(s.action is RouteAction.MOVE_FUNDS for s in rest)
        actual = (
            SettlementOutcome.CASH_WITHDRAWN
            if withdrawn
            else SettlementOutcome.WALLET_RETAINED
            if not moved
            else SettlementOutcome.RETURNED_TO_BUY_RAIL
            if position == self.buy_rail
            else SettlementOutcome.MOVED_ELSEWHERE
        )
        if actual is not self.outcome:
            raise ValueError(f"the steps end in {actual.value}, not {self.outcome.value}")
        return self


class SafetyBuffers(CostModel):
    """Operator assumptions, not charges. All must be stated: write 0 to choose no buffer."""

    #: Share of the sale proceeds set aside for price movement before the sell order fills.
    slippage_ratio: Ratio
    #: Share of the fiat paid set aside for everything the model does not see.
    risk_ratio: Ratio
    #: Fixed fiat allowance per cycle, e.g. for provider-side rounding.
    fixed: NonNegativeDecimal


class P2PTariffs(CostModel):
    """The exchange tariffs that apply to the operator's own account and tier."""

    buy_taker: Key | None = None
    sell_taker: Key | None = None
    buy_maker: Key | None = None
    sell_maker: Key | None = None


class SettlementProfile(CostModel):
    """The operator's account, routes, limits and buffers. Reviewed like a tariff."""

    key: Key
    description: str = Field(min_length=1, max_length=300)
    asset: AssetCode
    fiat: FiatCode
    p2p: P2PTariffs
    routes: tuple[SettlementRoute, ...] = Field(min_length=1, max_length=20)
    #: Fiat available for one cycle, including the charge for sending it.
    capital_ceiling: PositiveDecimal
    #: Largest share of an ad's available quantity the operator expects to get.
    max_ad_share: PositiveDecimal = Field(le=1)
    #: A counterparty with fewer 30-day orders (or an unknown count) is not realistic liquidity.
    min_counterparty_orders: int = Field(ge=0)
    #: Explicit approval to use ad limits although Binance does not document their unit.
    accept_unverified_ad_limits: bool
    buffers: SafetyBuffers

    @model_validator(mode="after")
    def _unique_routes(self) -> SettlementProfile:
        pairs = [(r.buy_rail, r.sell_rail) for r in self.routes]
        if len(set(pairs)) != len(pairs):
            raise ValueError("each (buy_rail, sell_rail) may have only one route")
        return self

    def route(self, buy_rail: str, sell_rail: str) -> SettlementRoute | None:
        return next(
            (r for r in self.routes if (r.buy_rail, r.sell_rail) == (buy_rail, sell_rail)), None
        )


# ----------------------------------------------------------------------------------------
# Versions and reviews
# ----------------------------------------------------------------------------------------


class ReviewDecision(StrEnum):
    VERIFIED = "VERIFIED"
    REJECTED = "REJECTED"  # also revokes an earlier verification


class Review(CostModel):
    """One person's decision about one exact content hash."""

    decision: ReviewDecision
    reviewer: str = Field(min_length=2, max_length=100)
    reviewed_at: AwareDatetime
    content_sha256: Sha256
    note: Text
    #: Required to verify: when the content starts to apply and when it must be checked again.
    effective_from: date | None = None
    reverify_by: date | None = None
    #: Hash of the evidence the reviewer looked at, when the version itself carries none.
    evidence_sha256: Sha256 | None = None

    @model_validator(mode="after")
    def _complete(self) -> Review:
        if self.decision is ReviewDecision.VERIFIED:
            if self.effective_from is None or self.reverify_by is None:
                raise ValueError("a verification needs effective_from and reverify_by")
            if self.reverify_by <= self.reviewed_at.date():
                raise ValueError("reverify_by must be after the review")
        return self


class VerificationStatus(StrEnum):
    PENDING_VERIFICATION = "PENDING_VERIFICATION"
    VERIFIED = "VERIFIED"
    REJECTED = "REJECTED"
    NOT_YET_EFFECTIVE = "NOT_YET_EFFECTIVE"
    EXPIRED = "EXPIRED"  # past effective_to
    REVERIFY = "REVERIFY"  # verified once, but the check is out of date


class Versioned[T: (Tariff, SettlementProfile)](CostModel):
    """An immutable version with its append-only review history (oldest first)."""

    version: int = Field(ge=1)
    content: T
    content_sha256: Sha256
    created_at: AwareDatetime
    reviews: tuple[Review, ...] = ()

    @model_validator(mode="after")
    def _hashes_match(self) -> Versioned[T]:
        if content_hash(self.content) != self.content_sha256:
            raise ValueError("stored content does not match its hash")
        if any(r.content_sha256 != self.content_sha256 for r in self.reviews):
            raise ValueError("a review belongs to different content")
        return self

    @property
    def decision(self) -> Review | None:
        return self.reviews[-1] if self.reviews else None

    @property
    def is_verified(self) -> bool:
        return self.decision is not None and self.decision.decision is ReviewDecision.VERIFIED

    def status(self, today: date) -> VerificationStatus:
        review = self.decision
        if review is None:
            return VerificationStatus.PENDING_VERIFICATION
        if review.decision is ReviewDecision.REJECTED:
            return VerificationStatus.REJECTED
        if review.effective_from is None or review.reverify_by is None:  # pragma: no cover
            return VerificationStatus.PENDING_VERIFICATION
        ends = self.content.effective_to if isinstance(self.content, Tariff) else None
        if today < review.effective_from:
            return VerificationStatus.NOT_YET_EFFECTIVE
        if ends is not None and today > ends:
            return VerificationStatus.EXPIRED
        if today > review.reverify_by:
            return VerificationStatus.REVERIFY
        return VerificationStatus.VERIFIED


TariffVersion = Versioned[Tariff]
ProfileVersion = Versioned[SettlementProfile]


def new_version[T: (Tariff, SettlementProfile)](
    content: T, version: int, created_at: datetime
) -> Versioned[T]:
    return Versioned[T](
        version=version,
        content=content,
        content_sha256=content_hash(content),
        created_at=created_at,
    )


def review_problems(
    version: TariffVersion | ProfileVersion, review: Review, *, latest_version: int
) -> list[str]:
    """Everything that stands in the way of recording ``review`` (empty: it may be stored)."""

    problems: list[str] = []
    if review.content_sha256 != version.content_sha256:
        problems.append("the review is about different content")
    if review.decision is ReviewDecision.REJECTED:
        return problems
    if version.version != latest_version:
        problems.append(f"version {version.version} is not the latest ({latest_version})")
    content = version.content
    if isinstance(content, Tariff):
        problems.extend(content.verification_gaps())
        if content.source.sha256 is None and review.evidence_sha256 is None:
            problems.append("no evidence hash: attach the evidence file you reviewed")
        published = content.effective_from
        if published and review.effective_from and review.effective_from < published:
            problems.append(f"the source says the tariff applies from {published.isoformat()}")
    return problems


# ----------------------------------------------------------------------------------------
# Choosing the version that applies today
# ----------------------------------------------------------------------------------------


class CostProblem(StrEnum):
    """Why no version can be used."""

    MISSING = "MISSING"
    PENDING_VERIFICATION = "PENDING_VERIFICATION"
    CHANGE_PENDING = "CHANGE_PENDING"  # a newer version waits for review
    REJECTED = "REJECTED"
    NOT_YET_EFFECTIVE = "NOT_YET_EFFECTIVE"
    EXPIRED = "EXPIRED"
    REVERIFY = "REVERIFY"
    CONTRADICTORY = "CONTRADICTORY"


def select_version[T: (Tariff, SettlementProfile)](
    versions: Iterable[Versioned[T]], today: date
) -> Versioned[T] | CostProblem:
    """The single verified version that applies ``today``, or the reason there is none.

    A newer version nobody has reviewed blocks the older one: the source has changed, so the
    old numbers are no longer known to be right.
    """

    ordered = sorted(versions, key=lambda v: v.version)
    if not ordered:
        return CostProblem.MISSING
    verified = [v for v in ordered if v.is_verified]
    if not verified:
        undecided = any(v.decision is None for v in ordered)
        return CostProblem.PENDING_VERIFICATION if undecided else CostProblem.REJECTED
    if any(v.decision is None for v in ordered if v.version > verified[-1].version):
        return CostProblem.CHANGE_PENDING

    def start(item: Versioned[T]) -> date:
        review = item.decision
        return review.effective_from if review and review.effective_from else date.max

    begun = [v for v in verified if start(v) <= today]
    if not begun:
        return CostProblem.NOT_YET_EFFECTIVE
    newest = max(start(v) for v in begun)
    current = [v for v in begun if start(v) == newest]
    if len(current) > 1:
        return CostProblem.CONTRADICTORY
    status = current[0].status(today)
    if status is VerificationStatus.EXPIRED:
        return CostProblem.EXPIRED
    if status is VerificationStatus.REVERIFY:
        return CostProblem.REVERIFY
    return current[0]


class CostBook(CostModel):
    """Every stored version of every tariff and of the settlement profile."""

    tariffs: Mapping[str, tuple[TariffVersion, ...]] = Field(default_factory=dict)
    profiles: tuple[ProfileVersion, ...] = ()
    loaded_at: AwareDatetime

    @model_validator(mode="after")
    def _one_profile(self) -> CostBook:
        if len({p.content.key for p in self.profiles}) > 1:
            raise ValueError("only one settlement profile may exist (one operator account)")
        return self

    def tariff(self, key: str, today: date) -> TariffVersion | CostProblem:
        return select_version(self.tariffs.get(key, ()), today)

    def profile(self, today: date) -> ProfileVersion | CostProblem:
        return select_version(self.profiles, today)
