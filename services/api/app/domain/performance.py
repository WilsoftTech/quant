"""Performance metrics and sensitivity scenarios of simulated runs (Phase 06).

Formulas and rounding are documented in docs/architecture/FINANCIAL_PRECISION.md §10. All of them
are Decimal, computed in ``financial_context()``. Every input amount is already in whole fiat minor
units (the gate rounds at its boundaries), so sums are exact; only ratios and averages round, and
they round against the strategy: profit measures down, loss measures up.

These figures describe a simulation labelled ``PAPER``. Past results do not predict future ones.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN, Decimal
from typing import Final

from pydantic import AwareDatetime, Field

from app.domain.costs import CostModel
from app.domain.precision import (
    RATIO_STORAGE_SCALE,
    SettlementSide,
    financial_context,
    quantize,
    round_fiat,
)
from app.domain.profitability import LineKind
from app.domain.simulation import SimulatedTrade, TradeOutcome
from app.domain.strategy import PROBABILITIES, ExecutionAssumptions, ResultMode

#: Cycles in which money changed hands, and so can lose it.
EXPOSED: Final = frozenset({TradeOutcome.COMPLETED, TradeOutcome.TIMED_OUT, TradeOutcome.STRANDED})
_MICROSECOND: Final = timedelta(microseconds=1)


class CostBreakdownLine(CostModel):
    #: CHARGE, TAX, ROUNDING or ASSUMPTION (the gate's lines), or FRICTION (the assumptions').
    kind: str
    code: str
    amount: Decimal


class Metrics(CostModel):
    result_mode: ResultMode = ResultMode.PAPER
    window_start: AwareDatetime
    window_end: AwareDatetime
    capital_limit: Decimal
    trades: int = Field(ge=0)
    outcomes: dict[str, int]
    miss_reasons: dict[str, int]
    filled: int = Field(ge=0)
    partial_fills: int = Field(ge=0)
    transfer_failures: int = Field(ge=0)
    profitable: int = Field(ge=0)
    abandoned: int = Field(ge=0)
    #: Profitable / filled. None without a filled cycle.
    hit_rate: Decimal | None
    #: Proceeds of the traded quantity less the fiat paid, over filled cycles.
    gross_profit: Decimal
    #: The gate's charges, taxes and rounding, over filled cycles.
    total_costs: Decimal
    #: The settlement profile's safety buffers, over filled cycles.
    total_buffers: Decimal
    #: Execution friction from the assumptions, over every cycle.
    total_friction: Decimal
    net_profit: Decimal
    return_on_capital: Decimal
    average_net: Decimal | None
    best_net: Decimal | None
    worst_net: Decimal | None
    max_drawdown: Decimal
    max_drawdown_ratio: Decimal
    #: Time-weighted capital locked / (capital limit * window). None for an empty window.
    capital_utilisation: Decimal | None
    stranded_quantity: Decimal
    cost_breakdown: tuple[CostBreakdownLine, ...]


def _ratio(numerator: Decimal, denominator: Decimal, rounding: str) -> Decimal:
    with financial_context():
        return quantize(numerator / denominator, RATIO_STORAGE_SCALE, rounding)


def _micros(delta: timedelta) -> int:
    return delta // _MICROSECOND


def equity_curve(trades: Iterable[SimulatedTrade]) -> list[tuple[datetime, Decimal]]:
    """Cumulative result at each settled outcome, in time order (ties: by sequence)."""

    points: list[tuple[datetime, Decimal]] = []
    total = Decimal(0)
    for trade in sorted(trades, key=lambda t: (t.decided_at, t.sequence)):
        if trade.net_profit is None:
            continue
        with financial_context():
            total += trade.net_profit
        points.append((trade.decided_at, total))
    return points


def max_drawdown(curve: Sequence[tuple[datetime, Decimal]]) -> Decimal:
    """Largest fall of the cumulative result from an earlier peak; the start (zero) counts."""

    peak, worst = Decimal(0), Decimal(0)
    with financial_context():
        for _, value in curve:
            peak = max(peak, value)
            worst = max(worst, peak - value)
    return worst


def _utilisation(
    trades: Sequence[SimulatedTrade], start: datetime, end: datetime, capital_limit: Decimal
) -> Decimal | None:
    window = _micros(end - start)
    if window <= 0:
        return None
    with financial_context():
        used = Decimal(0)
        for trade in trades:
            if trade.locked_at is None or trade.released_at is None:
                continue
            overlap = _micros(min(trade.released_at, end) - max(trade.locked_at, start))
            if overlap > 0:
                used += trade.capital_locked * overlap
        return quantize(used / (capital_limit * window), RATIO_STORAGE_SCALE, ROUND_HALF_EVEN)


def compute_metrics(
    trades: Sequence[SimulatedTrade],
    *,
    capital_limit: Decimal,
    window_start: datetime,
    window_end: datetime,
    fiat_minor_units: int,
) -> Metrics:
    filled = [t for t in trades if t.outcome is TradeOutcome.COMPLETED]
    known = [t for t in trades if t.net_profit is not None]
    exposed = [t for t in known if t.outcome in EXPOSED]
    breakdown: defaultdict[tuple[str, str], Decimal] = defaultdict(Decimal)
    with financial_context():
        for trade in filled:
            for line in trade.lines:
                breakdown[line.kind.value, line.code] += line.amount
        for trade in trades:
            for item in trade.friction:
                breakdown["FRICTION", item.code.value] += item.amount

        def kind_total(*kinds: str) -> Decimal:
            return sum((v for (k, _), v in breakdown.items() if k in kinds), Decimal(0))

        costs = kind_total(LineKind.CHARGE, LineKind.TAX, LineKind.ROUNDING)
        buffers = kind_total(LineKind.ASSUMPTION)
        friction = kind_total("FRICTION")
        gross = sum(
            (
                t.projected_net + sum((x.amount for x in t.lines), Decimal(0))
                for t in filled
                if t.projected_net is not None
            ),
            Decimal(0),
        )
        net = sum((t.net_profit for t in known if t.net_profit is not None), Decimal(0))
        # Two routes to the same number, as in the gate: summing results, and gross minus lines.
        if net != gross - costs - buffers - friction:
            raise ArithmeticError("the cost breakdown does not explain the net result")
        filled_net = sum((t.net_profit or Decimal(0) for t in filled), Decimal(0))
        stranded = sum(
            (t.quantity or Decimal(0) for t in trades if t.outcome is TradeOutcome.STRANDED),
            Decimal(0),
        )
    profitable = sum(1 for t in filled if (t.net_profit or Decimal(0)) > 0)
    drawdown = max_drawdown(equity_curve(known))
    nets = [t.net_profit for t in exposed if t.net_profit is not None]
    return Metrics(
        window_start=window_start,
        window_end=window_end,
        capital_limit=capital_limit,
        trades=len(trades),
        outcomes=dict(sorted(Counter(t.outcome.value for t in trades).items())),
        miss_reasons=dict(
            sorted(Counter(t.miss_reason.value for t in trades if t.miss_reason).items())
        ),
        filled=len(filled),
        partial_fills=sum(1 for t in filled if t.partial_fill),
        transfer_failures=sum(1 for t in filled if t.transfer_failed),
        profitable=profitable,
        abandoned=sum(1 for t in trades if t.outcome is TradeOutcome.ABANDONED),
        hit_rate=_ratio(Decimal(profitable), Decimal(len(filled)), ROUND_FLOOR) if filled else None,
        gross_profit=gross,
        total_costs=costs,
        total_buffers=buffers,
        total_friction=friction,
        net_profit=net,
        return_on_capital=_ratio(net, capital_limit, ROUND_FLOOR),
        average_net=(
            round_fiat(filled_net / len(filled), fiat_minor_units, SettlementSide.RECEIVE)
            if filled
            else None
        ),
        best_net=max(nets, default=None),
        worst_net=min(nets, default=None),
        max_drawdown=drawdown,
        max_drawdown_ratio=_ratio(drawdown, capital_limit, ROUND_CEILING),
        capital_utilisation=_utilisation(trades, window_start, window_end, capital_limit),
        stranded_quantity=stranded,
        cost_breakdown=tuple(
            CostBreakdownLine(kind=kind, code=code, amount=amount)
            for (kind, code), amount in sorted(breakdown.items())
        ),
    )


# ----------------------------------------------------------------------------------------
# Sensitivity
# ----------------------------------------------------------------------------------------


class Scenario(CostModel):
    name: str
    description: str
    assumptions: ExecutionAssumptions


class ScenarioResult(CostModel):
    name: str
    description: str
    assumptions_sha256: str
    filled: int
    net_profit: Decimal
    hit_rate: Decimal | None
    return_on_capital: Decimal
    max_drawdown: Decimal
    results_sha256: str


#: Floor for latency stress when the base assumes none.
_LATENCY_STEP_SECONDS: Final = 60
_PROBABILITY_CAP: Final = Decimal("0.99")


def _scaled(base: ExecutionAssumptions, factor: int) -> ExecutionAssumptions:
    with financial_context():
        changes = {
            name: min(getattr(base, name) * factor, _PROBABILITY_CAP) for name in PROBABILITIES
        }
    return base.model_copy(update=changes)


def scenarios(base: ExecutionAssumptions) -> tuple[Scenario, ...]:
    """One-at-a-time sweeps around ``base``: latency, failure rates and costs."""

    latency = base.detection_latency_seconds or _LATENCY_STEP_SECONDS
    with financial_context():
        stress = [base.cost_stress_ratio + Decimal(x) for x in ("0.005", "0.01")]
    return (
        Scenario(
            name="frictionless",
            description="No delay, no failure, no stress (equals the Phase 03 evaluator)",
            assumptions=ExecutionAssumptions.frictionless(),
        ),
        Scenario(name="base", description="The run's assumptions", assumptions=base),
        *(
            Scenario(
                name=f"latency_{factor}x",
                description=f"Detection latency {latency * factor} s",
                assumptions=base.model_copy(update={"detection_latency_seconds": latency * factor}),
            )
            for factor in (2, 4)
        ),
        Scenario(
            name="no_failures",
            description="Failure probabilities set to zero",
            assumptions=_scaled(base, 0),
        ),
        Scenario(
            name="failures_2x",
            description="Failure probabilities doubled (at most 0.99)",
            assumptions=_scaled(base, 2),
        ),
        *(
            Scenario(
                name=f"cost_stress_{index}",
                description=f"Extra cost of {ratio * 100:f} % of the capital per cycle",
                assumptions=base.model_copy(update={"cost_stress_ratio": ratio}),
            )
            for index, ratio in enumerate(stress, start=1)
        ),
    )
