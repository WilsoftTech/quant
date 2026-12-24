"""The profitability gate (Phase 03A, docs/decisions/0012). The ONLY code that yields net P&L.

:func:`assess_cycle` checks every precondition for a net figure and, only when all of them hold,
computes the projection. A caller therefore receives either a PASSED gate *with* a projection or
a BLOCKED gate *with* the reasons, never a number that skipped a check. API, dashboard, ranking,
alerts and any later AI feature consume this result; none of them may compute a net figure.

Every result is **projected**: it describes what would happen if both orders filled at the
observed prices. Nothing in this system observes a completed trade, so nothing is *realized*.

Arithmetic (docs/architecture/FINANCIAL_PRECISION.md §9): Decimal only, inside
``financial_context()``; what the user pays rounds up, what they receive rounds down.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from enum import StrEnum
from functools import cached_property
from typing import Final, Literal, cast

from pydantic import Field, model_validator

from app.domain.costs import (
    REQUIRED_SERVICES,
    CostBook,
    CostModel,
    CostProblem,
    Deduction,
    ProfileVersion,
    RouteAction,
    RouteStep,
    SettlementOutcome,
    SettlementProfile,
    SettlementRoute,
    TariffService,
    TariffVersion,
)
from app.domain.precision import (
    RATIO_STORAGE_SCALE,
    SettlementSide,
    financial_context,
    quantize,
    round_crypto,
    round_fiat,
)
from app.domain.provider import DataMode, FreshnessState

#: Asset-denominated charges round up at this scale before they reduce the sellable quantity.
ASSET_FEE_SCALE: Final = 8


class P2PRole(StrEnum):
    TAKER = "TAKER"  # answers someone's advertisement (what the engine evaluates)
    MAKER = "MAKER"  # posts the advertisement


class PnlBasis(StrEnum):
    PROJECTED = "PROJECTED"
    REALIZED = "REALIZED"  # reserved for reconciled trades (Phase 07); nothing produces it


class BlockerCode(StrEnum):
    # market data
    SIMULATED_DATA = "SIMULATED_DATA"
    DATA_NOT_FRESH = "DATA_NOT_FRESH"
    NOT_CURRENT = "NOT_CURRENT"
    # realism of the trade
    TRADE_LIMITS_UNVERIFIED = "TRADE_LIMITS_UNVERIFIED"
    INSUFFICIENT_LIQUIDITY = "INSUFFICIENT_LIQUIDITY"
    COUNTERPARTY_HISTORY = "COUNTERPARTY_HISTORY"
    BELOW_MINIMUM_ORDER = "BELOW_MINIMUM_ORDER"
    INSUFFICIENT_CAPITAL = "INSUFFICIENT_CAPITAL"
    INSUFFICIENT_BALANCE = "INSUFFICIENT_BALANCE"
    # costs
    COST_DATA_UNAVAILABLE = "COST_DATA_UNAVAILABLE"
    COSTS_CHANGED = "COSTS_CHANGED"
    PROFILE_MISSING = "PROFILE_MISSING"
    PROFILE_NOT_APPROVED = "PROFILE_NOT_APPROVED"
    ROUTE_MISSING = "ROUTE_MISSING"
    FEE_MISSING = "FEE_MISSING"
    TARIFF_UNVERIFIED = "TARIFF_UNVERIFIED"
    TARIFF_CHANGED = "TARIFF_CHANGED"
    TARIFF_NOT_EFFECTIVE = "TARIFF_NOT_EFFECTIVE"
    TARIFF_CONTRADICTORY = "TARIFF_CONTRADICTORY"
    TARIFF_MISMATCH = "TARIFF_MISMATCH"
    AMOUNT_OUTSIDE_BRACKETS = "AMOUNT_OUTSIDE_BRACKETS"


class Blocker(CostModel):
    code: BlockerCode
    #: What is missing: a tariff key, a rail pair or a trade property.
    subject: str = Field(min_length=1, max_length=200)
    message: str = Field(min_length=1, max_length=500)


class TariffRef(CostModel):
    """Exactly which immutable tariff version produced a number."""

    key: str
    version: int
    content_sha256: str


class GateStatus(StrEnum):
    PASSED = "PASSED"
    BLOCKED = "BLOCKED"


class ProfitGate(CostModel):
    status: GateStatus
    checked_on: date | None
    blockers: tuple[Blocker, ...] = ()
    tariffs: tuple[TariffRef, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> ProfitGate:
        if (self.status is GateStatus.PASSED) is bool(self.blockers):
            raise ValueError("a gate is PASSED exactly when nothing blocks it")
        if self.status is GateStatus.PASSED and not self.tariffs:
            raise ValueError("a PASSED gate names the tariffs it relied on")
        return self

    @property
    def passed(self) -> bool:
        return self.status is GateStatus.PASSED


def blocked(
    blockers: Iterable[Blocker], checked_on: date | None, tariffs: tuple[TariffRef, ...] = ()
) -> ProfitGate:
    unique = tuple(dict.fromkeys(blockers))
    return ProfitGate(
        status=GateStatus.BLOCKED, checked_on=checked_on, blockers=unique, tariffs=tariffs
    )


#: Gate of a stored evaluation that predates the gate itself (Phase 03 rows).
LEGACY_GATE: Final = blocked(
    [
        Blocker(
            code=BlockerCode.COST_DATA_UNAVAILABLE,
            subject="evaluation",
            message="Evaluated before tariff verification existed.",
        )
    ],
    None,
)


class LineKind(StrEnum):
    CHARGE = "CHARGE"
    TAX = "TAX"
    ROUNDING = "ROUNDING"  # value lost because quantities only trade in whole steps
    ASSUMPTION = "ASSUMPTION"  # an operator buffer, not a charge anyone levies


class ProjectionLine(CostModel):
    kind: LineKind
    code: str
    description: str
    rail: str | None = None
    #: Effect on the result in the pair's fiat.
    amount: Decimal = Field(ge=0)
    #: What is actually charged, in its own currency (differs for exchange fees in USDT).
    charged: Decimal | None = Field(default=None, ge=0)
    charged_currency: str | None = None
    tariff: TariffRef | None = None


class NetProjection(CostModel):
    basis: Literal[PnlBasis.PROJECTED] = PnlBasis.PROJECTED
    lines: tuple[ProjectionLine, ...]
    asset_received: Decimal
    asset_sold: Decimal
    fiat_paid: Decimal
    fiat_received: Decimal
    cash_withdrawn: Decimal
    balance_retained: Decimal
    total_costs: Decimal
    total_buffers: Decimal
    net_profit: Decimal
    net_return_ratio: Decimal
    capital_required: Decimal


class CycleFacts(CostModel):
    """What the market and the candidate trade look like. Contains no cost information."""

    data_mode: DataMode
    freshness: FreshnessState
    asset: str
    fiat: str
    fiat_minor_units: int
    asset_scale: int
    buy_rail: str
    sell_rail: str
    buy_price: Decimal = Field(gt=0)
    sell_price: Decimal = Field(gt=0)
    quantity: Decimal = Field(gt=0)
    buy_available: Decimal
    sell_available: Decimal
    #: Smallest quantity the sell advertisement accepts.
    sell_minimum: Decimal
    limits_verified: bool
    counterparty_orders: tuple[int | None, int | None]


# ----------------------------------------------------------------------------------------
# Costs as they apply on one day
# ----------------------------------------------------------------------------------------

_PROBLEMS: Final[dict[CostProblem, tuple[BlockerCode, str]]] = {
    CostProblem.MISSING: (BlockerCode.FEE_MISSING, "is not recorded"),
    CostProblem.PENDING_VERIFICATION: (
        BlockerCode.TARIFF_UNVERIFIED,
        "is waiting for verification",
    ),
    CostProblem.REJECTED: (BlockerCode.TARIFF_UNVERIFIED, "was rejected in review"),
    CostProblem.CHANGE_PENDING: (
        BlockerCode.TARIFF_CHANGED,
        "has a newer version that nobody has reviewed",
    ),
    CostProblem.NOT_YET_EFFECTIVE: (BlockerCode.TARIFF_NOT_EFFECTIVE, "does not apply yet"),
    CostProblem.EXPIRED: (BlockerCode.TARIFF_NOT_EFFECTIVE, "has expired"),
    CostProblem.REVERIFY: (
        BlockerCode.TARIFF_NOT_EFFECTIVE,
        "was verified too long ago and must be checked again",
    ),
    CostProblem.CONTRADICTORY: (
        BlockerCode.TARIFF_CONTRADICTORY,
        "has several verified versions for the same date",
    ),
}


def ref(version: TariffVersion) -> TariffRef:
    return TariffRef(
        key=version.content.key, version=version.version, content_sha256=version.content_sha256
    )


class ResolvedCosts:
    """A cost book as of one day. ``max_age`` guards against a copy that stopped refreshing."""

    def __init__(
        self,
        book: CostBook | None,
        today: date,
        *,
        now: datetime | None = None,
        max_age: timedelta | None = None,
    ) -> None:
        self.book = book
        self.today = today
        self._cache: dict[str, TariffVersion | CostProblem] = {}
        #: Plans and bounds per rail pair: a scan asks for the same few thousands of times.
        self.memo: dict[tuple[object, ...], object] = {}
        self._book_problem: Blocker | None = None
        if book is None:
            self._book_problem = Blocker(
                code=BlockerCode.COST_DATA_UNAVAILABLE,
                subject="tariffs",
                message="Tariffs are not loaded: the database is missing or unreachable.",
            )
        elif now is not None and max_age is not None and now - book.loaded_at > max_age:
            self._book_problem = Blocker(
                code=BlockerCode.COST_DATA_UNAVAILABLE,
                subject="tariffs",
                message="The loaded tariffs are out of date: a revocation could be missed.",
            )
        self._profile: ProfileVersion | CostProblem = (
            book.profile(today) if book is not None else CostProblem.MISSING
        )

    def tariff(self, key: str) -> TariffVersion | CostProblem:
        if key not in self._cache:
            self._cache[key] = (
                self.book.tariff(key, self.today) if self.book else CostProblem.MISSING
            )
        return self._cache[key]

    @property
    def profile_version(self) -> ProfileVersion | None:
        """The approved settlement profile, or None."""

        if self._book_problem is not None or isinstance(self._profile, CostProblem):
            return None
        return self._profile

    @property
    def profile(self) -> SettlementProfile | None:
        version = self.profile_version
        return version.content if version is not None else None

    def profile_blocker(self) -> Blocker | None:
        if self._book_problem is not None:
            return self._book_problem
        if self._profile is CostProblem.MISSING:
            return Blocker(
                code=BlockerCode.PROFILE_MISSING,
                subject="settlement profile",
                message="No settlement profile states your routes, limits and safety buffers.",
            )
        if isinstance(self._profile, CostProblem):
            return Blocker(
                code=BlockerCode.PROFILE_NOT_APPROVED,
                subject="settlement profile",
                message=f"The settlement profile {_PROBLEMS[self._profile][1]}.",
            )
        return None

    def composition(self) -> tuple[TariffRef, ...]:
        """Every usable tariff version the approved profile names."""

        profile = self.profile
        if profile is None:
            return ()
        p2p = profile.p2p
        keys = {k for k in (p2p.buy_taker, p2p.sell_taker, p2p.buy_maker, p2p.sell_maker) if k}
        keys |= {k for route in profile.routes for step in route.steps for k in step.tariffs}
        found = (self.tariff(k) for k in sorted(keys))
        return tuple(ref(t) for t in found if not isinstance(t, CostProblem))

    @cached_property
    def fingerprint(self) -> str | None:
        """Identifies the approved profile plus the tariff versions behind it."""

        version = self.profile_version
        if version is None:
            return None
        parts = [version.content_sha256]
        parts += [f"{r.key}@{r.version}:{r.content_sha256}" for r in self.composition()]
        return hashlib.sha256("\n".join(parts).encode()).hexdigest()


# ----------------------------------------------------------------------------------------
# Which charges a cycle needs, and whether each one is usable
# ----------------------------------------------------------------------------------------

_BUY_ORDER: Final = -2
_SELL_ORDER: Final = -1
_PAY_STEP: Final = 0


class _Need(CostModel):
    """One required charge: a tariff key and what that tariff must be."""

    key: str | None
    services: frozenset[TariffService]
    rail: str | None
    where: str
    step: int  # _BUY_ORDER, _SELL_ORDER, otherwise the index of the route step


_ACTION_TEXT: Final = {
    RouteAction.PAY_SELLER: "paying the seller",
    RouteAction.RECEIVE_PAYMENT: "receiving the buyer's payment",
    RouteAction.MOVE_FUNDS: "moving the proceeds",
    RouteAction.CASH_WITHDRAWAL: "withdrawing cash",
}


def _step_text(step: RouteStep) -> str:
    return f"{_ACTION_TEXT[step.action]} on {step.rail}"


def _step_needs(costs: ResolvedCosts, index: int, step: RouteStep) -> list[_Need]:
    text = _step_text(step)
    groups = list(REQUIRED_SERVICES[step.action])
    rails: list[str | None] = [step.rail, step.to_rail]
    if step.action is RouteAction.CASH_WITHDRAWAL:
        rails = [step.rail, step.rail]
        first = costs.tariff(step.tariffs[0])
        fee = None if isinstance(first, CostProblem) else first.content
        # The tax is its own charge unless the verified fee says it already contains it. With an
        # unusable fee we cannot tell, so the tax stays required.
        if fee is None or (
            fee.service is TariffService.AGENT_WITHDRAWAL and fee.tax_inclusive is not True
        ):
            groups.append(frozenset({TariffService.WITHDRAWAL_TAX}))
    needs = [
        _Need(
            key=step.tariffs[i] if i < len(step.tariffs) else None,
            services=services,
            rail=rails[i],
            where=text,
            step=index,
        )
        for i, services in enumerate(groups)
    ]
    # A charge the step does not need would be counted twice (e.g. tax on top of an inclusive fee).
    needs += [
        _Need(key=key, services=frozenset(), rail=step.rail, where=text, step=index)
        for key in step.tariffs[len(groups) :]
    ]
    return needs


def _needs(
    costs: ResolvedCosts,
    profile: SettlementProfile,
    route: SettlementRoute,
    roles: tuple[P2PRole, P2PRole],
) -> list[_Need]:
    p2p = profile.p2p
    keys = {
        (_BUY_ORDER, P2PRole.TAKER): p2p.buy_taker,
        (_BUY_ORDER, P2PRole.MAKER): p2p.buy_maker,
        (_SELL_ORDER, P2PRole.TAKER): p2p.sell_taker,
        (_SELL_ORDER, P2PRole.MAKER): p2p.sell_maker,
    }
    needs = [
        _Need(
            key=keys[order, role],
            services=frozenset(
                {TariffService.P2P_TAKER if role is P2PRole.TAKER else TariffService.P2P_MAKER}
            ),
            rail=None,
            where=f"the P2P {name} order ({role.value.lower()})",
            step=order,
        )
        for order, name, role in (
            (_BUY_ORDER, "buy", roles[0]),
            (_SELL_ORDER, "sell", roles[1]),
        )
    ]
    for index, step in enumerate(route.steps):
        needs.extend(_step_needs(costs, index, step))
    return needs


def _mismatch(need: _Need, version: TariffVersion, asset: str, fiat: str) -> str | None:
    """Why a verified tariff cannot price this need, or None."""

    tariff = version.content
    if not need.services:
        return "is not a separate charge here: counting it would count a cost twice"
    if tariff.service not in need.services:
        return f"prices {tariff.service.value}, not this step"
    if tariff.payment_method_id != need.rail:
        return f"belongs to {tariff.payment_method_id or 'the exchange'}, not {need.rail}"
    # Exchange fees are taken in the traded asset, rail charges in the pair's fiat. Another
    # currency (USD is not USDT) would need a verified exchange rate nobody has supplied.
    expected = asset if need.rail is None else fiat
    if (tariff.fee_currency, tariff.amount_currency) != (expected, expected):
        return (
            f"is charged in {tariff.fee_currency} on {tariff.amount_currency} amounts; "
            f"this step needs {expected}"
        )
    if need.step == _BUY_ORDER and tariff.deduction is not Deduction.DEDUCTED_FROM_AMOUNT:
        return "must be deducted from the purchased asset"
    if need.step == _SELL_ORDER and tariff.deduction is not Deduction.ADDED_TO_DEBIT:
        return "must be charged on top of the quantity sold"
    if need.step == _PAY_STEP and tariff.deduction is not Deduction.ADDED_TO_DEBIT:
        return "would reduce what the seller receives, so the order would be underpaid"
    return None


def _resolve(costs: ResolvedCosts, need: _Need, asset: str, fiat: str) -> TariffVersion | Blocker:
    if need.key is None:
        wanted = " or ".join(sorted(s.value for s in need.services))
        return Blocker(
            code=BlockerCode.FEE_MISSING,
            subject=need.where,
            message=f"The settlement profile names no {wanted} tariff for {need.where}.",
        )
    found = costs.tariff(need.key)
    if isinstance(found, CostProblem):
        code, text = _PROBLEMS[found]
        return Blocker(
            code=code, subject=need.key, message=f"Tariff {need.key} for {need.where} {text}."
        )
    problem = _mismatch(need, found, asset, fiat)
    if problem is not None:
        return Blocker(
            code=BlockerCode.TARIFF_MISMATCH,
            subject=need.key,
            message=f"Tariff {need.key} for {need.where} {problem}.",
        )
    return found


def tariff_blocker(costs: ResolvedCosts, key: str) -> Blocker | None:
    """Why no version of this tariff can be used today, or None when one can."""

    found = costs.tariff(key)
    if not isinstance(found, CostProblem):
        return None
    code, text = _PROBLEMS[found]
    return Blocker(code=code, subject=key, message=f"Tariff {key} {text}.")


class _Plan:
    """The verified tariffs of one route, by step index."""

    def __init__(
        self,
        profile: SettlementProfile,
        route: SettlementRoute,
        tariffs: dict[int, list[TariffVersion]],
    ) -> None:
        self.profile = profile
        self.route = route
        self.tariffs = tariffs

    @property
    def refs(self) -> tuple[TariffRef, ...]:
        flat = (ref(t) for group in self.tariffs.values() for t in group)
        return tuple(dict.fromkeys(flat))


TAKERS: Final = (P2PRole.TAKER, P2PRole.TAKER)


def _plan(
    costs: ResolvedCosts,
    buy_rail: str,
    sell_rail: str,
    asset: str,
    fiat: str,
    roles: tuple[P2PRole, P2PRole] = TAKERS,
) -> tuple[_Plan | None, list[Blocker]]:
    """Resolve every charge of a rail pair. A plan exists only when nothing is missing."""

    key = ("plan", buy_rail, sell_rail, asset, fiat, roles)
    if key not in costs.memo:
        costs.memo[key] = _build_plan(costs, buy_rail, sell_rail, asset, fiat, roles)
    plan, blockers = cast(tuple[_Plan | None, list[Blocker]], costs.memo[key])
    return plan, list(blockers)


def _build_plan(
    costs: ResolvedCosts,
    buy_rail: str,
    sell_rail: str,
    asset: str,
    fiat: str,
    roles: tuple[P2PRole, P2PRole],
) -> tuple[_Plan | None, list[Blocker]]:
    blocker = costs.profile_blocker()
    profile = costs.profile
    if blocker is not None or profile is None:
        return None, [blocker] if blocker is not None else []
    if (profile.asset, profile.fiat) != (asset, fiat):
        return None, [
            Blocker(
                code=BlockerCode.PROFILE_MISSING,
                subject=f"{asset}/{fiat}",
                message=f"The settlement profile is for {profile.asset}/{profile.fiat}.",
            )
        ]
    route = profile.route(buy_rail, sell_rail)
    if route is None:
        pair = f"{buy_rail} -> {sell_rail}"
        return None, [
            Blocker(
                code=BlockerCode.ROUTE_MISSING,
                subject=pair,
                message=f"The settlement profile states no route for {pair}.",
            )
        ]
    blockers: list[Blocker] = []
    tariffs: dict[int, list[TariffVersion]] = {}
    for need in _needs(costs, profile, route, roles):
        found = _resolve(costs, need, asset, fiat)
        if isinstance(found, Blocker):
            blockers.append(found)
        else:
            tariffs.setdefault(need.step, []).append(found)
    if blockers:
        return None, list(dict.fromkeys(blockers))
    return _Plan(profile, route, tariffs), []


def cost_blockers(
    costs: ResolvedCosts, buy_rail: str, sell_rail: str, *, asset: str, fiat: str
) -> list[Blocker]:
    """What still blocks a net figure on this rail pair, apart from the market itself."""

    plan, blockers = _plan(costs, buy_rail, sell_rail, asset, fiat)
    if plan is None and not blockers:  # pragma: no cover - _plan always explains itself
        raise AssertionError("a missing plan needs a reason")
    return blockers


# ----------------------------------------------------------------------------------------
# Arithmetic (only reachable with a complete plan)
# ----------------------------------------------------------------------------------------


class _CannotProjectError(Exception):
    def __init__(self, blocker: Blocker) -> None:
        super().__init__(blocker.message)
        self.blocker = blocker


def _raw_charge(version: TariffVersion, amount: Decimal) -> Decimal:
    tariff = version.content
    bracket = tariff.bracket_for(amount)
    if bracket is None:
        raise _CannotProjectError(
            Blocker(
                code=BlockerCode.AMOUNT_OUTSIDE_BRACKETS,
                subject=tariff.key,
                message=(
                    f"Tariff {tariff.key} publishes no charge for "
                    f"{amount:f} {tariff.amount_currency}."
                ),
            )
        )
    return bracket.charge(amount)


def _fiat_charge(version: TariffVersion, amount: Decimal, minor_units: int) -> Decimal:
    return round_fiat(_raw_charge(version, amount), minor_units, SettlementSide.PAY)


def _asset_charge(version: TariffVersion, amount: Decimal) -> Decimal:
    return round_crypto(_raw_charge(version, amount), ASSET_FEE_SCALE, SettlementSide.PAY)


def _largest_sale(version: TariffVersion, received: Decimal, scale: int) -> Decimal | None:
    """The most, in whole venue steps, that can be sold while ``received`` also covers its fee.

    Within one bracket ``s + fee(s)`` only grows with ``s``, so each bracket is searched on its own
    and the best of them is kept. None when no positive amount fits.
    """

    step = Decimal(1).scaleb(-scale)
    sellable = quantize(received, scale, ROUND_FLOOR)
    best: Decimal | None = None
    with financial_context():
        for bracket in version.content.brackets:
            low = max(quantize(bracket.min_amount, scale, ROUND_CEILING), step)
            high = sellable
            if bracket.max_amount is not None:
                high = min(high, quantize(bracket.max_amount, scale, ROUND_FLOOR))
            if high < low:
                continue

            def fits(amount: Decimal) -> bool:
                return amount + _asset_charge(version, amount) <= received

            if not fits(low):
                continue
            first, last = 0, int((high - low) / step)
            while first < last:  # largest number of extra steps that still fits
                middle = (first + last + 1) // 2
                if fits(low + middle * step):
                    first = middle
                else:
                    last = middle - 1
            found = low + first * step
            best = found if best is None or found > best else best
    return best


def _too_small(subject: str) -> _CannotProjectError:
    return _CannotProjectError(
        Blocker(
            code=BlockerCode.INSUFFICIENT_BALANCE,
            subject=subject,
            message=f"The balance does not cover the charges of {subject}.",
        )
    )


def _affordable(balance: Decimal, added: list[TariffVersion], minor: int, subject: str) -> Decimal:
    """An amount ``balance`` covers together with the charges that come on top of it."""

    with financial_context():
        amount = balance - sum((_fiat_charge(t, balance, minor) for t in added), Decimal(0))
        if amount <= 0:
            raise _too_small(subject)
        total = amount + sum((_fiat_charge(t, amount, minor) for t in added), Decimal(0))
    if total > balance:  # only possible when a smaller amount costs more
        raise _too_small(subject)
    return amount


class _Ledger:
    """Follows the money along the route and records one line per charge."""

    def __init__(self, facts: CycleFacts) -> None:
        self.facts = facts
        self.lines: list[ProjectionLine] = []
        #: (tariff key, amount it was charged on, charge), in the order the money moved.
        self.priced: list[tuple[str, Decimal, Decimal]] = []

    def proceeds(self, quantity: Decimal) -> Decimal:
        with financial_context():
            value = quantity * self.facts.sell_price
        return round_fiat(value, self.facts.fiat_minor_units, SettlementSide.RECEIVE)

    def charge(self, version: TariffVersion, amount: Decimal, rail: str) -> Decimal:
        fee = _fiat_charge(version, amount, self.facts.fiat_minor_units)
        tariff = version.content
        self.priced.append((tariff.key, amount, fee))
        self.lines.append(
            ProjectionLine(
                kind=LineKind.TAX
                if tariff.service is TariffService.WITHDRAWAL_TAX
                else LineKind.CHARGE,
                code=tariff.service.value,
                description=tariff.description,
                rail=rail,
                amount=fee,
                charged=fee,
                charged_currency=self.facts.fiat,
                tariff=ref(version),
            )
        )
        return fee

    def exchange_fee(
        self, version: TariffVersion, order: str, basis: Decimal, charged: Decimal, effect: Decimal
    ) -> None:
        tariff = version.content
        self.priced.append((tariff.key, basis, charged))
        self.lines.append(
            ProjectionLine(
                kind=LineKind.CHARGE,
                code=tariff.service.value,
                description=f"{tariff.description} ({order} order)",
                amount=effect,
                charged=charged,
                charged_currency=self.facts.asset,
                tariff=ref(version),
            )
        )

    def total(self, *, buffers: bool) -> Decimal:
        with financial_context():
            return sum(
                (x.amount for x in self.lines if (x.kind is LineKind.ASSUMPTION) is buffers),
                Decimal(0),
            )


def _trade_asset(ledger: _Ledger, plan: _Plan) -> tuple[Decimal, Decimal, Decimal]:
    """Buy, pay the exchange fees in the asset, sell the rest. Returns (received, sold, fiat)."""

    facts = ledger.facts
    (buy_tariff,), (sell_tariff,) = plan.tariffs[_BUY_ORDER], plan.tariffs[_SELL_ORDER]
    with financial_context():
        buy_fee = _asset_charge(buy_tariff, facts.quantity)
        received = facts.quantity - buy_fee
        sellable = quantize(received, facts.asset_scale, ROUND_FLOOR)
        if sellable <= 0:
            raise _too_small("the P2P buy order")
        _asset_charge(sell_tariff, sellable)  # no published fee for the whole balance blocks
        sold = _largest_sale(sell_tariff, received, facts.asset_scale)
        if sold is None:
            raise _too_small("the P2P sell order")
        sell_fee = _asset_charge(sell_tariff, sold)
        remainder = received - sold - sell_fee
        if remainder < 0:  # only possible when a smaller order costs more
            raise _too_small("the P2P sell order")
        # Proceeds lost at each step from the traded quantity down to the quantity really sold.
        # The differences telescope: together they are exactly the proceeds that went missing.
        full = ledger.proceeds(facts.quantity)
        after_buy = ledger.proceeds(received)
        after_sell = ledger.proceeds(received - sell_fee)
        fiat = ledger.proceeds(sold)
        ledger.exchange_fee(buy_tariff, "buy", facts.quantity, buy_fee, full - after_buy)
        ledger.exchange_fee(sell_tariff, "sell", sold, sell_fee, after_buy - after_sell)
        ledger.lines.append(
            ProjectionLine(
                kind=LineKind.ROUNDING,
                code="UNSOLD_REMAINDER",
                description=f"{facts.asset} left over because orders use whole steps",
                amount=after_sell - fiat,
                charged=remainder,
                charged_currency=facts.asset,
            )
        )
    return received, sold, fiat


def _settle(ledger: _Ledger, plan: _Plan, balance: Decimal) -> tuple[Decimal, Decimal]:
    """Follow the proceeds along the stated route. Returns (cash withdrawn, balance retained)."""

    minor = ledger.facts.fiat_minor_units
    retained, cash = Decimal(0), Decimal(0)
    with financial_context():
        for index, step in enumerate(plan.route.steps[1:], start=1):
            tariffs, text = plan.tariffs[index], _step_text(step)
            if step.action is RouteAction.RECEIVE_PAYMENT:
                balance -= ledger.charge(tariffs[0], balance, step.rail)
            else:
                moving = step.action is RouteAction.MOVE_FUNDS
                outgoing = tariffs[:1] if moving else tariffs
                added = [t for t in outgoing if t.content.deduction is Deduction.ADDED_TO_DEBIT]
                amount = _affordable(balance, added, minor, text)
                left_behind, arriving = balance - amount, amount
                for tariff in outgoing:
                    fee = ledger.charge(tariff, amount, step.rail)
                    if tariff in added:
                        left_behind -= fee
                    else:
                        arriving -= fee
                retained += left_behind
                if moving:
                    balance = arriving - ledger.charge(
                        tariffs[1], arriving, step.to_rail or step.rail
                    )
                else:
                    cash, balance = arriving, Decimal(0)
            if balance + cash <= 0:
                raise _too_small(text)
    return cash, retained + balance


def _project(facts: CycleFacts, plan: _Plan, ledger: _Ledger | None = None) -> NetProjection:
    minor, ledger = facts.fiat_minor_units, ledger or _Ledger(facts)
    with financial_context():
        fiat_paid = round_fiat(facts.quantity * facts.buy_price, minor, SettlementSide.PAY)
        received, sold, fiat_received = _trade_asset(ledger, plan)
        capital = fiat_paid + ledger.charge(
            plan.tariffs[_PAY_STEP][0], fiat_paid, plan.route.buy_rail
        )
        cash, retained = _settle(ledger, plan, fiat_received)

        buffers = plan.profile.buffers
        assumptions = (
            (
                "SLIPPAGE",
                "Price movement before the sell order fills",
                buffers.slippage_ratio * fiat_received,
            ),
            ("RISK", "Everything the model does not see", buffers.risk_ratio * fiat_paid),
            ("FIXED", "Fixed allowance per cycle", buffers.fixed),
        )
        for code, text, amount in assumptions:
            ledger.lines.append(
                ProjectionLine(
                    kind=LineKind.ASSUMPTION,
                    code=f"BUFFER_{code}",
                    description=text,
                    amount=round_fiat(amount, minor, SettlementSide.PAY),
                )
            )

        costs, total_buffers = ledger.total(buffers=False), ledger.total(buffers=True)
        net = cash + retained - capital - total_buffers
        # Two independent routes to the same number: following the money, and gross minus lines.
        if net != ledger.proceeds(facts.quantity) - fiat_paid - costs - total_buffers:
            raise ArithmeticError("the cost lines do not explain the projected result")
        return NetProjection(
            lines=tuple(ledger.lines),
            asset_received=received,
            asset_sold=sold,
            fiat_paid=fiat_paid,
            fiat_received=fiat_received,
            cash_withdrawn=cash,
            balance_retained=retained,
            total_costs=costs,
            total_buffers=total_buffers,
            net_profit=net,
            net_return_ratio=quantize(net / capital, RATIO_STORAGE_SCALE, ROUND_FLOOR),
            capital_required=capital,
        )


# ----------------------------------------------------------------------------------------
# The gate
# ----------------------------------------------------------------------------------------


def _data_blockers(data_mode: DataMode, freshness: FreshnessState) -> list[Blocker]:
    if data_mode is not DataMode.LIVE or freshness is FreshnessState.MOCK:
        return [
            Blocker(
                code=BlockerCode.SIMULATED_DATA,
                subject="market data",
                message="Simulated prices can never support a verified profit.",
            )
        ]
    if freshness is not FreshnessState.LIVE:
        return [
            Blocker(
                code=BlockerCode.DATA_NOT_FRESH,
                subject="market data",
                message="The advertisements behind this cycle are no longer fresh.",
            )
        ]
    return []


def _trade_blockers(facts: CycleFacts, profile: SettlementProfile) -> list[Blocker]:
    found: list[Blocker] = []
    if not (facts.limits_verified or profile.accept_unverified_ad_limits):
        found.append(
            Blocker(
                code=BlockerCode.TRADE_LIMITS_UNVERIFIED,
                subject="advertisement limits",
                message="The unit of ad limits is undocumented and you have not accepted that.",
            )
        )
    for leg, available, orders in (
        ("buy", facts.buy_available, facts.counterparty_orders[0]),
        ("sell", facts.sell_available, facts.counterparty_orders[1]),
    ):
        with financial_context():
            realistic = available * profile.max_ad_share
        if facts.quantity > realistic:
            found.append(
                Blocker(
                    code=BlockerCode.INSUFFICIENT_LIQUIDITY,
                    subject=f"{leg} advertisement",
                    message=f"The size exceeds the share of the {leg} ad you call realistic.",
                )
            )
        if orders is None or orders < profile.min_counterparty_orders:
            found.append(
                Blocker(
                    code=BlockerCode.COUNTERPARTY_HISTORY,
                    subject=f"{leg} counterparty",
                    message=f"The {leg} counterparty has too few known orders in 30 days.",
                )
            )
    return found


def assess_cycle(
    facts: CycleFacts, costs: ResolvedCosts
) -> tuple[ProfitGate, NetProjection | None]:
    """Decide whether a net figure may exist for this cycle and, only then, compute it."""

    blockers = _data_blockers(facts.data_mode, facts.freshness)
    plan, missing = _plan(costs, facts.buy_rail, facts.sell_rail, facts.asset, facts.fiat)
    blockers += missing
    if costs.profile is not None:
        blockers += _trade_blockers(facts, costs.profile)
    if plan is None or blockers:
        return blocked(blockers, costs.today), None
    try:
        projection = _project(facts, plan)
    except _CannotProjectError as exc:
        return blocked([exc.blocker], costs.today, plan.refs), None
    if projection.asset_sold < facts.sell_minimum:
        blockers.append(
            Blocker(
                code=BlockerCode.BELOW_MINIMUM_ORDER,
                subject="sell advertisement",
                message="After fees, less is left than the sell ad accepts as a minimum.",
            )
        )
    if projection.capital_required > plan.profile.capital_ceiling:
        blockers.append(
            Blocker(
                code=BlockerCode.INSUFFICIENT_CAPITAL,
                subject="capital",
                message="The payment plus its charge exceeds your capital ceiling.",
            )
        )
    if blockers:
        return blocked(blockers, costs.today, plan.refs), None
    gate = ProfitGate(status=GateStatus.PASSED, checked_on=costs.today, tariffs=plan.refs)
    return gate, projection


def recheck(
    gate: ProfitGate,
    costs: ResolvedCosts,
    *,
    data_mode: DataMode,
    freshness: FreshnessState,
    is_open: bool,
    fingerprint: str | None,
) -> ProfitGate:
    """Apply the gate again when a result is read.

    Time passes between evaluation and display: data goes stale, a tariff is revoked or expires.
    A blocked result stays blocked. A passed one is withdrawn as soon as any reason appears.
    """

    if not gate.passed:
        return gate
    blockers: list[Blocker] = []
    if not is_open:
        blockers.append(
            Blocker(
                code=BlockerCode.NOT_CURRENT,
                subject="opportunity",
                message="This opportunity has ended: its projection no longer applies.",
            )
        )
    blockers += _data_blockers(data_mode, freshness)
    profile_problem = costs.profile_blocker()
    if profile_problem is not None:
        blockers.append(profile_problem)
    elif fingerprint is None or costs.fingerprint != fingerprint:
        blockers.append(
            Blocker(
                code=BlockerCode.COSTS_CHANGED,
                subject="tariffs",
                message="A tariff or the settlement profile changed after this evaluation.",
            )
        )
    return blocked(blockers, costs.today, gate.tariffs) if blockers else gate


# ----------------------------------------------------------------------------------------
# Execution friction of simulated cycles (Phase 06, docs/decisions/0016)
# ----------------------------------------------------------------------------------------


def sending_charge(projection: NetProjection) -> Decimal:
    """The charge for paying the seller: what a cycle loses when its order times out."""

    with financial_context():
        return projection.capital_required - projection.fiat_paid


def net_after_friction(projection: NetProjection | None, friction: Iterable[Decimal]) -> Decimal:
    """A simulated (PAPER) result: the projected net figure of a cycle that sold, or zero for
    one that did not, less the execution costs the simulation assumes. Never REALIZED."""

    with financial_context():
        base = projection.net_profit if projection is not None else Decimal(0)
        return base - sum(friction, Decimal(0))


# ----------------------------------------------------------------------------------------
# Sizing help and the cost simulator (neither yields a net figure)
# ----------------------------------------------------------------------------------------


class CostBounds(CostModel):
    """Fiat amounts beyond which verified costs or capital do not reach. None: no known bound."""

    max_payment: Decimal | None = None
    payment_limited_by_capital: bool = False
    max_proceeds: Decimal | None = None
    max_ad_share: Decimal = Decimal(1)
    #: Settlement time of the whole route. None: unknown.
    minutes: int | None = None


def cost_bounds(
    costs: ResolvedCosts, buy_rail: str, sell_rail: str, *, asset: str, fiat: str, minor_units: int
) -> CostBounds:
    """Bounds the approved costs put on the size, so an affordable size is evaluated."""

    key = ("bounds", buy_rail, sell_rail, asset, fiat, minor_units)
    if key not in costs.memo:
        costs.memo[key] = _build_bounds(costs, buy_rail, sell_rail, asset, fiat, minor_units)
    return cast(CostBounds, costs.memo[key])


def _build_bounds(
    costs: ResolvedCosts, buy_rail: str, sell_rail: str, asset: str, fiat: str, minor_units: int
) -> CostBounds:
    plan, _ = _plan(costs, buy_rail, sell_rail, asset, fiat)
    if plan is None:
        profile = costs.profile
        if profile is None:
            return CostBounds()
        if (profile.asset, profile.fiat) != (asset, fiat):
            return CostBounds(max_ad_share=profile.max_ad_share)
        # The approved capital still bounds the payment while a charge is unverified. Without
        # verified charges no room is left for them, and the gate keeps any net figure blocked.
        return CostBounds(
            max_payment=profile.capital_ceiling,
            payment_limited_by_capital=True,
            max_ad_share=profile.max_ad_share,
        )
    pay, ceiling = plan.tariffs[_PAY_STEP][0], plan.profile.capital_ceiling
    largest = pay.content.largest_amount
    max_payment = ceiling if largest is None else min(ceiling, largest)
    by_capital = max_payment == ceiling
    try:
        with financial_context():
            # Leave room for the sending charge, or the payment could never be afforded.
            affordable = ceiling - _fiat_charge(pay, max_payment, minor_units)
        if 0 < affordable < max_payment:
            max_payment, by_capital = affordable, True
    except _CannotProjectError:
        pass  # below the smallest bracket: the gate reports it
    tops = [
        t.content.largest_amount
        for index in range(1, len(plan.route.steps))
        for t in plan.tariffs[index]
    ]
    minutes = [step.minutes for step in plan.route.steps]
    known = [m for m in minutes if m is not None]
    return CostBounds(
        max_payment=max_payment,
        payment_limited_by_capital=by_capital,
        max_proceeds=min((t for t in tops if t is not None), default=None),
        max_ad_share=plan.profile.max_ad_share,
        minutes=sum(known) if len(known) == len(minutes) else None,
    )


class SimulatedCharge(CostModel):
    where: str
    tariff_key: str | None
    tariff_version: int | None
    #: False: shown for review only, and it blocks any net figure.
    verified: bool
    #: The amount the charge was looked up for.
    basis: Decimal
    basis_currency: str
    #: Null when the charge is unknown. An unknown charge is never shown as zero.
    charge: Decimal | None
    charge_currency: str | None


class CostSimulation(CostModel):
    """Costs of a route at hypothetical prices. Deliberately has no profit field."""

    outcome: SettlementOutcome | None
    charges: tuple[SimulatedCharge, ...]
    #: Fiat totals, present only when every charge is verified and applicable.
    total_costs: Decimal | None
    total_buffers: Decimal | None
    blockers: tuple[Blocker, ...]


def _price_for_review(
    version: TariffVersion | None, basis: Decimal, fiat_minor: int | None
) -> Decimal | None:
    if version is None:
        return None
    try:
        if fiat_minor is None:
            return _asset_charge(version, basis)
        return _fiat_charge(version, basis, fiat_minor)
    except _CannotProjectError:
        return None


def price_tariff(
    costs: ResolvedCosts, version: TariffVersion, *, quantity: Decimal, fiat_amount: Decimal,
    fiat_minor_units: int,
) -> SimulatedCharge:  # fmt: skip
    """What one tariff version alone charges, whatever its review status (which is shown)."""

    tariff = version.content
    exchange = tariff.payment_method_id is None
    basis = quantity if exchange else fiat_amount
    return SimulatedCharge(
        where=tariff.description,
        tariff_key=tariff.key,
        tariff_version=version.version,
        verified=costs.tariff(tariff.key) == version,
        basis=basis,
        basis_currency=tariff.amount_currency,
        charge=_price_for_review(version, basis, None if exchange else fiat_minor_units),
        charge_currency=tariff.fee_currency,
    )


def simulate_costs(
    facts: CycleFacts, costs: ResolvedCosts, *, roles: tuple[P2PRole, P2PRole] = TAKERS
) -> CostSimulation:
    """Price each step of the approved route at hypothetical prices.

    Unverified tariffs are shown and flagged so a reviewer sees their effect; totals appear only
    when every charge is verified.
    """

    minor, profile = facts.fiat_minor_units, costs.profile
    route = profile.route(facts.buy_rail, facts.sell_rail) if profile else None
    plan, blockers = _plan(costs, facts.buy_rail, facts.sell_rail, facts.asset, facts.fiat, roles)
    totals: NetProjection | None = None
    # With a complete plan each charge is shown as the projection really priced it: on the
    # quantity sold and on the balance at its step, so the charges add up to the total.
    priced: list[tuple[str, Decimal, Decimal]] = []
    if plan is not None:
        ledger = _Ledger(facts)
        try:
            totals = _project(facts, plan, ledger)
            priced = ledger.priced
        except _CannotProjectError as exc:
            blockers = [exc.blocker]
    charges: list[SimulatedCharge] = []
    if profile is not None and route is not None and costs.book is not None:
        with financial_context():
            paid = round_fiat(facts.quantity * facts.buy_price, minor, SettlementSide.PAY)
            received = round_fiat(facts.quantity * facts.sell_price, minor, SettlementSide.RECEIVE)
        for need in _needs(costs, profile, route, roles):
            usable = _resolve(costs, need, facts.asset, facts.fiat)
            versions = costs.book.tariffs.get(need.key or "", ())
            version = (
                usable
                if not isinstance(usable, Blocker)
                else max(versions, key=lambda v: v.version, default=None)
            )
            exchange = need.rail is None
            basis = facts.quantity if exchange else paid if need.step == _PAY_STEP else received
            charge = _price_for_review(version, basis, None if exchange else minor)
            # Each key's charges were priced in route order, which is also the order of _needs.
            match = next((i for i, item in enumerate(priced) if item[0] == need.key), None)
            if match is not None:
                _, basis, charge = priced.pop(match)
            charges.append(
                SimulatedCharge(
                    where=need.where,
                    tariff_key=need.key,
                    tariff_version=version.version if version else None,
                    verified=not isinstance(usable, Blocker),
                    basis=basis,
                    basis_currency=facts.asset if exchange else facts.fiat,
                    charge=charge,
                    charge_currency=version.content.fee_currency if version else None,
                )
            )
    return CostSimulation(
        outcome=route.outcome if route else None,
        charges=tuple(charges),
        total_costs=totals.total_costs if totals else None,
        total_buffers=totals.total_buffers if totals else None,
        blockers=tuple(blockers),
    )
