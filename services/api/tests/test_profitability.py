"""The profitability gate: hand-calculated cycles, every blocker, and randomized invariants.

The invariant under test: no code path reports a net figure with incomplete tariff evidence.
"""

from __future__ import annotations

import random
from datetime import date, timedelta
from decimal import ROUND_FLOOR, Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from app.domain.costs import (
    CostBook,
    P2PTariffs,
    ProfileVersion,
    RouteAction,
    SettlementOutcome,
    SettlementRoute,
    TariffBracket,
    TariffService,
    TariffVersion,
)
from app.domain.precision import financial_context, quantize
from app.domain.profitability import (
    BlockerCode,
    CostSimulation,
    CycleFacts,
    GateStatus,
    LineKind,
    NetProjection,
    P2PRole,
    PnlBasis,
    ProfitGate,
    ResolvedCosts,
    assess_cycle,
    cost_blockers,
    cost_bounds,
    recheck,
    simulate_costs,
)
from app.domain.provider import DataMode, FreshnessState
from tests.cost_helpers import (
    ADDED,
    AIRTEL,
    AIRTEL_RECEIVE,
    BUY_FEE,
    DEDUCTED,
    MTN,
    MTN_RECEIVE,
    MTN_SEND,
    MTN_TAX,
    MTN_WITHDRAW,
    PAY,
    RECEIVE,
    RETAINED,
    RETURNED,
    SELL_FEE,
    T0,
    TODAY,
    WITHDRAWN,
    approved,
    book,
    bracket,
    facts,
    no_costs,
    pending,
    rejected,
    settlement,
    step,
    tariff,
    tariffs,
    verified_book,
    verified_costs,
)

D = Decimal
S = TariffService
C = BlockerCode


def project(f: CycleFacts, costs: ResolvedCosts) -> NetProjection:
    gate, projection = assess_cycle(f, costs)
    assert gate.passed, gate.blockers
    assert projection is not None
    return projection


def codes(f: CycleFacts, costs: ResolvedCosts) -> set[BlockerCode]:
    gate, projection = assess_cycle(f, costs)
    assert projection is None, "a blocked gate must never come with a projection"
    assert not gate.passed
    return {b.code for b in gate.blockers}


def lines(projection: NetProjection) -> dict[str, Decimal]:
    return {line.code: line.amount for line in projection.lines}


# --- hand-calculated cycles ---------------------------------------------------------------------


def test_wallet_retained() -> None:
    p = project(facts(), verified_costs())
    assert p.basis is PnlBasis.PROJECTED
    assert (p.fiat_paid, p.fiat_received) == (D("740000"), D("752000"))
    assert lines(p)["WALLET_SEND"] == D("4200")  # 500 + 0.5 % of 740,000
    assert p.capital_required == D("744200")
    assert (p.cash_withdrawn, p.balance_retained) == (D("0"), D("752000"))
    assert (p.total_costs, p.total_buffers) == (D("4200"), D("0"))
    assert p.net_profit == D("7800")  # 752,000 - 744,200
    assert p.net_return_ratio == quantize(D("7800") / D("744200"), 10, ROUND_FLOOR)


def test_cash_withdrawal_adds_the_agent_fee_and_the_half_percent_tax_once() -> None:
    p = project(facts(), verified_costs(WITHDRAWN))
    # 752,000 in the wallet must cover cash + 12,500 fee + 0.5 % tax on the cash.
    # First estimate: 752,000 - 12,500 - 3,760 = 735,740; tax on it = 3,678.7 -> 3,679.
    assert p.cash_withdrawn == D("735740")
    assert lines(p)["AGENT_WITHDRAWAL"] == D("12500")
    assert lines(p)["WITHDRAWAL_TAX"] == D("3679")
    assert [x.kind for x in p.lines if x.code == "WITHDRAWAL_TAX"] == [LineKind.TAX]
    assert p.balance_retained == D("81")  # 752,000 - 735,740 - 12,500 - 3,679
    assert p.net_profit == D("735740") + D("81") - D("744200")  # a loss of 8,379
    # The same trade is a gain when the money stays in the wallet: the route decides.
    assert project(facts(), verified_costs(RETAINED)).net_profit > 0 > p.net_profit


def test_a_tax_inclusive_withdrawal_fee_is_not_taxed_again() -> None:
    inclusive = tariff(MTN_WITHDRAW, S.AGENT_WITHDRAWAL, bracket(fixed="16000"), tax_inclusive=True)
    without_tax = WITHDRAWN.model_copy(
        update={"steps": (PAY, RECEIVE, step(RouteAction.CASH_WITHDRAWAL, MTN, MTN_WITHDRAW))}
    )
    p = project(facts(), verified_costs(without_tax, mtn_withdraw=inclusive))
    assert p.cash_withdrawn == D("736000")
    assert "WITHDRAWAL_TAX" not in lines(p)
    # Listing the tax anyway would count it twice, so it blocks instead.
    assert codes(facts(), verified_costs(WITHDRAWN, mtn_withdraw=inclusive)) == {C.TARIFF_MISMATCH}
    # And leaving it out when the fee does not include it blocks too.
    assert codes(facts(), verified_costs(without_tax)) == {C.FEE_MISSING}


def test_multi_leg_settlement_moves_the_proceeds_back() -> None:
    p = project(facts(AIRTEL), verified_costs(RETURNED))
    # 752,000 on Airtel; sending costs 1,000 on top, so 751,000 arrives on MTN for free.
    assert (p.cash_withdrawn, p.balance_retained) == (D("0"), D("751000"))
    assert p.total_costs == D("5200")
    assert p.net_profit == D("6800")
    sending = [x for x in p.lines if x.code == "WALLET_SEND"]
    assert [(x.rail, x.amount) for x in sending] == [(MTN, D("4200")), (AIRTEL, D("1000"))]


def test_receiving_fee_deducted_from_the_incoming_payment() -> None:
    paid = tariff(MTN_RECEIVE, S.WALLET_RECEIVE, bracket(ratio="0.01"), deduction=DEDUCTED)
    p = project(facts(), verified_costs(mtn_receive=paid))
    assert p.balance_retained == D("744480")  # 752,000 - 7,520
    assert p.net_profit == D("280")


def test_taker_fee_as_a_flat_amount_in_usdt() -> None:
    costs = verified_costs(
        p2p_buy=tariff(BUY_FEE, S.P2P_TAKER, bracket(fixed="0.06"), deduction=DEDUCTED),
        p2p_sell=tariff(SELL_FEE, S.P2P_TAKER, bracket(fixed="0.08")),
    )
    p = project(facts(), costs)
    assert p.asset_received == D("199.94")
    assert p.asset_sold == D("199.86")  # 0.08 more leaves the balance as the fee
    assert p.fiat_received == D("751473")  # 751,473.6 rounds down
    assert p.net_profit == D("751473") - D("744200")
    fees = [x for x in p.lines if x.code == "P2P_TAKER"]
    assert [(x.charged, x.charged_currency) for x in fees] == [
        (D("0.06"), "USDT"),
        (D("0.08"), "USDT"),
    ]


def test_percentage_fee_rounds_the_sellable_quantity_down() -> None:
    costs = verified_costs(
        p2p_buy=tariff(BUY_FEE, S.P2P_TAKER, bracket(ratio="0.001"), deduction=DEDUCTED)
    )
    p = project(facts(quantity=D("123.45")), costs)
    assert p.asset_received == D("123.32655")
    assert p.asset_sold == D("123.32")
    rest = next(x for x in p.lines if x.kind is LineKind.ROUNDING)
    assert rest.charged == D("0.00655")
    assert rest.amount > 0


def test_the_largest_sale_that_also_covers_a_percentage_fee() -> None:
    costs = verified_costs(p2p_sell=tariff(SELL_FEE, S.P2P_TAKER, bracket(ratio="0.1")))
    p = project(facts(), costs)
    # 200 received: selling 200 - 10 % = 180 would leave 2 unsold. 181.81 + 18.181 fits;
    # 181.82 + 18.182 does not.
    assert p.asset_received == D("200")
    assert p.asset_sold == D("181.81")
    rest = next(x for x in p.lines if x.kind is LineKind.ROUNDING)
    assert rest.charged == D("0.009")
    # A sell minimum of 181 is reachable, so it does not block.
    assert project(facts(sell_minimum=D("181")), costs).asset_sold == D("181.81")


def test_fiat_rounds_against_the_user() -> None:
    f = facts(
        quantity=D("1.33"), buy_price=D("3700.37"), sell_price=D("3760.41"), sell_minimum=D(0)
    )
    p = project(f, verified_costs(mtn_send=tariff(MTN_SEND, S.WALLET_SEND, bracket(ratio="0.005"))))
    assert p.fiat_paid == D("4922")  # 4,921.4921 up
    assert p.fiat_received == D("5001")  # 5,001.3453 down
    assert lines(p)["WALLET_SEND"] == D("25")  # 24.61 up


def test_buffers_are_assumptions_not_costs() -> None:
    p = project(
        facts(), verified_costs(profile=settlement(slippage="0.001", risk="0.002", fixed="50"))
    )
    assumed = {x.code: x.amount for x in p.lines if x.kind is LineKind.ASSUMPTION}
    assert assumed == {
        "BUFFER_SLIPPAGE": D("752"),
        "BUFFER_RISK": D("1480"),
        "BUFFER_FIXED": D("50"),
    }
    assert p.total_costs == D("4200")
    assert p.total_buffers == D("2282")
    assert p.net_profit == D("7800") - D("2282")


# --- the gate -----------------------------------------------------------------------------------


def test_no_costs_means_no_net_figure() -> None:
    assert codes(facts(), no_costs()) == {C.PROFILE_MISSING}
    assert codes(facts(), ResolvedCosts(None, TODAY)) == {C.COST_DATA_UNAVAILABLE}


def test_unapproved_profile_blocks() -> None:
    items = [approved(t) for t in tariffs()]
    assert codes(facts(), ResolvedCosts(book(items, [pending(settlement())]), TODAY)) == {
        C.PROFILE_NOT_APPROVED
    }


def test_route_and_pair_must_match() -> None:
    assert codes(facts(AIRTEL), verified_costs()) == {C.ROUTE_MISSING}
    assert codes(facts(fiat="KES", fiat_minor_units=2), verified_costs()) == {C.PROFILE_MISSING}


@pytest.mark.parametrize("name", ["p2p_buy", "p2p_sell", "mtn_send", "mtn_receive"])
def test_every_single_charge_is_required(name: str) -> None:
    removed: dict[str, Any] = {name: None}
    assert codes(facts(), verified_costs(**removed)) == {C.FEE_MISSING}


@pytest.mark.parametrize("key", [BUY_FEE, SELL_FEE, MTN_SEND, MTN_RECEIVE])
def test_every_single_charge_must_be_verified(key: str) -> None:
    items = [pending(t) if t.key == key else approved(t) for t in tariffs()]
    gate, _ = assess_cycle(facts(), ResolvedCosts(book(items, [approved(settlement())]), TODAY))
    assert [(b.code, b.subject) for b in gate.blockers] == [(C.TARIFF_UNVERIFIED, key)]
    items = [rejected(t) if t.key == key else approved(t) for t in tariffs()]
    costs = ResolvedCosts(book(items, [approved(settlement())]), TODAY)
    assert codes(facts(), costs) == {C.TARIFF_UNVERIFIED}


def _send_versions(*versions: TariffVersion) -> ResolvedCosts:
    others = [approved(t) for t in tariffs(mtn_send=None)]
    return ResolvedCosts(book([*others, *versions], [approved(settlement())]), TODAY)


def test_expired_future_changed_and_contradictory_tariffs_block() -> None:
    send = tariff(MTN_SEND, S.WALLET_SEND, bracket(fixed="500"))
    dearer = tariff(MTN_SEND, S.WALLET_SEND, bracket(fixed="900"))
    ended = send.model_copy(update={"effective_to": TODAY - timedelta(days=1)})
    assert codes(facts(), _send_versions(approved(ended))) == {C.TARIFF_NOT_EFFECTIVE}
    future = approved(send, effective_from=TODAY + timedelta(days=1))
    assert codes(facts(), _send_versions(future)) == {C.TARIFF_NOT_EFFECTIVE}
    changed = _send_versions(approved(send), pending(dearer, 2))
    assert codes(facts(), changed) == {C.TARIFF_CHANGED}
    both = _send_versions(approved(send), approved(dearer, 2))
    assert codes(facts(), both) == {C.TARIFF_CONTRADICTORY}


def test_results_are_reproducible_after_a_tariff_change() -> None:
    old = approved(tariff(MTN_SEND, S.WALLET_SEND, bracket(fixed="500")))
    new = approved(tariff(MTN_SEND, S.WALLET_SEND, bracket(fixed="900")), 2, effective_from=TODAY)
    others = [approved(t) for t in tariffs(mtn_send=None)]
    history = book([*others, old, new], [approved(settlement())])
    before = ResolvedCosts(history, TODAY - timedelta(days=1))
    after = ResolvedCosts(history, TODAY)
    assert project(facts(), before).net_profit == D("11500")
    assert project(facts(), after).net_profit == D("11100")
    assert before.fingerprint != after.fingerprint
    # The earlier day still gives the earlier result, from the same version.
    again = ResolvedCosts(history, TODAY - timedelta(days=1))
    assert project(facts(), again) == project(facts(), before)
    assert again.fingerprint == before.fingerprint
    used = {t.key: t.version for t in assess_cycle(facts(), before)[0].tariffs}
    assert used[MTN_SEND] == 1


def test_wrong_currency_rail_service_or_deduction_blocks() -> None:
    usd = tariff(
        BUY_FEE, S.P2P_TAKER, bracket(fixed="0.06"), deduction=DEDUCTED, fee_currency="USD"
    )
    assert codes(facts(), verified_costs(p2p_buy=usd)) == {C.TARIFF_MISMATCH}  # USD is not USDT
    in_ugx = tariff(
        BUY_FEE, S.P2P_TAKER, bracket(fixed="300"), deduction=DEDUCTED,
        fee_currency="UGX", amount_currency="UGX",
    )  # fmt: skip
    assert codes(facts(), verified_costs(p2p_buy=in_ugx)) == {C.TARIFF_MISMATCH}
    other_rail = tariff(MTN_SEND, S.WALLET_SEND, bracket(fixed="1"), rail=AIRTEL)
    assert codes(facts(), verified_costs(mtn_send=other_rail)) == {C.TARIFF_MISMATCH}
    wrong_service = tariff(MTN_SEND, S.WALLET_RECEIVE, bracket(fixed="1"))
    assert codes(facts(), verified_costs(mtn_send=wrong_service)) == {C.TARIFF_MISMATCH}
    underpays = tariff(MTN_SEND, S.WALLET_SEND, bracket(fixed="1"), deduction=DEDUCTED)
    assert codes(facts(), verified_costs(mtn_send=underpays)) == {C.TARIFF_MISMATCH}
    on_top = tariff(BUY_FEE, S.P2P_TAKER, bracket(fixed="1"), deduction=ADDED)
    assert codes(facts(), verified_costs(p2p_buy=on_top)) == {C.TARIFF_MISMATCH}


def test_a_maker_tariff_cannot_price_a_taker_order() -> None:
    maker = tariff(BUY_FEE, S.P2P_MAKER, bracket(ratio="0.001"), deduction=DEDUCTED)
    assert codes(facts(), verified_costs(p2p_buy=maker)) == {C.TARIFF_MISMATCH}


def test_amounts_outside_every_bracket_block() -> None:
    small = tariff(MTN_SEND, S.WALLET_SEND, bracket("500", "739999", fixed="100"))
    gate, projection = assess_cycle(facts(), verified_costs(mtn_send=small))
    assert projection is None
    assert [(b.code, b.subject) for b in gate.blockers] == [(C.AMOUNT_OUTSIDE_BRACKETS, MTN_SEND)]
    exact = tariff(MTN_SEND, S.WALLET_SEND, bracket("500", "740000", fixed="100"))
    assert project(facts(), verified_costs(mtn_send=exact)).net_profit == D("11900")


def test_balance_that_does_not_cover_the_charges_blocks() -> None:
    f = facts(quantity=D("1"), sell_minimum=D(0))
    assert codes(f, verified_costs(WITHDRAWN)) == {C.INSUFFICIENT_BALANCE}  # 3,760 < 12,500
    huge = tariff(BUY_FEE, S.P2P_TAKER, bracket(fixed="1"), deduction=DEDUCTED)
    assert codes(f, verified_costs(p2p_buy=huge)) == {C.INSUFFICIENT_BALANCE}


def test_simulated_stale_and_unavailable_data_block() -> None:
    costs = verified_costs()
    assert codes(facts(data_mode=DataMode.MOCK), costs) == {C.SIMULATED_DATA}
    assert codes(facts(freshness=FreshnessState.MOCK), costs) == {C.SIMULATED_DATA}
    for state in FreshnessState:
        if state is not FreshnessState.LIVE:
            assert codes(facts(freshness=state), costs), state


def test_realistic_trade_constraints() -> None:
    strict = settlement(
        max_ad_share=D("0.1"), min_counterparty_orders=100, accept_unverified_ad_limits=False
    )
    costs = verified_costs(profile=strict)
    f = facts(limits_verified=False, counterparty_orders=(99, None))
    gate, _ = assess_cycle(f, costs)
    assert [(b.code, b.subject) for b in gate.blockers] == [
        (C.TRADE_LIMITS_UNVERIFIED, "advertisement limits"),
        (C.INSUFFICIENT_LIQUIDITY, "buy advertisement"),
        (C.COUNTERPARTY_HISTORY, "buy counterparty"),
        (C.INSUFFICIENT_LIQUIDITY, "sell advertisement"),
        (C.COUNTERPARTY_HISTORY, "sell counterparty"),
    ]
    assert project(facts(quantity=D("100")), costs).net_profit > 0


def test_minimum_order_after_fees_and_capital() -> None:
    fee = tariff(BUY_FEE, S.P2P_TAKER, bracket(fixed="0.06"), deduction=DEDUCTED)
    f = facts(sell_minimum=D("200"))
    assert codes(f, verified_costs(p2p_buy=fee)) == {C.BELOW_MINIMUM_ORDER}
    # 740,000 is affordable, but not together with the 4,200 it costs to send.
    tight = verified_costs(profile=settlement(capital="744199"))
    assert codes(facts(), tight) == {C.INSUFFICIENT_CAPITAL}
    enough = verified_costs(profile=settlement(capital="744200"))
    assert project(facts(), enough).capital_required == D("744200")


def test_all_reasons_are_reported_at_once() -> None:
    items = [pending(t) for t in tariffs()]
    costs = ResolvedCosts(book(items, [approved(settlement())]), TODAY)
    gate, _ = assess_cycle(facts(freshness=FreshnessState.STALE), costs)
    assert [b.code for b in gate.blockers] == [C.DATA_NOT_FRESH] + [C.TARIFF_UNVERIFIED] * 4


def test_a_gate_cannot_be_forged_into_an_inconsistent_state() -> None:
    with pytest.raises(ValidationError, match="names the tariffs"):
        ProfitGate(status=GateStatus.PASSED, checked_on=TODAY)
    with pytest.raises(ValidationError, match="exactly when"):
        ProfitGate(status=GateStatus.BLOCKED, checked_on=TODAY)


# --- reading a result later ---------------------------------------------------------------------


def _recheck(costs: ResolvedCosts, **changes: object) -> set[BlockerCode]:
    evaluated = verified_costs()
    gate, _ = assess_cycle(facts(), evaluated)
    values: dict[str, object] = {
        "data_mode": DataMode.LIVE,
        "freshness": FreshnessState.LIVE,
        "is_open": True,
        "fingerprint": evaluated.fingerprint,
        **changes,
    }
    again = recheck(gate, costs, **values)  # type: ignore[arg-type]
    return {b.code for b in again.blockers}


def test_recheck_withdraws_a_passed_gate() -> None:
    same = verified_costs()
    assert _recheck(same) == set()
    assert _recheck(same, is_open=False) == {C.NOT_CURRENT}
    assert _recheck(same, freshness=FreshnessState.STALE) == {C.DATA_NOT_FRESH}
    assert _recheck(same, freshness=FreshnessState.UNAVAILABLE) == {C.DATA_NOT_FRESH}
    assert _recheck(same, data_mode=DataMode.MOCK) == {C.SIMULATED_DATA}
    assert _recheck(same, fingerprint=None) == {C.COSTS_CHANGED}
    assert _recheck(no_costs()) == {C.PROFILE_MISSING}
    revoked = [rejected(t) if t.key == MTN_SEND else approved(t) for t in tariffs()]
    costs = ResolvedCosts(book(revoked, [approved(settlement())]), TODAY)
    assert _recheck(costs) == {C.COSTS_CHANGED}
    # Verification lapses with time alone.
    assert _recheck(verified_costs(today=date(2027, 3, 2))) == {C.PROFILE_NOT_APPROVED}


def test_recheck_never_unblocks() -> None:
    gate, _ = assess_cycle(facts(), no_costs())
    good = verified_costs()
    again = recheck(
        gate, good, data_mode=DataMode.LIVE, freshness=FreshnessState.LIVE, is_open=True,
        fingerprint=good.fingerprint,
    )  # fmt: skip
    assert again is gate


def test_costs_that_stopped_refreshing_are_unusable() -> None:
    old = verified_book(loaded_at=T0)
    age = timedelta(hours=1)
    fresh = ResolvedCosts(old, TODAY, now=T0 + age, max_age=age)
    assert fresh.profile is not None
    late = ResolvedCosts(old, TODAY, now=T0 + age + timedelta(seconds=1), max_age=age)
    assert late.profile is None
    assert late.fingerprint is None
    assert codes(facts(), late) == {C.COST_DATA_UNAVAILABLE}


# --- sizing and simulation ----------------------------------------------------------------------


def _bounds(costs: ResolvedCosts) -> tuple[Decimal | None, bool, Decimal | None]:
    b = cost_bounds(costs, MTN, MTN, asset="USDT", fiat="UGX", minor_units=0)
    return b.max_payment, b.payment_limited_by_capital, b.max_proceeds


def test_bounds_leave_room_for_the_sending_charge() -> None:
    assert _bounds(no_costs()) == (None, False, None)
    assert _bounds(verified_costs(profile=settlement(capital="1000000"))) == (
        D("994500"),  # 1,000,000 - (500 + 0.5 %)
        True,
        None,
    )
    capped = tariff(MTN_SEND, S.WALLET_SEND, bracket("500", "5000000", fixed="2000"))
    assert _bounds(verified_costs(mtn_send=capped)) == (D("5000000"), False, None)


def test_an_unverified_tariff_keeps_the_approved_capital_ceiling() -> None:
    unverified = [pending(t) if t.key == MTN_RECEIVE else approved(t) for t in tariffs()]
    costs = ResolvedCosts(book(unverified, [approved(settlement(capital="1000000"))]), TODAY)
    assert _bounds(costs) == (D("1000000"), True, None)
    usd = cost_bounds(costs, MTN, MTN, asset="USDT", fiat="USD", minor_units=2)
    assert (usd.max_payment, usd.payment_limited_by_capital) == (None, False)
    assert codes(facts(), costs) == {C.TARIFF_UNVERIFIED}  # still no net figure


def test_simulation_has_no_profit_and_no_totals_until_everything_is_verified() -> None:
    assert not {f for f in CostSimulation.model_fields if "profit" in f or "net" in f}
    done = simulate_costs(facts(), verified_costs())
    assert (done.total_costs, done.blockers) == (D("4200"), ())
    items = [pending(t) if t.key == MTN_SEND else approved(t) for t in tariffs()]
    costs = ResolvedCosts(book(items, [approved(settlement())]), TODAY)
    partial = simulate_costs(facts(), costs)
    assert partial.total_costs is None
    assert partial.total_buffers is None
    send = next(c for c in partial.charges if c.tariff_key == MTN_SEND)
    assert (send.verified, send.charge) == (False, D("4200"))  # shown, flagged, not counted
    missing = simulate_costs(facts(), verified_costs(mtn_send=None))
    unknown = next(c for c in missing.charges if c.tariff_key == MTN_SEND)
    assert unknown.charge is None  # never zero


def test_simulated_charges_follow_the_money_like_the_projection() -> None:
    sim = simulate_costs(facts(), verified_costs(WITHDRAWN))
    tax = next(c for c in sim.charges if c.tariff_key == MTN_TAX)
    assert (tax.basis, tax.charge) == (D("735740"), D("3679"))  # the cash, not 752,000
    fiat = [c.charge for c in sim.charges if c.basis_currency == "UGX"]
    assert sum(c for c in fiat if c is not None) == sim.total_costs == D("20379")
    sell = simulate_costs(
        facts(), verified_costs(p2p_sell=tariff(SELL_FEE, S.P2P_TAKER, bracket(ratio="0.1")))
    )
    fee = next(c for c in sell.charges if c.tariff_key == SELL_FEE)
    assert (fee.basis, fee.charge) == (D("181.81"), D("18.181"))  # on the quantity sold


def test_maker_and_taker_use_their_own_tariffs() -> None:
    items = [
        *tariffs(),
        tariff("maker-buy", S.P2P_MAKER, bracket(ratio="0.001"), deduction=DEDUCTED),
    ]
    p2p = P2PTariffs(buy_taker=BUY_FEE, sell_taker=SELL_FEE, buy_maker="maker-buy")
    costs = ResolvedCosts(
        book([approved(t) for t in items], [approved(settlement(p2p=p2p))]), TODAY
    )
    maker = simulate_costs(facts(), costs, roles=(P2PRole.MAKER, P2PRole.TAKER))
    assert maker.charges[0].charge == D("0.2")  # 0.1 % of 200 USDT
    assert maker.total_costs == D("4200") + D("752")  # 0.2 USDT at 3,760
    unnamed = simulate_costs(facts(), costs, roles=(P2PRole.TAKER, P2PRole.MAKER))
    assert unnamed.total_costs is None
    assert {b.code for b in unnamed.blockers} == {C.FEE_MISSING}


# --- randomized invariants (fixed seed) ---------------------------------------------------------


def _random_costs(rng: random.Random, *, free: bool = False) -> dict[str, Any]:
    def band(high_fixed: int, high_ratio: int) -> TariffBracket:
        if free:
            return bracket()
        return bracket(
            fixed=str(rng.randint(0, high_fixed)), ratio=str(D(rng.randint(1, high_ratio)) / 10_000)
        )

    p2p = "0.0000" if free else str(D(rng.randint(1, 30)) / 10_000)
    return {
        "p2p_buy": tariff(BUY_FEE, S.P2P_TAKER, bracket(ratio=p2p), deduction=DEDUCTED),
        "p2p_sell": tariff(SELL_FEE, S.P2P_TAKER, bracket(ratio=p2p)),
        "mtn_send": tariff(MTN_SEND, S.WALLET_SEND, band(5000, 200)),
        "mtn_receive": tariff(MTN_RECEIVE, S.WALLET_RECEIVE, band(100, 50), deduction=DEDUCTED),
        "mtn_withdraw": tariff(
            MTN_WITHDRAW, S.AGENT_WITHDRAWAL, band(15000, 50), tax_inclusive=False
        ),
        "mtn_tax": tariff(MTN_TAX, S.WITHDRAWAL_TAX, band(1, 100)),
    }


def test_projection_is_never_better_than_exact_arithmetic() -> None:
    rng = random.Random(20261221)  # noqa: S311 - reproducible test data, not security
    checked = 0
    for _ in range(400):
        buy = D(rng.randint(350_000, 420_000)) / 100
        f = facts(
            quantity=D(rng.randint(1_000, 500_000)) / 100,
            buy_price=buy,
            sell_price=buy + D(rng.randint(1, 20_000)) / 100,
            buy_available=D(10**6),
            sell_available=D(10**6),
            sell_minimum=D(0),
        )
        route = rng.choice((RETAINED, WITHDRAWN))
        costs = _random_costs(rng)
        gate, p = assess_cycle(f, verified_costs(route, **costs))
        if p is None:  # a tiny amount cannot cover a large withdrawal fee
            assert {b.code for b in gate.blockers} == {C.INSUFFICIENT_BALANCE}
            continue
        checked += 1
        ratio = {name: t.brackets[0].ratio for name, t in costs.items()}
        fixed = {name: t.brackets[0].fixed for name, t in costs.items()}
        with financial_context():
            paid = f.quantity * f.buy_price
            out = paid + fixed["mtn_send"] + ratio["mtn_send"] * paid
            sold = f.quantity * (1 - ratio["p2p_buy"]) / (1 + ratio["p2p_sell"])
            back = sold * f.sell_price
            back -= fixed["mtn_receive"] + ratio["mtn_receive"] * back
            if route is WITHDRAWN:  # exact charges on the cash that was withdrawn
                back -= fixed["mtn_withdraw"] + ratio["mtn_withdraw"] * p.cash_withdrawn
                back -= fixed["mtn_tax"] + ratio["mtn_tax"] * p.cash_withdrawn
            exact = back - out
        assert p.net_profit <= exact, (f, p)
        total = sum((x.amount for x in p.lines), D(0))
        gross = quantize(f.quantity * f.sell_price, 0, ROUND_FLOOR) - p.fiat_paid
        assert p.net_profit == gross - total  # every shilling is explained by a line
        assert all(x.amount >= 0 for x in p.lines)
        free = project(f, verified_costs(route, **_random_costs(rng, free=True)))
        assert p.net_profit <= free.net_profit
    assert checked > 300


def test_incomplete_evidence_never_yields_a_net_figure() -> None:
    """Damage random parts of a complete cost book. Any damage to a needed part must block."""

    rng = random.Random(3)  # noqa: S311 - reproducible test data, not security
    needed = {BUY_FEE, SELL_FEE, MTN_SEND, MTN_RECEIVE, MTN_WITHDRAW, MTN_TAX}
    passed = 0
    for _ in range(600):
        versions, damaged = [], set()
        for t in tariffs():
            roll = rng.random()
            if roll < 0.93:
                versions.append(approved(t))
                continue
            damaged.add(t.key)
            if roll < 0.94:
                versions.append(pending(t))
            elif roll < 0.95:
                versions.append(rejected(t))
            elif roll < 0.96:
                versions += [approved(t), pending(t.model_copy(update={"provider": "Other"}), 2)]
            elif roll < 0.97:
                versions.append(approved(t, effective_from=TODAY + timedelta(days=1)))
            elif roll < 0.98:
                versions.append(approved(t.model_copy(update={"effective_to": date(2026, 2, 1)})))
            elif roll < 0.99:
                versions.append(approved(t.model_copy(update={"brackets": ()})))
        profile_ok = rng.random() < 0.9
        profile: ProfileVersion = (approved if profile_ok else pending)(settlement(WITHDRAWN))
        stored: CostBook = book(versions, [profile])
        costs = ResolvedCosts(stored, TODAY)
        gate, projection = assess_cycle(facts(), costs)
        complete = profile_ok and not (damaged & needed)
        assert gate.passed is complete, (damaged, gate.blockers)
        assert (projection is not None) is complete
        assert bool(gate.blockers) is not complete
        simulated = simulate_costs(facts(), costs)
        assert (simulated.total_costs is not None) is complete
        if complete:
            passed += 1
            assert cost_blockers(costs, MTN, MTN, asset="USDT", fiat="UGX") == []
    assert 0 < passed < 600


def test_route_through_another_wallet_and_out_as_cash() -> None:
    route = SettlementRoute(
        buy_rail=MTN,
        sell_rail=AIRTEL,
        outcome=SettlementOutcome.CASH_WITHDRAWN,
        steps=(*RETURNED.steps, WITHDRAWN.steps[2]),
    )
    p = project(facts(AIRTEL), verified_costs(route))
    # 751,000 reaches MTN; 751,000 - 12,500 - 3,755 = 734,745 cash; tax 3,673.7 -> 3,674.
    assert p.cash_withdrawn == D("734745")
    assert p.balance_retained == D("81")
    assert p.total_costs == D("4200") + D("1000") + D("12500") + D("3674")
    used = {x.tariff.key for x in p.lines if x.tariff}
    assert AIRTEL_RECEIVE in used


def test_a_fee_that_falls_with_the_amount_is_charged_on_the_settled_amount() -> None:
    """Proceeds of 100.01 settle as 100, where this tariff still charges 100, not 0."""

    receive = tariff(
        MTN_RECEIVE,
        S.WALLET_RECEIVE,
        bracket("0", "100", fixed="100"),
        bracket("100.01", "200"),
        deduction=DEDUCTED,
    )
    market = facts(quantity=D(1), buy_price=D(99), sell_price=D("100.01"), sell_minimum=D(0))
    free_send = tariff(MTN_SEND, S.WALLET_SEND, bracket())
    costs = verified_costs(mtn_send=free_send, mtn_receive=receive)
    gate, projection = assess_cycle(market, costs)
    assert projection is None  # charging 0 instead would have shown a profit of 1
    assert [b.code for b in gate.blockers] == [BlockerCode.INSUFFICIENT_BALANCE]
