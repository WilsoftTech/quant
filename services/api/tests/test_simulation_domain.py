"""The Phase 06 simulation core: replay, execution model, metrics (pure, no database)."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.domain.ingestion import SnapshotRecord
from app.domain.opportunity import evaluate_cycle, make_leg
from app.domain.performance import compute_metrics, equity_curve, max_drawdown, scenarios
from app.domain.profitability import ResolvedCosts
from app.domain.provider import DataMode, FreshnessState
from app.domain.simulation import (
    MarketTimeline,
    MissReason,
    SimulatedTrade,
    TradeOutcome,
    draws,
    results_sha256,
    ticks,
)
from app.domain.strategy import (
    ExecutionAssumptions,
    ResultMode,
    Strategy,
    strategy_version,
)
from tests.cost_helpers import AIRTEL, MTN, T0, approved, book, settlement, verified_book
from tests.opportunity_helpers import PAIR
from tests.simulation_helpers import (
    BUY,
    INTERVAL,
    SELL,
    STALE_AFTER,
    backtest,
    buy_ad,
    recorded,
    sell_ad,
    snapshot,
    strategy,
)

D = Decimal
FRICTIONLESS = ExecutionAssumptions.frictionless()


def only(**changes: object) -> ExecutionAssumptions:
    """No friction except ``changes``."""

    return FRICTIONLESS.model_copy(update=changes)


def harsh(**overrides: object) -> ExecutionAssumptions:
    """High failure rates and every delay, so a handful of seeds exercises every branch."""

    values: dict[str, object] = {
        "detection_latency_seconds": 45,
        "buy_completion_seconds": 300,
        "max_hold_seconds": 600,
        "cancel_probability": D("0.2"),
        "timeout_probability": D("0.2"),
        "partial_fill_probability": D("0.3"),
        "partial_fill_min_ratio": D("0.3"),
        "transfer_failure_probability": D("0.3"),
        "transfer_failure_delay_seconds": 1800,
        "transfer_failure_cost": D("2500"),
        "cost_stress_ratio": D("0.001"),
    }
    return ExecutionAssumptions.model_validate({**values, **overrides})


def net(trades: tuple[SimulatedTrade, ...]) -> Decimal:
    return sum((t.net_profit for t in trades if t.net_profit is not None), D(0))


# --- acceptance: frictionless equals the Phase 03 evaluator ------------------------------------


def test_frictionless_backtest_equals_the_evaluator_exactly() -> None:
    records = recorded(minutes=180)
    result = backtest(records)
    completed = [t for t in result.trades if t.outcome is TradeOutcome.COMPLETED]
    # Worst case of one cycle: two 15-minute payment windows plus two 5-minute route steps.
    assert [t.detected_at for t in completed] == [
        T0 + timedelta(minutes=m) for m in range(0, 180, 40)
    ]
    costs = ResolvedCosts(verified_book(), T0.date())
    for trade in completed:
        at = trade.detected_at
        expected = evaluate_cycle(
            make_leg(BUY, MTN, at, buy_ad()),
            make_leg(SELL, MTN, at, sell_ad()),
            pair=PAIR,
            provider_id="binance",
            data_mode=DataMode.LIVE,
            freshness=FreshnessState.LIVE,
            costs=costs,
        )
        assert expected is not None
        assert expected.projection is not None
        assert trade.projected_net == expected.net_profit == trade.net_profit
        assert trade.lines == expected.projection.lines
        assert trade.quantity == expected.quantity
        assert trade.fiat_paid == expected.fiat_paid
        assert trade.capital_required == expected.capital_required
        assert trade.decided_at == at
        assert trade.friction == ()
        assert trade.result_mode is ResultMode.PAPER


def test_frictionless_trades_use_every_rail_pair_the_evaluator_finds() -> None:
    from tests.cost_helpers import RETAINED, RETURNED

    def two_rails(tick: int, at):  # type: ignore[no-untyped-def]
        return [
            snapshot(BUY, at, buy_ad()),
            snapshot(SELL, at, sell_ad()),
            snapshot(SELL, at, sell_ad("s2", price="3790", methods=(AIRTEL,)), rail=AIRTEL),
        ]

    costs = ResolvedCosts(verified_book(RETAINED, RETURNED), T0.date())
    result = backtest(recorded(two_rails, minutes=5), costs=costs)
    # The ad b1 is in one open cycle at a time: the better (Airtel) cycle takes it first, and
    # the MTN cycle only gets it on the next tick, once that sale is done.
    first, second = result.trades[:2]
    assert (first.buy_rail, first.sell_rail, first.detected_at) == (MTN, AIRTEL, T0)
    assert (second.buy_rail, second.sell_rail, second.detected_at) == (MTN, MTN, T0 + INTERVAL)


# --- acceptance: reproducible bit for bit ---------------------------------------------------------


def test_backtest_is_reproducible_bit_for_bit() -> None:
    records = recorded(minutes=240)
    first = backtest(records, harsh(), seed=11)
    second = backtest(list(records), harsh(), seed=11)
    assert first.trades == second.trades
    assert first.results_sha256 == second.results_sha256
    assert first.inputs_sha256 == second.inputs_sha256
    assert len({t.outcome for t in first.trades}) >= 3  # the failure model really ran


def test_seed_and_inputs_change_the_hashes() -> None:
    records = recorded(minutes=240)
    base = backtest(records, harsh(), seed=11)
    assert backtest(records, harsh(), seed=12).results_sha256 != base.results_sha256
    shorter = backtest(records[:-2], harsh(), seed=11, end=records[-1].observed_at)
    assert shorter.inputs_sha256 != base.inputs_sha256


def test_draws_are_fixed_by_seed_key_and_time() -> None:
    a = draws(1, "k", T0)
    assert a == draws(1, "k", T0)
    assert a != draws(2, "k", T0)
    assert a != draws(1, "k", T0 + INTERVAL)
    assert all(D(0) <= x < 1 and x == x.quantize(D("1e-9")) for x in a)
    with pytest.raises(ValueError):
        draws(1, "k", T0, count=9)


# --- acceptance: at constant prices friction never helps ---------------------------------------


@pytest.mark.parametrize("seed", range(40))
def test_failures_and_latency_never_increase_pnl_at_constant_prices(seed: int) -> None:
    records = recorded(minutes=300)
    ideal = net(backtest(records, FRICTIONLESS, seed=seed).trades)
    assert ideal > 0
    for assumptions in (
        harsh(),
        harsh(cancel_probability=D(0), timeout_probability=D(0)),
        ExecutionAssumptions(detection_latency_seconds=90, buy_completion_seconds=900),
        ExecutionAssumptions.conservative(),
    ):
        assert net(backtest(records, assumptions, seed=seed).trades) <= ideal


def test_more_latency_never_increases_pnl_at_constant_prices() -> None:
    records = recorded(minutes=300)
    results = [
        net(backtest(records, ExecutionAssumptions(detection_latency_seconds=s), seed=3).trades)
        for s in (0, 30, 120, 600)
    ]
    assert results == sorted(results, reverse=True)


# --- the execution model -----------------------------------------------------------------------


def test_an_ad_gone_before_the_order_is_a_miss() -> None:
    def vanishing(tick: int, at):  # type: ignore[no-untyped-def]
        buys = [buy_ad()] if tick == 0 else [buy_ad("b2", price="3755")]
        return [snapshot(BUY, at, *buys), snapshot(SELL, at, sell_ad())]

    result = backtest(
        recorded(vanishing, minutes=3), ExecutionAssumptions(detection_latency_seconds=60)
    )
    assert result.trades[0].outcome is TradeOutcome.MISSED
    assert result.trades[0].miss_reason is MissReason.AD_GONE
    assert result.trades[0].net_profit == 0
    assert result.trades[0].capital_locked == 0


def test_a_price_move_before_the_order_is_priced_at_the_new_price() -> None:
    def moving(tick: int, at):  # type: ignore[no-untyped-def]
        price = "3700" if tick == 0 else "3758"
        return [snapshot(BUY, at, buy_ad(price=price)), snapshot(SELL, at, sell_ad())]

    result = backtest(
        recorded(moving, minutes=3), ExecutionAssumptions(detection_latency_seconds=60)
    )
    assert result.trades[0].miss_reason is MissReason.NO_LONGER_QUALIFIES


def test_no_look_ahead_a_step_uses_only_what_was_recorded_by_then() -> None:
    def later_better(tick: int, at):  # type: ignore[no-untyped-def]
        # From minute 2 on the buy ad gets cheaper; an order placed at 0:30 cannot know that.
        price = "3700" if tick < 2 else "3600"
        return [snapshot(BUY, at, buy_ad(price=price)), snapshot(SELL, at, sell_ad())]

    result = backtest(recorded(later_better, minutes=4), only(detection_latency_seconds=30))
    first = result.trades[0]
    assert first.outcome is TradeOutcome.COMPLETED
    assert first.buy_price == D("3700")


def test_stale_data_when_the_order_is_due_is_a_data_gap() -> None:
    records = recorded(minutes=1)
    result = backtest(
        records,
        ExecutionAssumptions(detection_latency_seconds=STALE_AFTER + 10),
        end=T0 + timedelta(hours=1),
    )
    assert result.trades[0].miss_reason is MissReason.DATA_GAP


def test_sale_falls_back_to_another_ad_on_the_same_rail() -> None:
    def replaced(tick: int, at):  # type: ignore[no-untyped-def]
        sells = [sell_ad()] if tick < 3 else [sell_ad("s9", price="3750")]
        return [snapshot(BUY, at, buy_ad()), snapshot(SELL, at, *sells)]

    result = backtest(
        recorded(replaced, minutes=10), only(buy_completion_seconds=300, max_hold_seconds=600)
    )
    first = result.trades[0]
    assert first.outcome is TradeOutcome.COMPLETED
    assert (first.sell_advertisement_id, first.sell_price) == ("s9", D("3750"))
    assert first.projected_net is not None
    assert first.net_profit == first.projected_net


def test_unsold_asset_is_stranded_and_written_down() -> None:
    def no_buyers(tick: int, at):  # type: ignore[no-untyped-def]
        records = [snapshot(BUY, at, buy_ad())]
        if tick < 2:
            records.append(snapshot(SELL, at, sell_ad()))
        return records

    result = backtest(
        recorded(no_buyers, minutes=30), only(buy_completion_seconds=300, max_hold_seconds=600)
    )
    trade = result.trades[0]
    assert trade.outcome is TradeOutcome.STRANDED
    assert trade.decided_at == T0 + timedelta(seconds=900)
    assert trade.capital_required is not None
    assert trade.net_profit == -trade.capital_required
    assert trade.friction[0].code.value == "STRANDED_WRITE_DOWN"


def test_cancel_and_timeout_outcomes() -> None:
    records = recorded(minutes=60)
    cancelled = backtest(records, only(cancel_probability=D("0.999999999")))
    trade = cancelled.trades[0]
    assert trade.outcome is TradeOutcome.CANCELLED
    assert trade.net_profit == 0
    assert trade.capital_locked > 0
    assert trade.released_at == T0 + timedelta(minutes=40)

    timed_out = backtest(records, only(timeout_probability=D("0.999999999")))
    trade = timed_out.trades[0]
    assert trade.outcome is TradeOutcome.TIMED_OUT
    assert trade.capital_required is not None
    assert trade.fiat_paid is not None
    assert trade.net_profit == -(trade.capital_required - trade.fiat_paid) < 0


def test_partial_fill_is_smaller_and_priced_by_the_gate() -> None:
    records = recorded(minutes=5)
    full = backtest(records).trades[0]
    partial = backtest(
        records,
        only(partial_fill_probability=D("0.999999999"), partial_fill_min_ratio=D("0.5")),
    ).trades[0]
    assert partial.partial_fill
    assert partial.quantity is not None
    assert full.quantity is not None
    assert D("0.5") * full.quantity <= partial.quantity < full.quantity
    assert partial.net_profit is not None
    assert full.net_profit is not None
    assert partial.net_profit < full.net_profit


def test_transfer_failure_costs_and_delays() -> None:
    records = recorded(minutes=120)
    failing = only(
        transfer_failure_probability=D("0.999999999"),
        transfer_failure_delay_seconds=7200,
        transfer_failure_cost=D("1500"),
    )
    trade = backtest(records, failing).trades[0]
    clean = backtest(records).trades[0]
    assert trade.transfer_failed
    assert trade.released_at == T0 + timedelta(hours=2)
    assert clean.net_profit is not None
    assert trade.net_profit == clean.net_profit - D("1500")


# --- the strategy's rules ----------------------------------------------------------------------


def test_capital_limit_and_open_cycles_bound_concurrency() -> None:
    def two_pairs(tick: int, at):  # type: ignore[no-untyped-def]
        return [
            snapshot(BUY, at, buy_ad(), buy_ad("b2", rank=2)),
            snapshot(SELL, at, sell_ad(), sell_ad("s2", rank=2)),
        ]

    records = recorded(two_pairs, minutes=10)
    assert len(backtest(records, plan=strategy(max_open_cycles=2)).trades) == 2
    assert len(backtest(records, plan=strategy(max_open_cycles=1)).trades) == 1
    one_cycle = backtest(records).trades[0].capital_required
    assert one_cycle is not None
    tight = strategy(capital_limit=one_cycle * D("1.5"))
    assert len(backtest(records, plan=tight).trades) == 1


def test_size_rule_caps_the_payment() -> None:
    result = backtest(recorded(minutes=5), plan=strategy(max_trade_capital=D("400000")))
    trade = result.trades[0]
    assert trade.fiat_paid is not None
    assert trade.fiat_paid <= D("400000")
    assert trade.quantity == D("108.10")


def test_thresholds_rails_and_cooldown() -> None:
    records = recorded(minutes=100)
    assert backtest(records, plan=strategy(min_net_profit=D("10000000"))).trades == ()
    assert backtest(records, plan=strategy(sell_rails=(AIRTEL,))).trades == ()
    assert backtest(records, plan=strategy(min_counterparty_score=D("1"))).trades == ()
    spaced = backtest(records, plan=strategy(cooldown_seconds=1200))
    assert [t.detected_at for t in spaced.trades] == [T0, T0 + timedelta(minutes=60)]


def test_no_trade_without_verified_costs_or_on_mock_data() -> None:
    records = recorded(minutes=30)
    unverified = ResolvedCosts(book([], [approved(settlement())]), T0.date())
    assert backtest(records, costs=unverified).trades == ()
    mock = [r.model_copy(update={"data_mode": DataMode.MOCK}) for r in records]
    assert backtest(mock, mode=DataMode.MOCK).trades == ()


def test_open_cycles_at_the_end_are_abandoned_without_a_result() -> None:
    records = recorded(minutes=3)
    result = backtest(records, only(buy_completion_seconds=3600, max_hold_seconds=600))
    trade = result.trades[0]
    assert trade.outcome is TradeOutcome.ABANDONED
    assert trade.net_profit is None


# --- timeline and ticks ------------------------------------------------------------------------


def test_timeline_answers_what_was_known_and_prunes() -> None:
    timeline = MarketTimeline(
        stale_after_seconds=STALE_AFTER, data_mode=DataMode.LIVE, strategy=strategy()
    )
    records = [snapshot(BUY, T0 + i * INTERVAL, buy_ad()) for i in range(5)]
    assert all(timeline.add(r) for r in records)
    assert not timeline.add(records[0])
    assert timeline.at(T0 - INTERVAL) == {}
    assert timeline.at(T0 + 90 * timedelta(seconds=1))[(BUY, MTN)] is records[1]
    assert timeline.at(T0 + timedelta(hours=1)) == {}  # stale
    timeline.prune(T0 + 3 * INTERVAL)
    assert len(timeline) == 3
    assert timeline.at(T0 + 3 * INTERVAL)[(BUY, MTN)] is records[3]
    other = snapshot(BUY, T0, buy_ad(), provider="mock")
    assert not timeline.add(other)
    with pytest.raises(ValueError):
        timeline.add(snapshot(BUY, T0 + timedelta(hours=2), buy_ad(), mode=DataMode.MOCK))


def test_ticks_group_one_ingestion_cycle() -> None:
    records: list[SnapshotRecord] = recorded(minutes=3)
    grouped = list(ticks(records))
    assert [len(batch) for _, batch in grouped] == [2, 2, 2]
    assert grouped[0][0] == T0
    spread = [snapshot(BUY, T0, buy_ad()), snapshot(SELL, T0 + timedelta(seconds=2), sell_ad())]
    assert [at for at, _ in ticks(spread)] == [T0 + timedelta(seconds=2)]
    with pytest.raises(ValueError):
        list(ticks(list(reversed(records))))


# --- metrics ---------------------------------------------------------------------------------


def test_metrics_formulas() -> None:
    records = recorded(minutes=300)
    result = backtest(records, harsh(), seed=5)
    trades = result.trades
    m = compute_metrics(
        trades,
        capital_limit=D("100000000"),
        window_start=T0,
        window_end=T0 + timedelta(minutes=300),
        fiat_minor_units=0,
    )
    filled = [t for t in trades if t.outcome is TradeOutcome.COMPLETED]
    assert m.trades == len(trades)
    assert m.filled == len(filled)
    assert m.net_profit == net(trades)
    assert m.net_profit == m.gross_profit - m.total_costs - m.total_buffers - m.total_friction
    assert sum(m.outcomes.values()) == m.trades
    assert m.hit_rate == (D(m.profitable) / D(m.filled)).quantize(D("1e-10"), "ROUND_FLOOR")
    assert m.return_on_capital <= m.net_profit / D("100000000")
    assert m.worst_net is not None
    assert m.best_net is not None
    assert m.worst_net <= m.best_net
    assert m.capital_utilisation is not None
    assert D(0) < m.capital_utilisation < 1
    assert m.result_mode is ResultMode.PAPER
    assert all(isinstance(line.amount, Decimal) for line in m.cost_breakdown)


def test_drawdown_and_equity_curve() -> None:
    base = backtest(recorded(minutes=5)).trades[0]

    def at(minutes: int, value: str) -> SimulatedTrade:
        return base.model_copy(
            update={"decided_at": T0 + timedelta(minutes=minutes), "net_profit": D(value)}
        )

    trades = (at(1, "100"), at(2, "-300"), at(3, "50"), at(4, "500"), at(5, "-100"))
    curve = equity_curve(reversed(trades))
    assert [v for _, v in curve] == [D(100), D(-200), D(-150), D(350), D(250)]
    assert max_drawdown(curve) == D(300)
    assert max_drawdown([(T0, D(-5))]) == D(5)  # a fall from the starting zero counts
    with pytest.raises(ArithmeticError):  # nets that the cost lines do not explain
        compute_metrics(
            trades,
            capital_limit=D("1000"),
            window_start=T0,
            window_end=T0 + timedelta(minutes=5),
            fiat_minor_units=0,
        )


def test_empty_run_metrics() -> None:
    m = compute_metrics(
        (), capital_limit=D("1000"), window_start=T0, window_end=T0, fiat_minor_units=0
    )
    assert (m.trades, m.net_profit) == (0, D(0))
    assert m.hit_rate is None
    assert m.average_net is None
    assert m.capital_utilisation is None
    assert m.max_drawdown == 0


def test_scenarios_sweep_latency_failures_and_costs() -> None:
    base = ExecutionAssumptions.conservative()
    found = {s.name: s.assumptions for s in scenarios(base)}
    assert found["frictionless"] == FRICTIONLESS
    assert found["base"] == base
    assert found["latency_4x"].detection_latency_seconds == 120
    assert found["no_failures"].cancel_probability == 0
    assert found["failures_2x"].cancel_probability == D("0.10")
    assert found["cost_stress_2"].cost_stress_ratio == D("0.01")


def test_scenario_results_differ_and_frictionless_is_best_at_constant_prices() -> None:
    records = recorded(minutes=300)
    results = {
        s.name: net(backtest(records, s.assumptions, seed=1).trades)
        for s in scenarios(ExecutionAssumptions.conservative())
    }
    assert results["frictionless"] == max(results.values())
    assert results["cost_stress_2"] < results["cost_stress_1"] <= results["base"]


# --- strategy model -----------------------------------------------------------------------------


def test_strategy_validation_and_versions() -> None:
    plan = strategy()
    version = strategy_version(plan, 1)
    assert version.label == "test-strategy v1"
    assert len(version.content_sha256) == 64
    assert strategy_version(strategy(), 1).content_sha256 == version.content_sha256
    assert (
        strategy_version(strategy(cooldown_seconds=1), 1).content_sha256 != version.content_sha256
    )
    with pytest.raises(ValidationError):
        version.model_validate({**version.model_dump(), "content_sha256": "0" * 64})
    for bad in (
        {"key": "Bad Key"},
        {"capital_limit": D(0)},
        {"fiat": "XXX"},
        {"buy_rails": ("MTN", "MTN")},
        {"buy_rails": ("bad rail",)},
        {"unknown": 1},
    ):
        with pytest.raises((ValidationError, ValueError)):
            strategy(**bad)
    assert plan.allows(MTN, AIRTEL)
    assert not strategy(buy_rails=(AIRTEL,)).allows(MTN, MTN)
    with pytest.raises(ValidationError):
        ExecutionAssumptions(cancel_probability=D(1))
    assert isinstance(plan, Strategy)


def test_results_hash_is_stable_for_equal_trades() -> None:
    trades = backtest(recorded(minutes=60)).trades
    assert results_sha256(trades) == results_sha256(tuple(t.model_copy() for t in trades))
    assert results_sha256(trades) != results_sha256(trades[:-1])


def test_simulated_trade_round_trips_through_json() -> None:
    trades = backtest(recorded(minutes=120), harsh(), seed=2).trades
    for trade in trades:
        again = SimulatedTrade.model_validate_json(trade.model_dump_json())
        assert again == trade
