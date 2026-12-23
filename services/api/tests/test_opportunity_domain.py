"""Opportunity-engine rules: evaluation, sizing, scoring, scanning, lifecycle.

Every tariff and price here is fictitious. Net figures and the gate: test_profitability.py.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from decimal import ROUND_FLOOR, Decimal
from itertools import count

import pytest

from app.domain.costs import TariffService
from app.domain.ingestion import AdvertisementRecord
from app.domain.market import LimitUnit, TradeDirection
from app.domain.merchant import MerchantGrade, score_merchant
from app.domain.opportunity import (
    Evaluation,
    EvaluationWarning,
    OpportunityKind,
    Profitability,
    SizeBound,
    Thresholds,
    evaluate_cycle,
    find_opportunities,
    qualifies,
    rank,
    top_per_rail_pair,
)
from app.domain.opportunity_lifecycle import (
    EndReason,
    MarketView,
    OpportunityState,
    TrackedOpportunity,
    advance,
)
from app.domain.precision import quantize
from app.domain.profitability import BlockerCode, ResolvedCosts
from app.domain.provider import DataMode, FreshnessState
from tests.cost_helpers import (
    AIRTEL,
    MTN,
    MTN_SEND,
    RETURNED,
    T0,
    bracket,
    no_costs,
    settlement,
    tariff,
    verified_costs,
)
from tests.opportunity_helpers import PAIR, ad, buy_leg, sell_leg

D = Decimal


def evaluate(
    buy_record: AdvertisementRecord | None = None,
    sell_record: AdvertisementRecord | None = None,
    *,
    cost: ResolvedCosts | None = None,
    sell_rail: str = MTN,
    freshness: FreshnessState = FreshnessState.LIVE,
    data_mode: DataMode = DataMode.LIVE,
) -> Evaluation | None:
    return evaluate_cycle(
        buy_leg(buy_record or ad("b1", price="3700", max_limit="200"), MTN),
        sell_leg(
            sell_record or ad("s1", price="3760", available="800", max_limit="300"), sell_rail
        ),
        pair=PAIR,
        provider_id="binance",
        data_mode=data_mode,
        freshness=freshness,
        costs=cost or no_costs(),
    )


# --- merchant score -----------------------------------------------------------------------------


def test_merchant_score_formula_and_grades() -> None:
    top = score_merchant(
        month_order_count=250, month_completion_ratio=D("0.99"), positive_feedback_ratio=D("0.98")
    )
    assert top.score == D("0.9890")  # 0.495 + 0.294 + 0.2
    assert top.grade is MerchantGrade.A
    assert not top.incomplete
    assert not top.low_history

    newcomer = score_merchant(
        month_order_count=4, month_completion_ratio=D("1"), positive_feedback_ratio=D("1")
    )
    assert newcomer.score == D("0.8080")
    assert newcomer.grade is MerchantGrade.C
    assert newcomer.low_history

    unknown = score_merchant(
        month_order_count=None, month_completion_ratio=None, positive_feedback_ratio=D("0.9")
    )
    assert unknown.score == D("0.2700")
    assert unknown.incomplete
    assert unknown.low_history
    assert unknown.grade is MerchantGrade.D


def test_merchant_score_rounds_down() -> None:
    # 0.5*0.33333 + 0.3*0.33333 + 0.2*0.33 = 0.332664 -> 0.3326
    result = score_merchant(
        month_order_count=33,
        month_completion_ratio=D("0.33333"),
        positive_feedback_ratio=D("0.33333"),
    )
    assert result.score == D("0.3326")


def test_merchant_score_rejects_percentages() -> None:
    with pytest.raises(ValueError, match="fractions"):
        score_merchant(
            month_order_count=1, month_completion_ratio=D("97.8"), positive_feedback_ratio=None
        )


# --- evaluation ---------------------------------------------------------------------------------


def test_net_profitable_cycle_matches_hand_calculation() -> None:
    costs = verified_costs()
    result = evaluate(cost=costs)
    assert result is not None
    assert result.kind is OpportunityKind.SAME_RAIL
    assert result.quantity == D("200")
    assert result.size_bound_by == (SizeBound.BUY_AD_LIMIT,)
    assert (result.fiat_paid, result.fiat_received) == (D("740000"), D("752000"))
    assert result.gross_profit == D("12000")
    assert result.gate.passed
    assert result.total_costs == D("4200")  # 500 + 0.5 % of 740,000
    assert result.net_profit == D("7800")
    assert result.capital_required == D("744200")
    assert result.net_return_ratio == quantize(D("7800") / D("744200"), 10, ROUND_FLOOR)
    assert result.gross_spread_ratio == quantize(D("60") / D("3700"), 10, ROUND_FLOOR)
    assert result.profitability is Profitability.NET_PROFITABLE
    assert result.worst_case_minutes == 15 + 15 + 5 + 5
    assert EvaluationWarning.LIMIT_UNIT_UNVERIFIED in result.warnings
    assert EvaluationWarning.RECEIVE_RAIL_LIMIT_UNKNOWN in result.warnings
    assert result.cost_profile_version == "test-operator v1"
    assert result.cost_profile_sha256 == costs.fingerprint
    assert qualifies(result, Thresholds())


def test_without_verified_costs_every_cycle_is_gross_only() -> None:
    result = evaluate()
    assert result is not None
    assert result.profitability is Profitability.GROSS_ONLY
    assert result.projection is None
    assert result.net_profit is None
    assert result.total_costs is None
    assert result.net_return_ratio is None
    assert [b.code for b in result.gate.blockers] == [BlockerCode.PROFILE_MISSING]
    assert EvaluationWarning.NO_CAPITAL_CEILING in result.warnings
    assert result.capital_required == result.fiat_paid
    assert qualifies(result, Thresholds())


def test_simulated_or_stale_data_stays_gross_even_with_verified_costs() -> None:
    for freshness, mode in (
        (FreshnessState.MOCK, DataMode.MOCK),
        (FreshnessState.LIVE, DataMode.MOCK),
        (FreshnessState.STALE, DataMode.LIVE),
    ):
        result = evaluate(cost=verified_costs(), freshness=freshness, data_mode=mode)
        assert result is not None
        assert result.profitability is Profitability.GROSS_ONLY
        assert result.net_profit is None


def test_an_evaluation_cannot_carry_a_net_figure_its_gate_does_not_allow() -> None:
    passed, blocked = evaluate(cost=verified_costs()), evaluate()
    assert passed is not None
    assert blocked is not None
    fields = {name: getattr(passed, name) for name in Evaluation.model_fields}
    for change in (
        {"gate": blocked.gate},
        {"projection": None},
        {"data_mode": DataMode.MOCK},
        {"profitability": Profitability.GROSS_ONLY},
    ):
        with pytest.raises(ValueError, match=r"gate|GROSS_ONLY"):
            Evaluation.model_validate({**fields, **change})
    withheld = passed.withheld(blocked.gate)
    assert withheld.net_profit is None
    assert withheld.profitability is Profitability.GROSS_ONLY
    assert withheld.gross_profit == passed.gross_profit


def test_spread_eaten_by_costs_is_not_an_opportunity() -> None:
    def costly(fixed: str) -> ResolvedCosts:
        return verified_costs(
            mtn_send=tariff(MTN_SEND, TariffService.WALLET_SEND, bracket(fixed=fixed))
        )

    result = evaluate(cost=costly("12000"))
    assert result is not None
    assert result.net_profit == D("0")  # 12,000 gross - 12,000 fee
    assert result.profitability is Profitability.NOT_PROFITABLE
    assert not qualifies(result, Thresholds())

    result = evaluate(cost=costly("12001"))
    assert result is not None
    assert result.net_profit == D("-1")
    assert not qualifies(result, Thresholds())


def test_thresholds() -> None:
    result = evaluate(cost=verified_costs())
    assert result is not None
    assert qualifies(result, Thresholds(min_net_profit=D("7799")))
    assert not qualifies(result, Thresholds(min_net_profit=D("7800")))
    assert qualifies(result, Thresholds(min_net_return_ratio=D("0.0104")))
    assert not qualifies(result, Thresholds(min_net_return_ratio=D("0.011")))
    weak = evaluate(
        ad("b1", price="3700", orders=2, completion="0.5", feedback="0.5"), cost=verified_costs()
    )
    assert weak is not None
    assert not qualifies(weak, Thresholds(min_counterparty_score=D("0.9")))


def test_no_positive_spread_means_no_evaluation() -> None:
    assert evaluate(ad("b1", price="3760"), ad("s1", price="3760")) is None
    assert evaluate(ad("b1", price="3761"), ad("s1", price="3760")) is None


def test_minimum_limits_above_the_executable_size_mean_no_cycle() -> None:
    small = ad("s1", price="3760", available="5")
    assert evaluate(ad("b1", price="3700", min_limit="10"), small) is None


def test_size_bounds_are_reported() -> None:
    result = evaluate(
        ad("b1", price="3700", available="50"), ad("s1", price="3760", available="50")
    )
    assert result is not None
    assert result.quantity == D("50")
    assert result.size_bound_by == (SizeBound.BUY_AD_QUANTITY, SizeBound.SELL_AD_QUANTITY)

    big = ad("b1", price="3700")
    result = evaluate(big, cost=verified_costs(profile=settlement(capital="1000000")))
    assert result is not None
    assert result.quantity == D("268.78")  # (1,000,000 - 5,500) / 3,700
    assert result.size_bound_by == (SizeBound.CAPITAL_CEILING,)
    assert result.capital_required <= D("1000000")
    assert result.gate.passed

    send = tariff(MTN_SEND, TariffService.WALLET_SEND, bracket("500", "370000", fixed="1"))
    result = evaluate(big, cost=verified_costs(mtn_send=send))
    assert result is not None
    assert result.quantity == D("100")
    assert result.size_bound_by == (SizeBound.SEND_RAIL_LIMIT,)

    half = evaluate(cost=verified_costs(profile=settlement(max_ad_share=D("0.1"))))
    assert half is not None
    assert half.quantity == D("80")  # a tenth of the 800 USDT sell ad
    assert half.gate.passed


def test_fiat_limits_are_converted_and_quantity_rounds_down() -> None:
    # max 1,000,000 UGX at 3,700 = 270.27027... USDT -> 270.27
    buy = ad("b1", price="3700", max_limit="1000000", min_limit="0", unit=LimitUnit.FIAT)
    result = evaluate(buy, ad("s1", price="3760", available="900", max_limit="900"))
    assert result is not None
    assert result.quantity == D("270.27")
    assert result.size_bound_by == (SizeBound.BUY_AD_LIMIT,)


def test_cash_flows_round_against_the_user() -> None:
    result = evaluate(
        ad("b1", price="3700.37", available="1.33", min_limit="0"),
        ad("s1", price="3760.41", min_limit="0"),
    )
    assert result is not None
    assert result.quantity == D("1.33")
    assert result.fiat_paid == D("4922")  # 4921.4921 rounds up
    assert result.fiat_received == D("5001")  # 5001.3453 rounds down


def test_cross_rail_cycle_follows_its_stated_route() -> None:
    result = evaluate(cost=verified_costs(RETURNED), sell_rail=AIRTEL)
    assert result is not None
    assert result.kind is OpportunityKind.CROSS_RAIL
    assert result.total_costs == D("5200")
    assert result.net_profit == D("6800")
    assert result.worst_case_minutes == 15 + 15 + 5 + 5 + 5
    assert result.key == f"binance|{MTN}|b1|{AIRTEL}|s1"

    unstated = evaluate(cost=verified_costs(), sell_rail=AIRTEL)
    assert unstated is not None
    assert unstated.profitability is Profitability.GROSS_ONLY
    assert [b.code for b in unstated.gate.blockers] == [BlockerCode.ROUTE_MISSING]


def test_legs_must_have_the_right_direction() -> None:
    with pytest.raises(ValueError, match="buy leg"):
        evaluate_cycle(
            sell_leg(ad("x")),
            sell_leg(ad("y")),
            pair=PAIR,
            provider_id="p",
            data_mode=DataMode.LIVE,
            freshness=FreshnessState.LIVE,
            costs=no_costs(),
        )


# --- scanning -----------------------------------------------------------------------------------


def test_find_opportunities_across_rails_and_top_per_rail_pair() -> None:
    buys = {
        MTN: [buy_leg(ad("b1", price="3700"), MTN), buy_leg(ad("b2", price="3710", rank=2), MTN)],
        AIRTEL: [buy_leg(ad("b3", price="3790"), AIRTEL)],
    }
    sells = {
        MTN: [sell_leg(ad("s1", price="3760"), MTN)],
        AIRTEL: [sell_leg(ad("s2", price="3750"), AIRTEL)],
    }
    found = find_opportunities(
        buys,
        sells,
        pair=PAIR,
        provider_id="binance",
        data_mode=DataMode.LIVE,
        freshness=FreshnessState.LIVE,
        costs=no_costs(),
        thresholds=Thresholds(),
    )
    assert set(found) == {
        f"binance|{MTN}|b1|{MTN}|s1",
        f"binance|{MTN}|b2|{MTN}|s1",
        f"binance|{MTN}|b1|{AIRTEL}|s2",
        f"binance|{MTN}|b2|{AIRTEL}|s2",
    }  # b3 at 3,790 is above every sell price
    best = top_per_rail_pair(found.values(), 1)
    assert [e.key for e in best] == [f"binance|{MTN}|b1|{MTN}|s1", f"binance|{MTN}|b1|{AIRTEL}|s2"]
    with pytest.raises(ValueError):
        top_per_rail_pair(found.values(), 0)


# --- lifecycle ----------------------------------------------------------------------------------


def _ids() -> Callable[[], str]:
    counter = count(1)
    return lambda: f"00000000-0000-0000-0000-{next(counter):012d}"


def _view(
    *ads: tuple[TradeDirection, str, str],
    fresh: tuple[tuple[TradeDirection, str], ...] | None = None,
) -> MarketView:
    slices = fresh if fresh is not None else tuple({(d, r) for d, r, _ in ads})
    return MarketView(fresh_slices=frozenset(slices), listed_ads=frozenset(ads))


BUY, SELL = TradeDirection.USER_BUYS_ASSET, TradeDirection.USER_SELLS_ASSET
LISTED = ((BUY, MTN, "b1"), (SELL, MTN, "s1"))


def test_lifecycle_detects_then_activates_and_ends_for_the_right_reason() -> None:
    evaluation = evaluate(cost=verified_costs())
    assert evaluation is not None
    new_id = _ids()
    first = advance(
        {}, {evaluation.key: evaluation}, _view(*LISTED), now=T0, max_per_rail_pair=5, new_id=new_id
    )
    (tracked,) = first.open.values()
    assert tracked.state is OpportunityState.DETECTED
    assert first.changed == [tracked]

    t1 = T0 + timedelta(seconds=78)
    second = advance(
        first.open,
        {evaluation.key: evaluation},
        _view(*LISTED),
        now=t1,
        max_per_rail_pair=5,
        new_id=new_id,
    )
    active = second.open[evaluation.key]
    assert active.state is OpportunityState.ACTIVE
    assert active.activated_at == t1
    assert active.id == tracked.id
    assert active.evaluations == 2

    third = advance(
        second.open,
        {evaluation.key: evaluation},
        _view(*LISTED),
        now=t1,
        max_per_rail_pair=5,
        new_id=new_id,
    )
    assert third.changed == []  # nothing material changed: no write

    stale = advance(
        second.open,
        {},
        _view(*LISTED, fresh=((SELL, MTN),)),
        now=t1,
        max_per_rail_pair=5,
        new_id=new_id,
    )
    (ended,) = stale.changed
    assert stale.open == {}
    assert ended.state is OpportunityState.EXPIRED
    assert ended.end_reason is EndReason.DATA_STALE

    gone = advance(
        second.open,
        {},
        _view((BUY, MTN, "b1"), fresh=((BUY, MTN), (SELL, MTN))),
        now=t1,
        max_per_rail_pair=5,
        new_id=new_id,
    )
    assert gone.changed[0].state is OpportunityState.EXPIRED
    assert gone.changed[0].end_reason is EndReason.AD_GONE

    moved = advance(second.open, {}, _view(*LISTED), now=t1, max_per_rail_pair=5, new_id=new_id)
    assert moved.changed[0].state is OpportunityState.INVALIDATED
    assert moved.changed[0].end_reason is EndReason.NO_LONGER_QUALIFIES
    assert moved.changed[0].ended_at == t1


def test_material_change_is_persisted_and_open_ones_are_never_displaced() -> None:
    first_eval = evaluate(cost=verified_costs())
    assert first_eval is not None
    new_id = _ids()
    opened = advance(
        {}, {first_eval.key: first_eval}, _view(*LISTED), now=T0, max_per_rail_pair=1, new_id=new_id
    )

    repriced = evaluate(
        ad("b1", price="3690"),
        ad("s1", price="3760", available="800", max_limit="300"),
        cost=verified_costs(),
    )
    better = evaluate(
        ad("b9", price="3600"),
        ad("s1", price="3760", available="800", max_limit="300"),
        cost=verified_costs(),
    )
    assert repriced is not None
    assert better is not None
    step = advance(
        opened.open,
        {repriced.key: repriced, better.key: better},
        _view(*LISTED, (BUY, MTN, "b9")),
        now=T0 + timedelta(seconds=60),
        max_per_rail_pair=1,
        new_id=new_id,
    )
    assert set(step.open) == {repriced.key}  # the better newcomer waits: the pair is full
    (changed,) = step.changed
    assert changed.evaluation.buy.ad.price == D("3690")


def test_fiat_limits_hold_after_the_amount_is_rounded() -> None:
    fiat = LimitUnit.FIAT
    # 1.00 USDT costs 3,700.37 and settles as 3,701 UGX: above a maximum of 3,700.50.
    capped = evaluate(
        ad("b1", price="3700.37", min_limit="1", max_limit="3700.50", unit=fiat),
        ad("s1", price="3760", min_limit="0.01"),
    )
    assert capped is not None
    assert capped.quantity == D("0.99")
    assert capped.fiat_paid <= D("3700.50")
    # 1.00 USDT sells for 3,760.40 and settles as 3,760 UGX: below a minimum of 3,760.20.
    buy = ad("b1", price="3700", available="1", min_limit="0.01")
    sell = ad("s1", price="3760.40", min_limit="3760.20", max_limit="100000", unit=fiat)
    assert evaluate(buy, sell) is None
    whole = sell.model_copy(update={"min_limit": D("3760")})
    assert evaluate(buy, whole) is not None


def test_spread_and_ranking_keep_every_digit() -> None:
    evaluation = evaluate(
        ad("b1", price="1000000000000"), ad("s1", price="1999999999999.999999999999999999")
    )
    assert evaluation is not None
    assert evaluation.gross_spread_ratio == D("0.9999999999")
    low, high = D("100000000000000000000000000000"), D("100000000000000000000000000010")
    worse = evaluation.model_copy(update={"key": "a", "gross_profit": low})
    better = evaluation.model_copy(update={"key": "b", "gross_profit": high})
    assert rank([worse, better]) == [better, worse]


def test_an_end_is_never_earlier_than_the_detection() -> None:
    evaluation = evaluate(ad("b1", price="3700"), ad("s1", price="3760"))
    assert evaluation is not None
    item = TrackedOpportunity(
        id="1",
        state=OpportunityState.DETECTED,
        evaluation=evaluation,
        detected_at=T0,
        last_evaluated_at=T0,
    )
    view = MarketView(fresh_slices=frozenset(), listed_ads=frozenset())
    result = advance(
        {item.key: item},
        {},
        view,
        now=T0 - timedelta(minutes=5),  # the clock was set back
        max_per_rail_pair=1,
        new_id=lambda: "2",
    )
    assert result.changed[0].ended_at == T0
