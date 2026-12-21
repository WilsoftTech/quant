"""Arbitrage opportunity evaluation (Phase 03, docs/decisions/0010).

An opportunity is one *cycle* on the P2P market of a single provider:

1. **Buy leg:** the user buys the asset from an advertiser's SELL ad (``USER_BUYS_ASSET``),
   paying fiat over rail A.
2. **Sell leg:** the user sells the same quantity into an advertiser's BUY ad
   (``USER_SELLS_ASSET``), receiving fiat over rail B.
3. **Cross-rail only:** the proceeds are moved back from rail B to rail A, where the cycle's
   capital started, so the cycle can be repeated.

Every number is ``Decimal`` and computed in :func:`financial_context`. Rounding happens only at
the boundaries and always against the user (docs/architecture/FINANCIAL_PRECISION.md §4):
fiat paid and every cost round **up**, fiat received rounds **down**, the traded quantity and
the return ratios round **down**. Rounding can therefore only reduce profit.

A cost that the cost profile does not state is UNKNOWN. Such a cycle is ``GROSS_ONLY``: it is
never called net profitable. Nothing in this module performs I/O or places an order.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from decimal import ROUND_FLOOR, Decimal
from enum import StrEnum
from typing import Final

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.domain.costs import CostProfile, FeeSchedule
from app.domain.currency import get_fiat_currency
from app.domain.ingestion import AdvertisementRecord
from app.domain.market import LimitUnit, TradeDirection, TradingPair
from app.domain.merchant import MerchantScore, score_merchant
from app.domain.precision import (
    RATIO_STORAGE_SCALE,
    SettlementSide,
    financial_context,
    quantize,
    round_fiat,
)
from app.domain.provider import DataMode

#: Binance P2P quotes and trades USDT with 2 decimals (docs/architecture/FINANCIAL_PRECISION.md).
P2P_ASSET_SCALE: Final = 2


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class OpportunityKind(StrEnum):
    SAME_RAIL = "SAME_RAIL"  # both legs settle on the same payment rail
    CROSS_RAIL = "CROSS_RAIL"  # different rails; proceeds are moved back to the buy rail


class Profitability(StrEnum):
    NET_PROFITABLE = "NET_PROFITABLE"  # every cost known, net profit above the threshold
    GROSS_ONLY = "GROSS_ONLY"  # positive before costs, but at least one cost is UNKNOWN
    NOT_PROFITABLE = "NOT_PROFITABLE"  # every cost known, net profit at or below the threshold


class SizeBound(StrEnum):
    """What limited the size of a cycle."""

    BUY_AD_QUANTITY = "BUY_AD_QUANTITY"
    SELL_AD_QUANTITY = "SELL_AD_QUANTITY"
    BUY_AD_LIMIT = "BUY_AD_LIMIT"
    SELL_AD_LIMIT = "SELL_AD_LIMIT"
    SEND_RAIL_LIMIT = "SEND_RAIL_LIMIT"
    RECEIVE_RAIL_LIMIT = "RECEIVE_RAIL_LIMIT"
    CAPITAL_CEILING = "CAPITAL_CEILING"


class CostCode(StrEnum):
    P2P_BUY_FEE = "P2P_BUY_FEE"
    P2P_SELL_FEE = "P2P_SELL_FEE"
    RAIL_SEND_FEE = "RAIL_SEND_FEE"
    RAIL_RECEIVE_FEE = "RAIL_RECEIVE_FEE"
    RAIL_TRANSFER_FEE = "RAIL_TRANSFER_FEE"


class EvaluationWarning(StrEnum):
    LIMIT_UNIT_UNVERIFIED = "LIMIT_UNIT_UNVERIFIED"  # ad limits' unit is inferred, not documented
    NO_CAPITAL_CEILING = "NO_CAPITAL_CEILING"  # size bounded only by ads (and known rail limits)
    SEND_RAIL_LIMIT_UNKNOWN = "SEND_RAIL_LIMIT_UNKNOWN"
    RECEIVE_RAIL_LIMIT_UNKNOWN = "RECEIVE_RAIL_LIMIT_UNKNOWN"
    LOW_HISTORY_COUNTERPARTY = "LOW_HISTORY_COUNTERPARTY"
    TIME_UNKNOWN = "TIME_UNKNOWN"  # a payment window, settlement or transfer time is unknown


class Leg(_Frozen):
    """One advertisement taken from one market slice (direction * payment rail)."""

    direction: TradeDirection
    payment_method_id: str = Field(min_length=1, max_length=64)
    observed_at: AwareDatetime
    ad: AdvertisementRecord
    counterparty: MerchantScore


class CostLine(_Frozen):
    code: CostCode
    description: str
    rail: str | None = None
    #: Fiat, rounded up to the currency's minor units. ``None`` means UNKNOWN.
    amount: Decimal | None


class Evaluation(_Frozen):
    """A fully decomposed cycle. Re-evaluating the same inputs reproduces it exactly."""

    key: str
    kind: OpportunityKind
    provider_id: str
    data_mode: DataMode
    pair: TradingPair
    buy: Leg
    sell: Leg
    quantity: Decimal = Field(gt=0, description="Asset bought and sold, at the venue scale.")
    fiat_paid: Decimal = Field(description="quantity * buy price, rounded up.")
    fiat_received: Decimal = Field(description="quantity * sell price, rounded down.")
    gross_profit: Decimal
    gross_spread_ratio: Decimal
    costs: tuple[CostLine, ...]
    total_costs: Decimal | None
    net_profit: Decimal | None
    net_return_ratio: Decimal | None
    capital_required: Decimal = Field(description="Fiat paid plus the known sending fee.")
    profitability: Profitability
    unknown_costs: tuple[str, ...]
    limits_verified: bool
    size_bound_by: tuple[SizeBound, ...]
    worst_case_minutes: int | None
    warnings: tuple[EvaluationWarning, ...]
    cost_profile_version: str | None
    cost_profile_sha256: str | None

    @property
    def rail_pair(self) -> tuple[str, str]:
        return (self.buy.payment_method_id, self.sell.payment_method_id)

    @property
    def ranking_value(self) -> Decimal:
        """Net profit when known, otherwise gross profit (used to rank within a rail pair)."""

        return self.net_profit if self.net_profit is not None else self.gross_profit


class Thresholds(_Frozen):
    """When an evaluated cycle counts as an opportunity."""

    min_net_profit: Decimal = Field(default=Decimal(0), ge=0)
    min_net_return_ratio: Decimal = Field(default=Decimal(0), ge=0, le=1)
    min_counterparty_score: Decimal = Field(default=Decimal(0), ge=0, le=1)


def opportunity_key(provider_id: str, buy: Leg, sell: Leg) -> str:
    return (
        f"{provider_id}|{buy.payment_method_id}|{buy.ad.advertisement_id}"
        f"|{sell.payment_method_id}|{sell.ad.advertisement_id}"
    )


def make_leg(
    direction: TradeDirection,
    payment_method_id: str,
    observed_at: AwareDatetime,
    ad: AdvertisementRecord,
) -> Leg:
    return Leg(
        direction=direction,
        payment_method_id=payment_method_id,
        observed_at=observed_at,
        ad=ad,
        counterparty=score_merchant(
            month_order_count=ad.month_order_count,
            month_completion_ratio=ad.month_completion_ratio,
            positive_feedback_ratio=ad.positive_feedback_ratio,
        ),
    )


# ----------------------------------------------------------------------------------------
# Evaluation of one cycle
# ----------------------------------------------------------------------------------------


def _limit_in_asset(value: Decimal, unit: LimitUnit, price: Decimal) -> Decimal:
    if unit is LimitUnit.ASSET:
        return value
    with financial_context():
        return value / price


def _cost(fee: FeeSchedule | None, amount: Decimal, minor_units: int) -> Decimal | None:
    if fee is None:
        return None
    value = fee.fee_for(amount)
    return None if value is None else round_fiat(value, minor_units, SettlementSide.PAY)


def _p2p_fee(ratio: Decimal | None, value: Decimal, minor_units: int) -> Decimal | None:
    if ratio is None:
        return None
    with financial_context():
        fee = ratio * value
    return round_fiat(fee, minor_units, SettlementSide.PAY)


def _floor_ratio(numerator: Decimal, denominator: Decimal) -> Decimal:
    with financial_context():
        return quantize(numerator / denominator, RATIO_STORAGE_SCALE, ROUND_FLOOR)


def evaluate_cycle(
    buy: Leg,
    sell: Leg,
    *,
    pair: TradingPair,
    provider_id: str,
    data_mode: DataMode,
    profile: CostProfile | None,
    asset_scale: int = P2P_ASSET_SCALE,
) -> Evaluation | None:
    """Evaluate buying via ``buy`` and selling via ``sell``.

    Returns ``None`` when the cycle cannot be executed at all: no positive price spread, or no
    quantity satisfies both ads' minimum limits within every known upper bound.
    """

    if buy.direction is not TradeDirection.USER_BUYS_ASSET:
        raise ValueError("the buy leg must be a USER_BUYS_ASSET slice")
    if sell.direction is not TradeDirection.USER_SELLS_ASSET:
        raise ValueError("the sell leg must be a USER_SELLS_ASSET slice")
    buy_price, sell_price = buy.ad.price, sell.ad.price
    if sell_price <= buy_price:
        return None

    minor = get_fiat_currency(pair.fiat).minor_units
    buy_rail, sell_rail = buy.payment_method_id, sell.payment_method_id
    kind = OpportunityKind.SAME_RAIL if buy_rail == sell_rail else OpportunityKind.CROSS_RAIL
    send_costs = profile.rail(buy_rail) if profile else None
    receive_costs = profile.rail(sell_rail) if profile else None
    warnings: list[EvaluationWarning] = []

    # --- size: the largest quantity every known bound allows -------------------------------
    bounds: list[tuple[Decimal, SizeBound]] = [
        (buy.ad.available_quantity, SizeBound.BUY_AD_QUANTITY),
        (sell.ad.available_quantity, SizeBound.SELL_AD_QUANTITY),
        (_limit_in_asset(buy.ad.max_limit, buy.ad.limit_unit, buy_price), SizeBound.BUY_AD_LIMIT),
        (
            _limit_in_asset(sell.ad.max_limit, sell.ad.limit_unit, sell_price),
            SizeBound.SELL_AD_LIMIT,
        ),
    ]
    with financial_context():
        if send_costs and send_costs.max_send_per_transaction is not None:
            bounds.append(
                (send_costs.max_send_per_transaction / buy_price, SizeBound.SEND_RAIL_LIMIT)
            )
        else:
            warnings.append(EvaluationWarning.SEND_RAIL_LIMIT_UNKNOWN)
        if receive_costs and receive_costs.max_receive_per_transaction is not None:
            bounds.append(
                (
                    receive_costs.max_receive_per_transaction / sell_price,
                    SizeBound.RECEIVE_RAIL_LIMIT,
                )
            )
        else:
            warnings.append(EvaluationWarning.RECEIVE_RAIL_LIMIT_UNKNOWN)
        if profile and profile.capital_ceiling is not None:
            bounds.append((profile.capital_ceiling / buy_price, SizeBound.CAPITAL_CEILING))
        else:
            warnings.append(EvaluationWarning.NO_CAPITAL_CEILING)
    upper = min(value for value, _ in bounds)
    size_bound_by = tuple(bound for value, bound in bounds if value == upper)
    quantity = quantize(upper, asset_scale, ROUND_FLOOR)
    minimum = max(
        _limit_in_asset(buy.ad.min_limit, buy.ad.limit_unit, buy_price),
        _limit_in_asset(sell.ad.min_limit, sell.ad.limit_unit, sell_price),
    )
    if quantity <= 0 or quantity < minimum:
        return None

    # --- cash flows (conservative boundary rounding) ---------------------------------------
    with financial_context():
        fiat_paid = round_fiat(quantity * buy_price, minor, SettlementSide.PAY)
        # Fees on the proceeds use the exact (unrounded) amount: it is never below the rounded
        # one, so a fee can only come out higher, never lower.
        proceeds = quantity * sell_price
        fiat_received = round_fiat(proceeds, minor, SettlementSide.RECEIVE)
        gross_profit = fiat_received - fiat_paid
    gross_spread_ratio = _floor_ratio(sell_price - buy_price, buy_price)

    # --- costs ------------------------------------------------------------------------------
    fees = profile.p2p_fees if profile else None
    # A P2P fee taken in the asset is asset the user can no longer sell: valued at the sell price.
    costs = [
        CostLine(
            code=CostCode.P2P_BUY_FEE,
            description="P2P taker fee on the buy leg",
            amount=_p2p_fee(fees.buy_taker_fee_ratio if fees else None, proceeds, minor),
        ),
        CostLine(
            code=CostCode.P2P_SELL_FEE,
            description="P2P taker fee on the sell leg",
            amount=_p2p_fee(fees.sell_taker_fee_ratio if fees else None, proceeds, minor),
        ),
        CostLine(
            code=CostCode.RAIL_SEND_FEE,
            description=f"Sending {pair.fiat} to the seller via {buy_rail}",
            rail=buy_rail,
            amount=_cost(send_costs.send_fee if send_costs else None, fiat_paid, minor),
        ),
        CostLine(
            code=CostCode.RAIL_RECEIVE_FEE,
            description=f"Receiving {pair.fiat} from the buyer via {sell_rail}",
            rail=sell_rail,
            amount=_cost(receive_costs.receive_fee if receive_costs else None, proceeds, minor),
        ),
    ]
    transfer = (
        profile.transfer(sell_rail, buy_rail)
        if profile and kind is OpportunityKind.CROSS_RAIL
        else None
    )
    if kind is OpportunityKind.CROSS_RAIL:
        costs.append(
            CostLine(
                code=CostCode.RAIL_TRANSFER_FEE,
                description=f"Moving the proceeds from {sell_rail} back to {buy_rail}",
                rail=f"{sell_rail}->{buy_rail}",
                amount=_cost(transfer.fee if transfer else None, proceeds, minor),
            )
        )

    unknown = tuple(
        f"{line.code.value}:{line.rail}" if line.rail else line.code.value
        for line in costs
        if line.amount is None
    )
    send_fee = costs[2].amount
    with financial_context():
        capital = fiat_paid + (send_fee or Decimal(0))
        if unknown:
            total_costs = net_profit = net_return = None
        else:
            total_costs = sum((line.amount or Decimal(0) for line in costs), Decimal(0))
            net_profit = gross_profit - total_costs
            net_return = _floor_ratio(net_profit, capital)

    if unknown:
        profitability = Profitability.GROSS_ONLY
    elif net_profit is not None and net_profit > 0:
        profitability = Profitability.NET_PROFITABLE
    else:
        profitability = Profitability.NOT_PROFITABLE

    # --- time ---------------------------------------------------------------------------------
    parts: list[int | None] = [
        buy.ad.payment_window_minutes,
        sell.ad.payment_window_minutes,
        send_costs.settlement_minutes if send_costs else None,
        receive_costs.settlement_minutes if receive_costs else None,
    ]
    if kind is OpportunityKind.CROSS_RAIL:
        parts.append(transfer.minutes if transfer else None)
    worst_case_minutes = None if None in parts else sum(p for p in parts if p is not None)
    if worst_case_minutes is None:
        warnings.append(EvaluationWarning.TIME_UNKNOWN)

    limits_verified = buy.ad.limit_unit_verified and sell.ad.limit_unit_verified
    if not limits_verified:
        warnings.append(EvaluationWarning.LIMIT_UNIT_UNVERIFIED)
    if buy.counterparty.low_history or sell.counterparty.low_history:
        warnings.append(EvaluationWarning.LOW_HISTORY_COUNTERPARTY)

    return Evaluation(
        key=opportunity_key(provider_id, buy, sell),
        kind=kind,
        provider_id=provider_id,
        data_mode=data_mode,
        pair=pair,
        buy=buy,
        sell=sell,
        quantity=quantity,
        fiat_paid=fiat_paid,
        fiat_received=fiat_received,
        gross_profit=gross_profit,
        gross_spread_ratio=gross_spread_ratio,
        costs=tuple(costs),
        total_costs=total_costs,
        net_profit=net_profit,
        net_return_ratio=net_return,
        capital_required=capital,
        profitability=profitability,
        unknown_costs=unknown,
        limits_verified=limits_verified,
        size_bound_by=size_bound_by,
        worst_case_minutes=worst_case_minutes,
        warnings=tuple(sorted(set(warnings))),
        cost_profile_version=profile.version if profile else None,
        cost_profile_sha256=profile.content_sha256 if profile else None,
    )


def qualifies(evaluation: Evaluation, thresholds: Thresholds) -> bool:
    """Whether an evaluated cycle is reported as an opportunity."""

    weakest = min(evaluation.buy.counterparty.score, evaluation.sell.counterparty.score)
    if weakest < thresholds.min_counterparty_score:
        return False
    if evaluation.profitability is Profitability.GROSS_ONLY:
        return evaluation.gross_profit > 0
    if evaluation.profitability is Profitability.NOT_PROFITABLE:
        return False
    net, ratio = evaluation.net_profit, evaluation.net_return_ratio
    return (
        net is not None
        and ratio is not None
        and net > thresholds.min_net_profit
        and ratio >= thresholds.min_net_return_ratio
    )


# ----------------------------------------------------------------------------------------
# Scanning the market
# ----------------------------------------------------------------------------------------


def find_opportunities(
    buy_slices: Mapping[str, Sequence[Leg]],
    sell_slices: Mapping[str, Sequence[Leg]],
    *,
    pair: TradingPair,
    provider_id: str,
    data_mode: DataMode,
    profile: CostProfile | None,
    thresholds: Thresholds,
) -> dict[str, Evaluation]:
    """Every qualifying cycle across all (buy rail, sell rail) combinations, keyed by key.

    ``buy_slices`` maps a payment rail to the legs of its fresh USER_BUYS_ASSET slice;
    ``sell_slices`` likewise for USER_SELLS_ASSET. Stale slices must not be passed in.
    """

    found: dict[str, Evaluation] = {}
    for buy_legs in buy_slices.values():
        for sell_legs in sell_slices.values():
            for buy in buy_legs:
                for sell in sell_legs:
                    if sell.ad.price <= buy.ad.price:
                        continue
                    evaluation = evaluate_cycle(
                        buy,
                        sell,
                        pair=pair,
                        provider_id=provider_id,
                        data_mode=data_mode,
                        profile=profile,
                    )
                    if evaluation is not None and qualifies(evaluation, thresholds):
                        found[evaluation.key] = evaluation
    return found


def rank(evaluations: Iterable[Evaluation]) -> list[Evaluation]:
    """Net-profitable first, then by profit (net when known, else gross), then by key."""

    return sorted(
        evaluations,
        key=lambda e: (
            e.profitability is not Profitability.NET_PROFITABLE,
            -e.ranking_value,
            e.key,
        ),
    )


def top_per_rail_pair(evaluations: Iterable[Evaluation], limit: int) -> list[Evaluation]:
    """The best ``limit`` evaluations of every (buy rail, sell rail) combination."""

    if limit < 1:
        raise ValueError("limit must be >= 1")
    groups: dict[tuple[str, str], list[Evaluation]] = defaultdict(list)
    for evaluation in evaluations:
        groups[evaluation.rail_pair].append(evaluation)
    selected: list[Evaluation] = []
    for group in groups.values():
        selected.extend(rank(group)[:limit])
    return rank(selected)
