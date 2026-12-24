"""Deterministic replay of recorded snapshots through a strategy (Phase 06, docs/decisions/0016).

The same engine runs a **backtest** (every recorded snapshot of a window, in order) and a
**paper-trading** forward test (snapshots as ingestion collects them). It is pure: given the same
snapshots, strategy, assumptions, costs and seed it produces the same trades, bit for bit.

* **No new arithmetic.** Cycles are found and sized by the Phase 03 evaluator
  (``domain/opportunity.py``), and every net figure comes from the profitability gate
  (``domain/profitability.py``). The simulator only decides *when* and *at which recorded prices*
  a cycle is priced, and adds the costs of failures stated in the assumptions.
* **Randomness is a hash.** Each cycle draws its uniforms from SHA-512 of the seed, its
  opportunity key and its detection time. No global random state; a cycle's draws do not depend
  on what other cycles did, so runs with different assumptions face the same luck.
* **Time is the recorded market's.** A step due at ``t`` uses, for every market slice, the newest
  successful snapshot observed at or before ``t``, and only while it is fresh. Nothing from after
  ``t`` is ever used.

Everything here is simulated and labelled ``PAPER``. Nothing here performs I/O or can place an
order.
"""

from __future__ import annotations

import bisect
import hashlib
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import ROUND_FLOOR, Decimal
from enum import StrEnum
from typing import Final

from pydantic import AwareDatetime, Field

from app.domain.costs import CostModel, content_hash
from app.domain.currency import get_fiat_currency
from app.domain.ingestion import SnapshotRecord, SnapshotStatus
from app.domain.market import TradeDirection
from app.domain.opportunity import (
    P2P_ASSET_SCALE,
    Evaluation,
    Leg,
    Profitability,
    cycle_facts,
    evaluate_cycle,
    find_opportunities,
    make_leg,
    qualifies,
    rank,
)
from app.domain.precision import SettlementSide, financial_context, quantize, round_fiat
from app.domain.profitability import (
    NetProjection,
    ProjectionLine,
    ResolvedCosts,
    assess_cycle,
    net_after_friction,
    sending_charge,
)
from app.domain.provider import DataMode, FreshnessState
from app.domain.strategy import ExecutionAssumptions, ResultMode, Strategy

#: Snapshots closer together than this belong to one ingestion cycle (one simulation tick).
#: Requests inside a cycle are ~2 s apart; cycles are at least 30 s apart.
TICK_GAP_SECONDS: Final = 20
#: Uniform draws have this many decimal digits.
DRAW_DIGITS: Final = 9
_DRAW_SCALE: Final = 10**DRAW_DIGITS

SliceKey = tuple[TradeDirection, str]
CostsAt = Callable[[datetime], ResolvedCosts]


class TradeOutcome(StrEnum):
    COMPLETED = "COMPLETED"  # bought and sold; possibly a partial fill
    MISSED = "MISSED"  # not entered after all (see MissReason): nothing paid
    CANCELLED = "CANCELLED"  # the buy counterparty cancelled before payment: nothing paid
    TIMED_OUT = "TIMED_OUT"  # paid, window expired: the sending charge is lost, payment refunded
    STRANDED = "STRANDED"  # bought, never sold within the hold limit: written down to zero
    ABANDONED = "ABANDONED"  # still open when the run ended: no result


class MissReason(StrEnum):
    DATA_GAP = "DATA_GAP"  # no fresh snapshot of a slice when the order would be placed
    AD_GONE = "AD_GONE"  # the buy or the sell ad was no longer listed
    NO_LONGER_QUALIFIES = "NO_LONGER_QUALIFIES"  # at the new prices: gate, thresholds or rules
    CAPITAL = "CAPITAL"  # the cycle now needs more capital than is free
    PARTIAL_UNSELLABLE = "PARTIAL_UNSELLABLE"  # the partial fill would not pass the gate


class FrictionCode(StrEnum):
    TIMEOUT_SENDING_CHARGE = "TIMEOUT_SENDING_CHARGE"
    TRANSFER_FAILURE = "TRANSFER_FAILURE"
    COST_STRESS = "COST_STRESS"
    STRANDED_WRITE_DOWN = "STRANDED_WRITE_DOWN"


class FrictionLine(CostModel):
    """A cost of execution, from the assumptions. Not a tariff: shown apart from the gate's."""

    code: FrictionCode
    amount: Decimal = Field(ge=0)


class SimulatedTrade(CostModel):
    """One cycle the strategy entered (or tried to), and what became of it. Always PAPER."""

    result_mode: ResultMode = ResultMode.PAPER
    sequence: int = Field(ge=1)
    opportunity_key: str
    outcome: TradeOutcome
    miss_reason: MissReason | None = None
    detected_at: AwareDatetime
    #: When the outcome was settled (the sale, the failure, or the end of the run).
    decided_at: AwareDatetime
    #: Capital was locked from ``locked_at`` to ``released_at`` (None: nothing was locked).
    locked_at: AwareDatetime | None = None
    released_at: AwareDatetime | None = None
    capital_locked: Decimal = Field(default=Decimal(0), ge=0)
    buy_rail: str
    sell_rail: str
    buy_advertisement_id: str
    sell_advertisement_id: str
    buy_price: Decimal | None = None
    sell_price: Decimal | None = None
    detected_quantity: Decimal
    quantity: Decimal | None = None
    partial_fill: bool = False
    transfer_failed: bool = False
    fiat_paid: Decimal | None = None
    fiat_received: Decimal | None = None
    capital_required: Decimal | None = None
    #: The gate's projected net figure at the sale, before execution friction.
    projected_net: Decimal | None = None
    lines: tuple[ProjectionLine, ...] = ()
    friction: tuple[FrictionLine, ...] = ()
    #: The result: projected net less friction; zero when nothing was paid; None if unknown.
    net_profit: Decimal | None = None
    cost_profile_sha256: str | None = None

    @property
    def friction_total(self) -> Decimal:
        with financial_context():
            return sum((f.amount for f in self.friction), Decimal(0))


class TradeLog(CostModel):
    trades: tuple[SimulatedTrade, ...]


def results_sha256(trades: Sequence[SimulatedTrade]) -> str:
    """Identifies a run's results exactly: equal hashes mean equal trades, bit for bit."""

    return content_hash(TradeLog(trades=tuple(trades)))


def draws(seed: int, key: str, detected_at: datetime, count: int = 5) -> tuple[Decimal, ...]:
    """``count`` uniform numbers in [0, 1) with :data:`DRAW_DIGITS` digits, fixed by the inputs."""

    digest = hashlib.sha512(f"{seed}|{key}|{detected_at.isoformat()}".encode()).digest()
    if count > len(digest) // 8:
        raise ValueError("too many draws for one digest")
    with financial_context():
        return tuple(
            Decimal(int.from_bytes(digest[8 * i : 8 * i + 8], "big") % _DRAW_SCALE) / _DRAW_SCALE
            for i in range(count)
        )


# ----------------------------------------------------------------------------------------
# The recorded market
# ----------------------------------------------------------------------------------------


class MarketTimeline:
    """Successful snapshots per slice, oldest first, answering "what was known at ``t``?"."""

    def __init__(
        self, *, stale_after_seconds: int, data_mode: DataMode, strategy: Strategy
    ) -> None:
        self.stale_after = timedelta(seconds=stale_after_seconds)
        self.data_mode = data_mode
        self._pair = strategy.pair
        self._provider = strategy.provider_id
        self._times: dict[SliceKey, list[datetime]] = {}
        self._records: dict[SliceKey, list[SnapshotRecord]] = {}

    def add(self, record: SnapshotRecord) -> bool:
        """Keep an OK snapshot of the strategy's pair and provider. False when not kept."""

        if (
            record.status is not SnapshotStatus.OK
            or record.query.pair != self._pair
            or record.provider_id != self._provider
        ):
            return False
        if record.data_mode is not self.data_mode:
            raise ValueError("a run never mixes LIVE and MOCK snapshots")
        key = (record.query.direction, record.query.payment_method_id)
        times = self._times.setdefault(key, [])
        records = self._records.setdefault(key, [])
        index = bisect.bisect_right(times, record.observed_at)
        if index and times[index - 1] == record.observed_at:
            return False  # already known
        times.insert(index, record.observed_at)
        records.insert(index, record)
        return True

    def at(self, moment: datetime) -> dict[SliceKey, SnapshotRecord]:
        """The newest snapshot of each slice observed at or before ``moment``, if still fresh."""

        found: dict[SliceKey, SnapshotRecord] = {}
        for key, times in self._times.items():
            index = bisect.bisect_right(times, moment)
            if index and moment - times[index - 1] <= self.stale_after:
                found[key] = self._records[key][index - 1]
        return found

    def prune(self, before: datetime) -> None:
        """Forget snapshots older than ``before``, except the newest of them in each slice."""

        for key, times in self._times.items():
            index = bisect.bisect_left(times, before)
            if index > 1:
                del times[: index - 1]
                del self._records[key][: index - 1]

    def __len__(self) -> int:
        return sum(len(times) for times in self._times.values())


# ----------------------------------------------------------------------------------------
# Cycles in progress
# ----------------------------------------------------------------------------------------


class _Stage(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


@dataclass(slots=True)
class _Plan:
    """A sized cycle and the gate's projection for it."""

    buy: Leg
    sell: Leg
    quantity: Decimal
    projection: NetProjection
    worst_case_minutes: int | None
    cost_sha256: str | None


@dataclass(slots=True)
class _Cycle:
    sequence: int
    key: str
    detected_at: datetime
    evaluation: Evaluation
    reserved: Decimal
    stage: _Stage
    due: datetime
    luck: tuple[Decimal, ...]
    plan: _Plan | None = None
    bought_at: datetime | None = None
    partial: bool = False
    deadline: datetime | None = None
    last_attempt: datetime | None = None

    @property
    def ads(self) -> tuple[str, str]:
        return (self.evaluation.buy.ad.advertisement_id, self.evaluation.sell.ad.advertisement_id)


@dataclass(order=True, slots=True)
class _Lock:
    released_at: datetime
    sequence: int
    capital: Decimal = field(compare=False)


@dataclass(slots=True)
class SimulatorState:
    """What a paper run reports while it runs."""

    ticks: int = 0
    last_tick_at: datetime | None = None
    detected: int = 0
    open_cycles: int = 0
    capital_locked: Decimal = Decimal(0)
    cost_fingerprints: set[str] = field(default_factory=set)


class Simulator:
    """Advances one strategy through recorded time. Call :meth:`advance` once per tick."""

    def __init__(
        self,
        *,
        strategy: Strategy,
        assumptions: ExecutionAssumptions,
        seed: int,
        costs_at: CostsAt,
        timeline: MarketTimeline,
        asset_scale: int = P2P_ASSET_SCALE,
    ) -> None:
        self.strategy = strategy
        self.assumptions = assumptions
        self.seed = seed
        self.timeline = timeline
        self._costs_at = costs_at
        self._scale = asset_scale
        self._freshness = (
            FreshnessState.MOCK if timeline.data_mode is DataMode.MOCK else FreshnessState.LIVE
        )
        self._cycles: dict[int, _Cycle] = {}
        self._locks: list[_Lock] = []
        #: Opportunity key -> when it may be entered again.
        self._key_free_at: dict[str, datetime] = {}
        self._busy_ads: set[str] = set()
        self._reserved = Decimal(0)
        self._sequence = 0
        self.state = SimulatorState()

    # --- capital ------------------------------------------------------------------------
    @property
    def capital_in_use(self) -> Decimal:
        with financial_context():
            return sum((lock.capital for lock in self._locks), Decimal(0)) + self._reserved

    def _free_capital(self) -> Decimal:
        with financial_context():
            return self.strategy.capital_limit - self.capital_in_use

    def _open_count(self) -> int:
        return len(self._cycles) + len(self._locks)

    # --- the clock --------------------------------------------------------------------------
    def advance(self, now: datetime) -> list[SimulatedTrade]:
        """Everything that happens up to ``now``, then detection on the market at ``now``.

        Returns the trades whose outcome was settled during this tick.
        """

        if self.state.last_tick_at is not None and now < self.state.last_tick_at:
            raise ValueError("time only moves forward")
        settled = self._run_until(now)
        self._detect(now)
        settled += self._run_until(now)
        self.state.ticks += 1
        self.state.last_tick_at = now
        self.state.open_cycles = len(self._cycles)
        self.state.capital_locked = self.capital_in_use
        return settled

    def finish(self, end: datetime) -> list[SimulatedTrade]:
        """End the run at ``end``: what is still open is ABANDONED, without a result."""

        settled = self._run_until(end)
        for cycle in sorted(self._cycles.values(), key=lambda c: c.sequence):
            plan = cycle.plan
            settled.append(
                self._trade(
                    cycle,
                    TradeOutcome.ABANDONED,
                    decided_at=end,
                    locked_at=cycle.bought_at if plan else None,
                    released_at=end if plan else None,
                    capital=plan.projection.capital_required if plan else Decimal(0),
                    net=None,
                )
            )
        self._cycles.clear()
        self._reserved = Decimal(0)
        self.state.open_cycles = 0
        return settled

    def _run_until(self, now: datetime) -> list[SimulatedTrade]:
        """Process releases and due steps in time order (releases first on equal times)."""

        settled: list[SimulatedTrade] = []
        while True:
            due = [
                c
                for c in self._cycles.values()
                if c.due <= now and (c.last_attempt is None or now > c.last_attempt)
            ]
            step = min(due, key=lambda c: (c.due, c.sequence), default=None)
            lock = self._locks[0] if self._locks else None
            if (
                lock is not None
                and lock.released_at <= now
                and (step is None or lock.released_at <= step.due)
            ):
                self._locks.pop(0)
                continue
            if step is None:
                return settled
            trade = self._step(step, now)
            if trade is not None:
                settled.append(trade)

    # --- detection --------------------------------------------------------------------------
    def _market_legs(self, moment: datetime) -> tuple[dict[str, list[Leg]], dict[str, list[Leg]]]:
        buys: dict[str, list[Leg]] = {}
        sells: dict[str, list[Leg]] = {}
        strategy = self.strategy
        for (direction, rail), record in sorted(self.timeline.at(moment).items()):
            if direction is TradeDirection.USER_BUYS_ASSET:
                if strategy.buy_rails and rail not in strategy.buy_rails:
                    continue
                target = buys
            else:
                if strategy.sell_rails and rail not in strategy.sell_rails:
                    continue
                target = sells
            target[rail] = [
                make_leg(direction, rail, record.observed_at, ad) for ad in record.advertisements
            ]
        return buys, sells

    def _enters(self, evaluation: Evaluation) -> bool:
        return (
            evaluation.profitability is Profitability.NET_PROFITABLE
            and qualifies(evaluation, self.strategy.thresholds)
            and self.strategy.allows(*evaluation.rail_pair)
        )

    def _costs(self, moment: datetime) -> ResolvedCosts:
        costs = self._costs_at(moment)
        if costs.fingerprint is not None:
            self.state.cost_fingerprints.add(costs.fingerprint)
        return costs

    def _detect(self, now: datetime) -> None:
        buys, sells = self._market_legs(now)
        if not buys or not sells:
            return
        costs = self._costs(now)
        found = find_opportunities(
            buys,
            sells,
            pair=self.strategy.pair,
            provider_id=self.strategy.provider_id,
            data_mode=self.timeline.data_mode,
            freshness=self._freshness,
            costs=costs,
            thresholds=self.strategy.thresholds,
        )
        for evaluation in rank(found.values()):
            if self._open_count() >= self.strategy.max_open_cycles:
                return
            free_at = self._key_free_at.get(evaluation.key)
            ads = (evaluation.buy.ad.advertisement_id, evaluation.sell.ad.advertisement_id)
            if (free_at is not None and now < free_at) or set(ads) & self._busy_ads:
                continue
            if not self._enters(evaluation):
                continue
            plan = self._size(evaluation, costs)
            if plan is None or plan.projection.capital_required > self._free_capital():
                continue
            self._sequence += 1
            self.state.detected += 1
            cycle = _Cycle(
                sequence=self._sequence,
                key=evaluation.key,
                detected_at=now,
                evaluation=evaluation,
                reserved=plan.projection.capital_required,
                stage=_Stage.BUY,
                due=now + timedelta(seconds=self.assumptions.detection_latency_seconds),
                luck=draws(self.seed, evaluation.key, now),
            )
            self._cycles[cycle.sequence] = cycle
            with financial_context():
                self._reserved += cycle.reserved
            self._busy_ads.update(ads)
            self._key_free_at[evaluation.key] = datetime.max.replace(tzinfo=now.tzinfo)

    # --- pricing through the gate ---------------------------------------------------------
    def _price(
        self, buy: Leg, sell: Leg, quantity: Decimal, costs: ResolvedCosts
    ) -> NetProjection | None:
        facts = cycle_facts(
            buy,
            sell,
            quantity,
            pair=self.strategy.pair,
            data_mode=self.timeline.data_mode,
            freshness=self._freshness,
            asset_scale=self._scale,
        )
        gate, projection = assess_cycle(facts, costs)
        return projection if gate.passed else None

    def _clears(self, projection: NetProjection) -> bool:
        strategy = self.strategy
        return (
            projection.net_profit > strategy.min_net_profit
            and projection.net_return_ratio >= strategy.min_net_return_ratio
        )

    def _size(self, evaluation: Evaluation, costs: ResolvedCosts) -> _Plan | None:
        """The evaluator's cycle, reduced to the strategy's size rule if needed."""

        projection = evaluation.projection
        if projection is None:
            return None
        quantity = evaluation.quantity
        cap = self.strategy.max_trade_capital
        if cap is not None and evaluation.fiat_paid > cap:
            with financial_context():
                quantity = quantize(cap / evaluation.buy.ad.price, self._scale, ROUND_FLOOR)
            if quantity <= 0:
                return None
            resized = self._price(evaluation.buy, evaluation.sell, quantity, costs)
            if resized is None or not self._clears(resized):
                return None
            projection = resized
        return _Plan(
            buy=evaluation.buy,
            sell=evaluation.sell,
            quantity=quantity,
            projection=projection,
            worst_case_minutes=evaluation.worst_case_minutes,
            cost_sha256=costs.fingerprint,
        )

    # --- steps ------------------------------------------------------------------------------
    def _step(self, cycle: _Cycle, now: datetime) -> SimulatedTrade | None:
        if cycle.stage is _Stage.BUY:
            return self._buy(cycle)
        return self._sell(cycle, now)

    def _end(self, cycle: _Cycle, release_key_at: datetime) -> None:
        del self._cycles[cycle.sequence]
        with financial_context():
            self._reserved -= cycle.reserved
        cycle.reserved = Decimal(0)
        self._busy_ads.difference_update(cycle.ads)
        self._key_free_at[cycle.key] = release_key_at + timedelta(
            seconds=self.strategy.cooldown_seconds
        )

    def _miss(self, cycle: _Cycle, reason: MissReason) -> SimulatedTrade:
        self._end(cycle, cycle.due)
        return self._trade(
            cycle, TradeOutcome.MISSED, decided_at=cycle.due, net=Decimal(0), reason=reason
        )

    def _lock_until(self, cycle: _Cycle, plan: _Plan, earliest: datetime) -> datetime:
        """Capital comes back no sooner than the cycle's worst-case time after the buy."""

        assert cycle.bought_at is not None
        minutes = plan.worst_case_minutes
        if minutes is None:
            minutes = self.assumptions.cycle_minutes_when_unknown
        return max(earliest, cycle.bought_at + timedelta(minutes=minutes))

    def _hold(self, cycle: _Cycle, plan: _Plan, released_at: datetime) -> None:
        capital = plan.projection.capital_required
        self._locks.append(_Lock(released_at, cycle.sequence, capital))
        self._locks.sort()
        self._end(cycle, released_at)

    def _buy(self, cycle: _Cycle) -> SimulatedTrade | None:
        """At ``t1``: re-check the cycle on the market as recorded then, and place the buy."""

        moment, a = cycle.due, self.assumptions
        e = cycle.evaluation
        market = self.timeline.at(moment)
        buy_rail, sell_rail = e.rail_pair
        buy_record = market.get((TradeDirection.USER_BUYS_ASSET, buy_rail))
        sell_record = market.get((TradeDirection.USER_SELLS_ASSET, sell_rail))
        if buy_record is None or sell_record is None:
            return self._miss(cycle, MissReason.DATA_GAP)
        buy_ad = next(
            (
                x
                for x in buy_record.advertisements
                if x.advertisement_id == e.buy.ad.advertisement_id
            ),
            None,
        )
        sell_ad = next(
            (
                x
                for x in sell_record.advertisements
                if x.advertisement_id == e.sell.ad.advertisement_id
            ),
            None,
        )
        if buy_ad is None or sell_ad is None:
            return self._miss(cycle, MissReason.AD_GONE)
        costs = self._costs(moment)
        if moment == cycle.detected_at:
            current: Evaluation | None = e  # the same market: the detection's own evaluation
        else:
            current = evaluate_cycle(
                make_leg(TradeDirection.USER_BUYS_ASSET, buy_rail, buy_record.observed_at, buy_ad),
                make_leg(
                    TradeDirection.USER_SELLS_ASSET, sell_rail, sell_record.observed_at, sell_ad
                ),
                pair=self.strategy.pair,
                provider_id=self.strategy.provider_id,
                data_mode=self.timeline.data_mode,
                freshness=self._freshness,
                costs=costs,
                asset_scale=self._scale,
            )
        if current is None or not self._enters(current):
            return self._miss(cycle, MissReason.NO_LONGER_QUALIFIES)
        plan = self._size(current, costs)
        if plan is None:
            return self._miss(cycle, MissReason.NO_LONGER_QUALIFIES)

        cancel, timeout, partial, ratio, _transfer = cycle.luck
        cycle.bought_at = moment
        if partial < a.partial_fill_probability:
            with financial_context():
                share = a.partial_fill_min_ratio + (1 - a.partial_fill_min_ratio) * ratio
                quantity = quantize(plan.quantity * share, self._scale, ROUND_FLOOR)
            if 0 < quantity < plan.quantity:
                projection = self._price(plan.buy, plan.sell, quantity, costs)
                if projection is None or not self._clears(projection):
                    return self._miss(cycle, MissReason.PARTIAL_UNSELLABLE)
                plan.quantity, plan.projection, cycle.partial = quantity, projection, True
        capital = plan.projection.capital_required
        with financial_context():
            needed = capital - cycle.reserved
        if needed > 0 and needed > self._free_capital():
            return self._miss(cycle, MissReason.CAPITAL)
        cycle.plan = plan
        with financial_context():
            self._reserved += needed
        cycle.reserved = capital

        completion = moment + timedelta(seconds=a.buy_completion_seconds)
        if cancel < a.cancel_probability:
            released = self._lock_until(cycle, plan, completion)
            self._hold(cycle, plan, released)
            return self._trade(
                cycle,
                TradeOutcome.CANCELLED,
                decided_at=moment,
                locked_at=moment,
                released_at=released,
                capital=capital,
                net=Decimal(0),
            )
        if timeout < a.timeout_probability:
            refunded = completion + timedelta(seconds=a.refund_delay_seconds)
            released = self._lock_until(cycle, plan, refunded)
            lost = sending_charge(plan.projection)
            self._hold(cycle, plan, released)
            return self._trade(
                cycle,
                TradeOutcome.TIMED_OUT,
                decided_at=completion,
                locked_at=moment,
                released_at=released,
                capital=capital,
                net=net_after_friction(None, [lost]),
                friction=(FrictionLine(code=FrictionCode.TIMEOUT_SENDING_CHARGE, amount=lost),),
                with_buy=True,
            )
        cycle.stage = _Stage.SELL
        cycle.due = completion
        cycle.deadline = completion + timedelta(seconds=a.max_hold_seconds)
        return self._sell(cycle, moment) if completion == moment else None

    def _sell(self, cycle: _Cycle, now: datetime) -> SimulatedTrade | None:
        """At ``t2`` and later: sell into the original ad, else the best ad that takes the size."""

        plan, deadline = cycle.plan, cycle.deadline
        assert plan is not None
        assert deadline is not None
        assert cycle.bought_at is not None
        moment = cycle.due if cycle.last_attempt is None else now
        if moment > deadline:
            return self._strand(cycle, plan, deadline)
        cycle.last_attempt = moment
        sold: tuple[Leg, NetProjection] | None = None
        if moment == cycle.bought_at:
            sold = (plan.sell, plan.projection)  # the market the buy was priced on
        else:
            rail = plan.sell.payment_method_id
            record = self.timeline.at(moment).get((TradeDirection.USER_SELLS_ASSET, rail))
            if record is not None:
                costs = self._costs(moment)
                original = plan.sell.ad.advertisement_id
                ads = sorted(
                    record.advertisements, key=lambda x: (x.advertisement_id != original, x.rank)
                )
                for ad in ads:
                    leg = make_leg(TradeDirection.USER_SELLS_ASSET, rail, record.observed_at, ad)
                    projection = self._price(plan.buy, leg, plan.quantity, costs)
                    if projection is not None:
                        sold = (leg, projection)
                        plan.cost_sha256 = costs.fingerprint
                        break
        if sold is None:
            if moment >= deadline:
                return self._strand(cycle, plan, deadline)
            return None  # retried on the next tick
        leg, projection = sold
        a = self.assumptions
        friction: list[FrictionLine] = []
        released_after = moment
        transfer_failed = cycle.luck[4] < a.transfer_failure_probability
        if a.cost_stress_ratio > 0:
            stress = round_fiat(
                a.cost_stress_ratio * projection.capital_required,
                self._minor,
                SettlementSide.PAY,
            )
            friction.append(FrictionLine(code=FrictionCode.COST_STRESS, amount=stress))
        if transfer_failed:
            released_after = moment + timedelta(seconds=a.transfer_failure_delay_seconds)
            friction.append(
                FrictionLine(code=FrictionCode.TRANSFER_FAILURE, amount=a.transfer_failure_cost)
            )
        plan.sell, plan.projection = leg, projection
        released = self._lock_until(cycle, plan, moment)
        if transfer_failed:
            released = max(released, released_after)
        net = net_after_friction(projection, [f.amount for f in friction])
        self._hold(cycle, plan, released)
        return self._trade(
            cycle,
            TradeOutcome.COMPLETED,
            decided_at=moment,
            locked_at=cycle.bought_at,
            released_at=released,
            capital=projection.capital_required,
            net=net,
            friction=tuple(friction),
            with_buy=True,
            with_sale=True,
            transfer_failed=transfer_failed,
        )

    def _strand(self, cycle: _Cycle, plan: _Plan, deadline: datetime) -> SimulatedTrade:
        capital = plan.projection.capital_required
        released = self._lock_until(cycle, plan, deadline)
        self._hold(cycle, plan, released)
        return self._trade(
            cycle,
            TradeOutcome.STRANDED,
            decided_at=deadline,
            locked_at=cycle.bought_at,
            released_at=released,
            capital=capital,
            net=net_after_friction(None, [capital]),
            friction=(FrictionLine(code=FrictionCode.STRANDED_WRITE_DOWN, amount=capital),),
            with_buy=True,
        )

    @property
    def _minor(self) -> int:
        return get_fiat_currency(self.strategy.fiat).minor_units

    # --- records ----------------------------------------------------------------------------
    def _trade(
        self,
        cycle: _Cycle,
        outcome: TradeOutcome,
        *,
        decided_at: datetime,
        net: Decimal | None,
        locked_at: datetime | None = None,
        released_at: datetime | None = None,
        capital: Decimal = Decimal(0),
        reason: MissReason | None = None,
        friction: tuple[FrictionLine, ...] = (),
        with_buy: bool = False,
        with_sale: bool = False,
        transfer_failed: bool = False,
    ) -> SimulatedTrade:
        e, plan = cycle.evaluation, cycle.plan
        projection = plan.projection if plan is not None else None
        bought = with_buy and plan is not None and projection is not None
        sold = with_sale and bought
        buy_ad = plan.buy.ad if plan is not None else e.buy.ad
        sell_ad = plan.sell.ad if plan is not None else e.sell.ad
        return SimulatedTrade(
            sequence=cycle.sequence,
            opportunity_key=cycle.key,
            outcome=outcome,
            miss_reason=reason,
            detected_at=cycle.detected_at,
            decided_at=decided_at,
            locked_at=locked_at,
            released_at=released_at,
            capital_locked=capital,
            buy_rail=e.buy.payment_method_id,
            sell_rail=e.sell.payment_method_id,
            buy_advertisement_id=buy_ad.advertisement_id,
            sell_advertisement_id=sell_ad.advertisement_id,
            buy_price=buy_ad.price if bought else None,
            sell_price=sell_ad.price if sold else None,
            detected_quantity=e.quantity,
            quantity=plan.quantity if bought and plan is not None else None,
            partial_fill=cycle.partial and bought,
            transfer_failed=transfer_failed,
            fiat_paid=projection.fiat_paid if bought and projection else None,
            fiat_received=projection.fiat_received if sold and projection else None,
            capital_required=projection.capital_required if bought and projection else None,
            projected_net=projection.net_profit if sold and projection else None,
            lines=projection.lines if sold and projection else (),
            friction=friction,
            net_profit=net,
            cost_profile_sha256=plan.cost_sha256 if plan is not None else None,
        )


# ----------------------------------------------------------------------------------------
# A backtest: every recorded snapshot of a window, in order
# ----------------------------------------------------------------------------------------


class InputDigest:
    """Running SHA-256 over the snapshots a run consumed, in the order it consumed them."""

    def __init__(self) -> None:
        self._hash = hashlib.sha256()
        self.count = 0

    def add(self, record: SnapshotRecord) -> None:
        self._hash.update(content_hash(record).encode())
        self.count += 1

    def hexdigest(self) -> str:
        return self._hash.hexdigest()


def ticks(
    records: Iterable[SnapshotRecord], gap_seconds: int = TICK_GAP_SECONDS
) -> Iterator[tuple[datetime, list[SnapshotRecord]]]:
    """Group time-ordered snapshots into ingestion cycles: ``(tick time, snapshots)``."""

    gap = timedelta(seconds=gap_seconds)
    batch: list[SnapshotRecord] = []
    for record in records:
        if batch and record.observed_at < batch[-1].observed_at:
            raise ValueError("snapshots must be in time order")
        if batch and record.observed_at - batch[-1].observed_at > gap:
            yield batch[-1].observed_at, batch
            batch = []
        batch.append(record)
    if batch:
        yield batch[-1].observed_at, batch


@dataclass(frozen=True, slots=True)
class BacktestOutcome:
    trades: tuple[SimulatedTrade, ...]
    inputs_sha256: str
    snapshots: int
    ticks: int
    cost_fingerprints: tuple[str, ...]
    first_observed_at: datetime | None
    last_observed_at: datetime | None

    @property
    def results_sha256(self) -> str:
        return results_sha256(self.trades)


def lookback(assumptions: ExecutionAssumptions, stale_after_seconds: int) -> timedelta:
    """How far back a step can still look: snapshots older than this may be pruned."""

    a = assumptions
    return timedelta(
        seconds=a.detection_latency_seconds
        + a.buy_completion_seconds
        + a.max_hold_seconds
        + stale_after_seconds
    )


def run_backtest(
    records: Iterable[SnapshotRecord],
    *,
    strategy: Strategy,
    assumptions: ExecutionAssumptions,
    seed: int,
    costs_at: CostsAt,
    data_mode: DataMode,
    stale_after_seconds: int,
    end: datetime,
    tick_gap_seconds: int = TICK_GAP_SECONDS,
) -> BacktestOutcome:
    """Replay ``records`` (time-ordered) through the strategy and end the run at ``end``."""

    timeline = MarketTimeline(
        stale_after_seconds=stale_after_seconds, data_mode=data_mode, strategy=strategy
    )
    simulator = Simulator(
        strategy=strategy,
        assumptions=assumptions,
        seed=seed,
        costs_at=costs_at,
        timeline=timeline,
    )
    digest = InputDigest()
    trades: list[SimulatedTrade] = []
    horizon = lookback(assumptions, stale_after_seconds)
    first: datetime | None = None
    last: datetime | None = None
    for moment, batch in ticks(records, tick_gap_seconds):
        if moment > end:
            break
        for record in batch:
            if timeline.add(record):
                digest.add(record)
                first = first or record.observed_at
                last = record.observed_at
        trades += simulator.advance(moment)
        timeline.prune(moment - horizon)
    trades += simulator.finish(end)
    return BacktestOutcome(
        trades=tuple(sorted(trades, key=lambda t: t.sequence)),
        inputs_sha256=digest.hexdigest(),
        snapshots=digest.count,
        ticks=simulator.state.ticks,
        cost_fingerprints=tuple(sorted(simulator.state.cost_fingerprints)),
        first_observed_at=first,
        last_observed_at=last,
    )
