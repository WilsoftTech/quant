"""Pure opportunity-engine rules: costs, evaluation, rounding, scoring, lifecycle.

Every tariff and price here is fictitious. The randomized tests use a fixed seed, so they are
reproducible; they check invariants (rounding never adds profit, costs never add profit).
"""

from __future__ import annotations

import random
from collections.abc import Callable
from datetime import timedelta
from decimal import ROUND_FLOOR, Decimal
from itertools import count

import pytest

from app.domain.costs import CostProfile, FeeSchedule, FeeTier, RailCosts, RailTransfer
from app.domain.ingestion import AdvertisementRecord
from app.domain.market import LimitUnit, TradeDirection
from app.domain.merchant import MerchantGrade, score_merchant
from app.domain.opportunity import (
    CostCode,
    Evaluation,
    EvaluationWarning,
    OpportunityKind,
    Profitability,
    SizeBound,
    Thresholds,
    evaluate_cycle,
    find_opportunities,
    qualifies,
    top_per_rail_pair,
)
from app.domain.opportunity_lifecycle import (
    EndReason,
    MarketView,
    OpportunityState,
    advance,
)
from app.domain.precision import FloatNotAllowedError, financial_context, quantize
from app.domain.provider import DataMode
from app.services.opportunities.cost_profile import (
    CostProfileError,
    load_cost_profile,
    parse_cost_profile,
)
from tests.opportunity_helpers import PAIR, T0, ad, buy_leg, fee, profile, sell_leg

D = Decimal
MTN, AIRTEL = "MTNMobileMoney", "airtelmoney"


def evaluate(
    buy_record: AdvertisementRecord | None = None,
    sell_record: AdvertisementRecord | None = None,
    *,
    cost: CostProfile | None = None,
    buy_rail: str = MTN,
    sell_rail: str = MTN,
) -> Evaluation | None:
    return evaluate_cycle(
        buy_leg(buy_record or ad("b1", price="3700"), buy_rail),
        sell_leg(
            sell_record or ad("s1", price="3760", available="800", max_limit="300"), sell_rail
        ),
        pair=PAIR,
        provider_id="binance",
        data_mode=DataMode.LIVE,
        profile=cost,
    )


# --- fee schedules --------------------------------------------------------------------------


def test_fee_schedule_combines_tier_fixed_and_ratio_and_clamps() -> None:
    schedule = FeeSchedule(
        fixed=D("100"),
        ratio=D("0.01"),
        minimum=D("300"),
        maximum=D("5000"),
        tiers=(
            FeeTier(up_to=D("50000"), fixed=D("250")),
            FeeTier(up_to=D("1000000"), fixed=D("1000")),
        ),
    )
    assert schedule.fee_for(D("10000")) == D("450")  # 250 + 100 + 100
    assert schedule.fee_for(D("5000")) == D("400")  # 250 + 100 + 50
    assert schedule.fee_for(D("100")) == D("351")  # 250 + 100 + 1
    assert schedule.fee_for(D("1000")) == D("360")
    assert schedule.fee_for(D("900000")) == D("5000")  # capped at the maximum
    assert schedule.fee_for(D("0")) == D("350")
    assert FeeSchedule(fixed=D("10"), minimum=D("300")).fee_for(D("1")) == D("300")


def test_amount_above_the_last_tier_has_no_tariff() -> None:
    schedule = FeeSchedule(tiers=(FeeTier(up_to=D("1000"), fixed=D("10")),))
    assert schedule.fee_for(D("1000")) == D("10")
    assert schedule.fee_for(D("1000.01")) is None


def test_fee_schedule_validation() -> None:
    with pytest.raises(ValueError, match="ordered"):
        FeeSchedule(
            tiers=(FeeTier(up_to=D("2"), fixed=D("1")), FeeTier(up_to=D("1"), fixed=D("1")))
        )
    with pytest.raises(ValueError, match="maximum"):
        FeeSchedule(minimum=D("5"), maximum=D("1"))
    with pytest.raises(ValueError):
        FeeSchedule(ratio=D("1"))
    with pytest.raises(ValueError):
        FeeSchedule(fixed=0.5)  # type: ignore[arg-type]


# --- cost profile file -------------------------------------------------------------------------

PROFILE_TOML = b"""
version = "2026-12-20-a"
source = "Fictitious example"
as_of = 2026-12-20
asset = "USDT"
fiat = "UGX"
capital_ceiling = 1000000

[p2p_fees]
buy_taker_fee_ratio = 0
sell_taker_fee_ratio = "UNKNOWN"

[rails.MTNMobileMoney]
send_fee = { fixed = 500, ratio = 0.005 }
receive_fee = { fixed = 0 }
max_send_per_transaction = 5000000
settlement_minutes = 5

[rails.airtelmoney]
send_fee = { tiers = [ { up_to = 50000, fixed = 1000 }, { up_to = 5000000, fixed = 3000 } ] }

[[transfers]]
from_rail = "airtelmoney"
to_rail = "MTNMobileMoney"
fee = { fixed = 1500 }
minutes = 10
"""


def test_profile_parses_decimals_exactly_and_unknown_markers() -> None:
    parsed = parse_cost_profile(PROFILE_TOML)
    assert parsed.p2p_fees.buy_taker_fee_ratio == D("0")
    assert parsed.p2p_fees.sell_taker_fee_ratio is None
    mtn = parsed.rail(MTN)
    assert mtn.send_fee is not None
    assert mtn.send_fee.ratio == D("0.005")
    assert isinstance(mtn.send_fee.ratio, Decimal)
    assert parsed.rail(AIRTEL).receive_fee is None  # omitted means unknown
    assert parsed.rail("BANK") == RailCosts()  # unmentioned rail: everything unknown
    assert parsed.transfer(AIRTEL, MTN) is not None
    assert parsed.content_sha256 is not None
    assert len(parsed.content_sha256) == 64
    unknown = parsed.unknown_items((MTN, AIRTEL))
    assert "p2p_fees.sell_taker_fee_ratio" in unknown
    assert "rails.airtelmoney.receive_fee" in unknown
    assert "transfers.MTNMobileMoney->airtelmoney.fee" in unknown
    assert "transfers.airtelmoney->MTNMobileMoney.fee" not in unknown


def test_invalid_profiles_are_rejected(tmp_path) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(CostProfileError, match="TOML"):
        parse_cost_profile(b"version = ")
    with pytest.raises(CostProfileError, match="ratio"):
        parse_cost_profile(PROFILE_TOML.replace(b"ratio = 0.005", b"ratio = 1.5"))
    with pytest.raises(CostProfileError, match=r"unexpected|Extra"):
        parse_cost_profile(PROFILE_TOML + b"\nsurprise = 1\n")
    with pytest.raises(CostProfileError, match="cannot read"):
        load_cost_profile(tmp_path / "missing.toml", PAIR)
    other = tmp_path / "kes.toml"
    other.write_bytes(PROFILE_TOML.replace(b'fiat = "UGX"', b'fiat = "KES"'))
    with pytest.raises(CostProfileError, match="configured pair"):
        load_cost_profile(other, PAIR)
    good = tmp_path / "ugx.toml"
    good.write_bytes(PROFILE_TOML)
    assert load_cost_profile(good, PAIR).version == "2026-12-20-a"


def test_example_profile_in_repository_is_valid() -> None:
    from pathlib import Path

    example = Path(__file__).resolve().parents[1] / "cost_profiles" / "example.toml"
    loaded = load_cost_profile(example, PAIR)
    assert "FICTITIOUS" in loaded.source.upper()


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


# --- evaluation ----------------------------------------------------------------------------------


def test_net_profitable_cycle_matches_hand_calculation() -> None:
    result = evaluate(cost=profile())
    assert result is not None
    assert result.kind is OpportunityKind.SAME_RAIL
    assert result.quantity == D("200")  # capital ceiling 740,000 / 3,700
    assert result.size_bound_by == (SizeBound.CAPITAL_CEILING,)
    assert result.fiat_paid == D("740000")
    assert result.fiat_received == D("752000")
    assert result.gross_profit == D("12000")
    costs = {line.code: line.amount for line in result.costs}
    assert costs[CostCode.RAIL_SEND_FEE] == D("4200")  # 500 + 0.5 % of 740,000
    assert costs[CostCode.RAIL_RECEIVE_FEE] == D("0")
    assert costs[CostCode.P2P_BUY_FEE] == D("0")
    assert result.total_costs == D("4200")
    assert result.net_profit == D("7800")
    assert result.capital_required == D("744200")
    assert result.net_return_ratio == quantize(D("7800") / D("744200"), 10, ROUND_FLOOR)
    assert result.gross_spread_ratio == quantize(D("60") / D("3700"), 10, ROUND_FLOOR)
    assert result.profitability is Profitability.NET_PROFITABLE
    assert result.unknown_costs == ()
    assert result.worst_case_minutes == 15 + 15 + 5 + 5
    assert EvaluationWarning.LIMIT_UNIT_UNVERIFIED in result.warnings
    assert EvaluationWarning.SEND_RAIL_LIMIT_UNKNOWN in result.warnings
    assert result.cost_profile_version == "test-1"
    assert qualifies(result, Thresholds())


def test_without_a_cost_profile_every_cycle_is_gross_only() -> None:
    result = evaluate()
    assert result is not None
    assert result.profitability is Profitability.GROSS_ONLY
    assert result.net_profit is None
    assert result.total_costs is None
    assert result.net_return_ratio is None
    assert set(result.unknown_costs) == {
        "P2P_BUY_FEE",
        "P2P_SELL_FEE",
        f"RAIL_SEND_FEE:{MTN}",
        f"RAIL_RECEIVE_FEE:{MTN}",
    }
    assert EvaluationWarning.NO_CAPITAL_CEILING in result.warnings
    assert result.quantity == D("300")  # sell ad max limit
    assert qualifies(result, Thresholds())


def test_one_unknown_cost_makes_the_cycle_gross_only() -> None:
    result = evaluate(cost=profile(sell_fee=None))
    assert result is not None
    assert result.profitability is Profitability.GROSS_ONLY
    assert result.unknown_costs == ("P2P_SELL_FEE",)
    assert result.net_profit is None


def test_spread_eaten_by_costs_is_not_an_opportunity() -> None:
    expensive = profile(rails={MTN: RailCosts(send_fee=fee(fixed="12000"), receive_fee=fee())})
    result = evaluate(cost=expensive)
    assert result is not None
    assert result.net_profit == D("0")  # 12,000 gross - 12,000 fee
    assert result.profitability is Profitability.NOT_PROFITABLE
    assert not qualifies(result, Thresholds())

    worse = profile(rails={MTN: RailCosts(send_fee=fee(fixed="12001"), receive_fee=fee())})
    result = evaluate(cost=worse)
    assert result is not None
    assert result.net_profit == D("-1")
    assert not qualifies(result, Thresholds())


def test_thresholds() -> None:
    result = evaluate(cost=profile())
    assert result is not None
    assert qualifies(result, Thresholds(min_net_profit=D("7799")))
    assert not qualifies(result, Thresholds(min_net_profit=D("7800")))
    assert qualifies(result, Thresholds(min_net_return_ratio=D("0.0104")))
    assert not qualifies(result, Thresholds(min_net_return_ratio=D("0.011")))
    weak = evaluate(
        ad("b1", price="3700", orders=2, completion="0.5", feedback="0.5"), cost=profile()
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
    rail_limited = profile(
        capital=None,
        rails={
            MTN: RailCosts(send_fee=fee(), receive_fee=fee(), max_send_per_transaction=D("370000"))
        },
    )
    result = evaluate(cost=rail_limited)
    assert result is not None
    assert result.quantity == D("100")
    assert result.size_bound_by == (SizeBound.SEND_RAIL_LIMIT,)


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


def test_cross_rail_cycle_includes_the_transfer_back() -> None:
    rails = {
        MTN: RailCosts(send_fee=fee(fixed="500"), receive_fee=fee(), settlement_minutes=5),
        AIRTEL: RailCosts(send_fee=fee(), receive_fee=fee(fixed="100"), settlement_minutes=3),
    }
    with_transfer = profile(
        rails=rails,
        transfers=(RailTransfer(from_rail=AIRTEL, to_rail=MTN, fee=fee(fixed="1500"), minutes=10),),
    )
    result = evaluate(cost=with_transfer, sell_rail=AIRTEL)
    assert result is not None
    assert result.kind is OpportunityKind.CROSS_RAIL
    costs = {line.code: line.amount for line in result.costs}
    assert costs[CostCode.RAIL_TRANSFER_FEE] == D("1500")
    assert result.total_costs == D("2100")
    assert result.net_profit == D("9900")
    assert result.worst_case_minutes == 15 + 15 + 5 + 3 + 10
    assert result.key == f"binance|{MTN}|b1|{AIRTEL}|s1"

    without_transfer = evaluate(cost=profile(rails=rails), sell_rail=AIRTEL)
    assert without_transfer is not None
    assert without_transfer.profitability is Profitability.GROSS_ONLY
    assert without_transfer.unknown_costs == (f"RAIL_TRANSFER_FEE:{AIRTEL}->{MTN}",)


def test_p2p_fees_are_valued_at_the_sell_price() -> None:
    result = evaluate(cost=profile(buy_fee="0.001", sell_fee="0.0005"))
    assert result is not None
    costs = {line.code: line.amount for line in result.costs}
    assert costs[CostCode.P2P_BUY_FEE] == D("752")  # 0.1 % of 752,000
    assert costs[CostCode.P2P_SELL_FEE] == D("376")


def test_legs_must_have_the_right_direction() -> None:
    with pytest.raises(ValueError, match="buy leg"):
        evaluate_cycle(
            sell_leg(ad("x")),
            sell_leg(ad("y")),
            pair=PAIR,
            provider_id="p",
            data_mode=DataMode.LIVE,
            profile=None,
        )


def test_floats_are_rejected_in_profiles() -> None:
    with pytest.raises((ValueError, FloatNotAllowedError)):
        CostProfile(
            version="v",
            source="s",
            as_of=T0.date(),
            asset="USDT",
            fiat="UGX",
            capital_ceiling=1.5,  # type: ignore[arg-type]
        )


# --- randomized invariants (fixed seed) -----------------------------------------------------


def _random_case(rng: random.Random) -> tuple[Decimal, Decimal, Decimal, Decimal, Decimal, Decimal]:
    buy = D(rng.randint(350_000, 420_000)) / 100
    sell = buy + D(rng.randint(1, 20_000)) / 100
    quantity = D(rng.randint(100, 500_000)) / 100
    fixed = D(rng.randint(0, 5_000))
    ratio = D(rng.randint(0, 200)) / 10_000
    p2p = D(rng.randint(0, 30)) / 10_000
    return buy, sell, quantity, fixed, ratio, p2p


def test_rounding_and_costs_never_add_profit() -> None:
    rng = random.Random(20261220)  # noqa: S311 - reproducible test data, not security
    for _ in range(400):
        buy_price, sell_price, quantity, fixed, ratio, p2p = _random_case(rng)
        cost = profile(
            capital=None,
            buy_fee=str(p2p),
            sell_fee=str(p2p),
            rails={
                MTN: RailCosts(
                    send_fee=FeeSchedule(fixed=fixed, ratio=ratio),
                    receive_fee=FeeSchedule(ratio=ratio),
                )
            },
        )
        result = evaluate(
            ad(
                "b1",
                price=str(buy_price),
                available=str(quantity),
                min_limit="0",
                max_limit=str(quantity),
            ),
            ad(
                "s1",
                price=str(sell_price),
                available=str(quantity),
                min_limit="0",
                max_limit=str(quantity),
            ),
            cost=cost,
        )
        assert result is not None
        q = result.quantity
        with financial_context():
            exact_paid = q * buy_price
            exact_received = q * sell_price
            exact_costs = (
                fixed + ratio * exact_paid + ratio * exact_received + 2 * p2p * exact_received
            )
            exact_net = exact_received - exact_paid - exact_costs
        assert result.fiat_paid >= exact_paid
        assert result.fiat_received <= exact_received
        assert result.gross_profit <= exact_received - exact_paid
        assert result.total_costs is not None
        assert result.total_costs >= exact_costs
        assert result.net_profit is not None
        assert result.net_profit <= exact_net
        if qualifies(result, Thresholds()):
            assert exact_net > 0  # never "profitable" because of rounding
        no_cost = evaluate(
            ad(
                "b1",
                price=str(buy_price),
                available=str(quantity),
                min_limit="0",
                max_limit=str(quantity),
            ),
            ad(
                "s1",
                price=str(sell_price),
                available=str(quantity),
                min_limit="0",
                max_limit=str(quantity),
            ),
            cost=profile(
                capital=None,
                rails={MTN: RailCosts(send_fee=FeeSchedule(), receive_fee=FeeSchedule())},
            ),
        )
        assert no_cost is not None
        assert no_cost.net_profit is not None
        assert result.net_profit <= no_cost.net_profit  # adding costs never adds profit


# --- scanning ------------------------------------------------------------------------------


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
        profile=None,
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


# --- lifecycle -----------------------------------------------------------------------------------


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
    evaluation = evaluate(cost=profile())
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
    first_eval = evaluate(cost=profile())
    assert first_eval is not None
    new_id = _ids()
    opened = advance(
        {}, {first_eval.key: first_eval}, _view(*LISTED), now=T0, max_per_rail_pair=1, new_id=new_id
    )

    repriced = evaluate(
        ad("b1", price="3690"),
        ad("s1", price="3760", available="800", max_limit="300"),
        cost=profile(),
    )
    better = evaluate(
        ad("b9", price="3600"),
        ad("s1", price="3760", available="800", max_limit="300"),
        cost=profile(),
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
