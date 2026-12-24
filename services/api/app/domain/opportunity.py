"""Arbitrage opportunity evaluation (Phase 03, docs/decisions/0010).

An opportunity is one *cycle* on the P2P market of a single provider:

1. **Buy leg:** the user buys the asset from an advertiser's SELL ad (``USER_BUYS_ASSET``),
   paying fiat over rail A.
2. **Sell leg:** the user sells the same quantity into an advertiser's BUY ad
   (``USER_SELLS_ASSET``), receiving fiat over rail B.
3. **Settlement:** what happens to the proceeds afterwards (kept in the wallet, moved back to
   rail A, withdrawn as cash) is stated by the operator's settlement profile, never assumed.

Every number is ``Decimal`` and computed in :func:`financial_context`. Rounding happens only at
the boundaries and always against the user (docs/architecture/FINANCIAL_PRECISION.md §4):
fiat paid and every cost round **up**, fiat received rounds **down**, the traded quantity and
the return ratios round **down**. Rounding can therefore only reduce profit.

This module finds and sizes cycles and computes **gross** figures only. Whether a net figure may
exist, and what it is, is decided by ``app/domain/profitability.py`` alone. A cycle its gate
blocks is ``GROSS_ONLY``. Nothing here performs I/O or places an order.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from decimal import ROUND_FLOOR, Decimal
from enum import StrEnum
from typing import Final

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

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
from app.domain.profitability import (
    CycleFacts,
    NetProjection,
    ProfitGate,
    ResolvedCosts,
    assess_cycle,
    cost_bounds,
)
from app.domain.provider import DataMode, FreshnessState

#: Binance P2P quotes and trades USDT with 2 decimals (docs/architecture/FINANCIAL_PRECISION.md).
P2P_ASSET_SCALE: Final = 2


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class OpportunityKind(StrEnum):
    SAME_RAIL = "SAME_RAIL"  # both legs settle on the same payment rail
    CROSS_RAIL = "CROSS_RAIL"  # different rails


class Profitability(StrEnum):
    NET_PROFITABLE = "NET_PROFITABLE"  # the gate passed and the projected net profit is positive
    GROSS_ONLY = "GROSS_ONLY"  # the gate blocked a net figure; its reasons are attached
    NOT_PROFITABLE = "NOT_PROFITABLE"  # the gate passed and costs eat the whole spread


class SizeBound(StrEnum):
    """What limited the size of a cycle."""

    BUY_AD_QUANTITY = "BUY_AD_QUANTITY"
    SELL_AD_QUANTITY = "SELL_AD_QUANTITY"
    BUY_AD_LIMIT = "BUY_AD_LIMIT"
    SELL_AD_LIMIT = "SELL_AD_LIMIT"
    SEND_RAIL_LIMIT = "SEND_RAIL_LIMIT"
    RECEIVE_RAIL_LIMIT = "RECEIVE_RAIL_LIMIT"
    CAPITAL_CEILING = "CAPITAL_CEILING"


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
    gate: ProfitGate
    #: Costs, buffers and the projected net result. Present exactly when the gate passed.
    projection: NetProjection | None
    capital_required: Decimal = Field(description="Fiat paid, plus the sending charge if known.")
    profitability: Profitability
    limits_verified: bool
    size_bound_by: tuple[SizeBound, ...]
    worst_case_minutes: int | None
    warnings: tuple[EvaluationWarning, ...]
    #: Label and fingerprint of the approved profile and tariff versions (ResolvedCosts).
    cost_profile_version: str | None
    cost_profile_sha256: str | None

    @model_validator(mode="after")
    def _net_only_through_the_gate(self) -> Evaluation:
        if self.gate.passed is (self.projection is None):
            raise ValueError("a projection exists exactly when the gate passed")
        if self.gate.passed and self.data_mode is not DataMode.LIVE:
            raise ValueError("simulated data can never pass the gate")
        if (self.profitability is Profitability.GROSS_ONLY) is self.gate.passed:
            raise ValueError("a blocked cycle is GROSS_ONLY, and only a blocked one")
        return self

    @property
    def net_profit(self) -> Decimal | None:
        return self.projection.net_profit if self.projection else None

    @property
    def net_return_ratio(self) -> Decimal | None:
        return self.projection.net_return_ratio if self.projection else None

    @property
    def total_costs(self) -> Decimal | None:
        return self.projection.total_costs if self.projection else None

    def withheld(self, gate: ProfitGate) -> Evaluation:
        """This evaluation without its net figure, because ``gate`` now blocks it."""

        return Evaluation.model_validate(
            {
                **{name: getattr(self, name) for name in type(self).model_fields},
                "gate": gate,
                "projection": None,
                "profitability": Profitability.GROSS_ONLY,
                "capital_required": self.fiat_paid,
            }
        )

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


def _limit_in_asset(
    value: Decimal, unit: LimitUnit, price: Decimal, minor_units: int, side: SettlementSide
) -> Decimal:
    """A limit as a quantity. ``side``: RECEIVE floors a maximum, PAY raises a minimum.

    Settled amounts are whole minor units, so a fiat limit between two of them binds at the
    stricter one. Otherwise rounding the amount could step over the limit.
    """

    if unit is LimitUnit.ASSET:
        return value
    with financial_context():
        return round_fiat(value, minor_units, side) / price


def cycle_facts(
    buy: Leg,
    sell: Leg,
    quantity: Decimal,
    *,
    pair: TradingPair,
    data_mode: DataMode,
    freshness: FreshnessState,
    asset_scale: int = P2P_ASSET_SCALE,
) -> CycleFacts:
    """What the profitability gate needs to price buying ``quantity`` via ``buy`` and selling it
    via ``sell``. Used by the evaluator and, for other sizes and later markets, by the Phase 06
    simulator, so both price a cycle identically."""

    minor = get_fiat_currency(pair.fiat).minor_units
    return CycleFacts(
        data_mode=data_mode,
        freshness=freshness,
        asset=pair.asset,
        fiat=pair.fiat,
        fiat_minor_units=minor,
        asset_scale=asset_scale,
        buy_rail=buy.payment_method_id,
        sell_rail=sell.payment_method_id,
        buy_price=buy.ad.price,
        sell_price=sell.ad.price,
        quantity=quantity,
        buy_available=buy.ad.available_quantity,
        sell_available=sell.ad.available_quantity,
        sell_minimum=_limit_in_asset(
            sell.ad.min_limit, sell.ad.limit_unit, sell.ad.price, minor, SettlementSide.PAY
        ),
        limits_verified=buy.ad.limit_unit_verified and sell.ad.limit_unit_verified,
        counterparty_orders=(buy.ad.month_order_count, sell.ad.month_order_count),
    )


def _spread_ratio(buy_price: Decimal, sell_price: Decimal) -> Decimal:
    with financial_context():
        return quantize((sell_price - buy_price) / buy_price, RATIO_STORAGE_SCALE, ROUND_FLOOR)


def evaluate_cycle(
    buy: Leg,
    sell: Leg,
    *,
    pair: TradingPair,
    provider_id: str,
    data_mode: DataMode,
    freshness: FreshnessState,
    costs: ResolvedCosts,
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
    approved = costs.profile_version
    limits = cost_bounds(
        costs, buy_rail, sell_rail, asset=pair.asset, fiat=pair.fiat, minor_units=minor
    )
    warnings: list[EvaluationWarning] = []
    floor, ceiling = SettlementSide.RECEIVE, SettlementSide.PAY

    # --- size: the largest quantity every known bound allows -------------------------------
    with financial_context():
        bounds: list[tuple[Decimal, SizeBound]] = [
            (buy.ad.available_quantity * limits.max_ad_share, SizeBound.BUY_AD_QUANTITY),
            (sell.ad.available_quantity * limits.max_ad_share, SizeBound.SELL_AD_QUANTITY),
            (
                _limit_in_asset(buy.ad.max_limit, buy.ad.limit_unit, buy_price, minor, floor),
                SizeBound.BUY_AD_LIMIT,
            ),
            (
                _limit_in_asset(sell.ad.max_limit, sell.ad.limit_unit, sell_price, minor, floor),
                SizeBound.SELL_AD_LIMIT,
            ),
        ]
        if limits.max_payment is not None:
            bounds.append(
                (
                    round_fiat(limits.max_payment, minor, floor) / buy_price,
                    SizeBound.CAPITAL_CEILING
                    if limits.payment_limited_by_capital
                    else SizeBound.SEND_RAIL_LIMIT,
                )
            )
        else:
            warnings += [
                EvaluationWarning.SEND_RAIL_LIMIT_UNKNOWN,
                EvaluationWarning.NO_CAPITAL_CEILING,
            ]
        if limits.max_proceeds is not None:
            bounds.append((limits.max_proceeds / sell_price, SizeBound.RECEIVE_RAIL_LIMIT))
        else:
            warnings.append(EvaluationWarning.RECEIVE_RAIL_LIMIT_UNKNOWN)
    upper = min(value for value, _ in bounds)
    size_bound_by = tuple(bound for value, bound in bounds if value == upper)
    quantity = quantize(upper, asset_scale, ROUND_FLOOR)
    sell_minimum = _limit_in_asset(
        sell.ad.min_limit, sell.ad.limit_unit, sell_price, minor, ceiling
    )
    minimum = max(
        _limit_in_asset(buy.ad.min_limit, buy.ad.limit_unit, buy_price, minor, ceiling),
        sell_minimum,
    )
    if quantity <= 0 or quantity < minimum:
        return None

    # --- cash flows (conservative boundary rounding) ---------------------------------------
    with financial_context():
        fiat_paid = round_fiat(quantity * buy_price, minor, SettlementSide.PAY)
        fiat_received = round_fiat(quantity * sell_price, minor, SettlementSide.RECEIVE)
        gross_profit = fiat_received - fiat_paid
    gross_spread_ratio = _spread_ratio(buy_price, sell_price)

    # --- net result: only the gate may produce one -------------------------------------------
    limits_verified = buy.ad.limit_unit_verified and sell.ad.limit_unit_verified
    gate, projection = assess_cycle(
        cycle_facts(
            buy,
            sell,
            quantity,
            pair=pair,
            data_mode=data_mode,
            freshness=freshness,
            asset_scale=asset_scale,
        ),
        costs,
    )
    if projection is None:
        profitability = Profitability.GROSS_ONLY
    elif projection.net_profit > 0:
        profitability = Profitability.NET_PROFITABLE
    else:
        profitability = Profitability.NOT_PROFITABLE

    # --- time ---------------------------------------------------------------------------------
    parts = [buy.ad.payment_window_minutes, sell.ad.payment_window_minutes, limits.minutes]
    known = [p for p in parts if p is not None]
    worst_case_minutes = sum(known) if len(known) == len(parts) else None
    if worst_case_minutes is None:
        warnings.append(EvaluationWarning.TIME_UNKNOWN)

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
        gate=gate,
        projection=projection,
        capital_required=projection.capital_required if projection else fiat_paid,
        profitability=profitability,
        limits_verified=limits_verified,
        size_bound_by=size_bound_by,
        worst_case_minutes=worst_case_minutes,
        warnings=tuple(sorted(set(warnings))),
        cost_profile_version=(
            f"{approved.content.key} v{approved.version}" if approved is not None else None
        ),
        cost_profile_sha256=costs.fingerprint,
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
    freshness: FreshnessState,
    costs: ResolvedCosts,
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
                        freshness=freshness,
                        costs=costs,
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
            e.ranking_value.copy_negate(),  # unary minus would round to the ambient context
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
