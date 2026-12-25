"""Phase 07 domain: ledger invariants, posting rules, reconciliation and valuation (no I/O)."""

from __future__ import annotations

import random
from datetime import timedelta
from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from app.domain.ingestion import (
    PSEUDONYM_LENGTH,
    AdvertisementRecord,
    IngestionQuery,
    SnapshotRecord,
    SnapshotStatus,
    SnapshotSummary,
)
from app.domain.ledger import (
    Account,
    AccountRole,
    AccountType,
    Chart,
    CycleState,
    EntrySource,
    JournalEntry,
    LedgerError,
    Posting,
    balances,
    check_entry,
    cycle_result,
    reversal,
    trial_balance,
)
from app.domain.ledger_sources import (
    AdvertisementRole,
    KeyPermissions,
    NotPostedReason,
    OrderSide,
    OrderStatus,
    RecordWarning,
    StatementLine,
    line_entry,
    order_entry,
    reclassification,
)
from app.domain.market import LimitUnit, TradeDirection, TradingPair
from app.domain.portfolio import ValuationState, conservative_bid, value_holding
from app.domain.provider import DataMode
from app.domain.reconciliation import (
    ExceptionKind,
    LineItem,
    OrderItem,
    ReconciliationRules,
    reconcile,
)
from tests.ledger_helpers import T0, accounts, chart, order

D = Decimal
ACCOUNTS = accounts()


def entry(
    key: str, *postings: tuple[str, str, str], source: EntrySource = EntrySource.MANUAL
) -> JournalEntry:
    return JournalEntry(
        key=key,
        occurred_at=T0,
        description="test",
        source=source,
        postings=tuple(Posting(account=a, currency=c, amount=D(v)) for a, c, v in postings),
    )


# --- entries ---------------------------------------------------------------------------------


def test_a_balanced_entry_is_accepted_per_currency() -> None:
    e = entry(
        "opening:1",
        ("assets:mtn:ugx", "UGX", "500000"),
        ("equity:opening:ugx", "UGX", "-500000"),
        ("assets:binance:usdt", "USDT", "10.5"),
        ("equity:opening:usdt", "USDT", "-10.5"),
    )
    assert trial_balance([e]) == {"UGX": 0, "USDT": 0}
    check_entry(e, ACCOUNTS)


@pytest.mark.parametrize(
    "postings",
    [
        # balanced in total, but not per currency
        (("assets:mtn:ugx", "UGX", "100"), ("assets:binance:usdt", "USDT", "-100")),
        (("assets:mtn:ugx", "UGX", "100"), ("equity:opening:ugx", "UGX", "-99")),
        (("assets:mtn:ugx", "UGX", "0"), ("equity:opening:ugx", "UGX", "0")),
        (("assets:mtn:ugx", "UGX", "100"),),
        (
            ("assets:mtn:ugx", "UGX", "0.0000000000000000001"),
            ("equity:opening:ugx", "UGX", "-0.0000000000000000001"),
        ),
    ],
)
def test_an_unbalanced_or_invalid_entry_cannot_be_built(
    postings: tuple[tuple[str, ...], ...],
) -> None:
    with pytest.raises(ValidationError):
        entry("bad:1", *postings)  # type: ignore[arg-type]


def test_floats_are_refused() -> None:
    with pytest.raises(ValidationError):
        Posting(account="assets:mtn:ugx", currency="UGX", amount=0.1)  # type: ignore[arg-type]


def test_entries_are_immutable() -> None:
    e = entry("m:1", ("assets:mtn:ugx", "UGX", "1"), ("equity:owner:ugx", "UGX", "-1"))
    with pytest.raises(ValidationError):
        e.description = "edited"  # type: ignore[misc]


def test_unknown_account_and_currency_mismatch_are_refused() -> None:
    with pytest.raises(LedgerError, match="unknown account"):
        check_entry(
            entry("m:2", ("assets:nope:ugx", "UGX", "1"), ("equity:owner:ugx", "UGX", "-1")),
            ACCOUNTS,
        )
    with pytest.raises(LedgerError, match="holds UGX"):
        check_entry(
            entry(
                "m:3",
                ("assets:mtn:ugx", "USDT", "1"),
                ("equity:opening:usdt", "USDT", "-1"),
            ),
            ACCOUNTS,
        )


def test_a_reversal_negates_every_posting_and_cannot_be_reversed() -> None:
    e = entry("m:4", ("assets:mtn:ugx", "UGX", "250"), ("equity:owner:ugx", "UGX", "-250"))
    r = reversal(e, key="reversal:m:4", at=T0, reason="typo")
    assert r.source is EntrySource.REVERSAL
    assert r.reverses == "m:4"
    assert [p.amount for p in r.postings] == [D(-250), D(250)]
    assert balances([e, r]) == {"assets:mtn:ugx": 0, "equity:owner:ugx": 0}
    with pytest.raises(LedgerError):
        reversal(r, key="reversal:reversal:m:4", at=T0, reason="again")
    with pytest.raises(ValidationError):
        entry(
            "m:5",
            ("assets:mtn:ugx", "UGX", "1"),
            ("equity:owner:ugx", "UGX", "-1"),
            source=EntrySource.REVERSAL,
        )


# --- property-based: the trial balance is zero after any sequence of operations ------------

CODES = sorted(ACCOUNTS)
AMOUNTS = st.decimals(
    min_value=D("-1000000000"), max_value=D("1000000000"), places=6, allow_nan=False
).filter(lambda d: d != 0)


@st.composite
def balanced_entries(draw: st.DrawFn, index: int = 0) -> JournalEntry:
    """A random valid entry: random postings, each currency closed by one balancing posting."""

    currencies = draw(st.sets(st.sampled_from(["UGX", "USDT"]), min_size=1))
    postings: list[Posting] = []
    for currency in sorted(currencies):
        codes = [c for c in CODES if ACCOUNTS[c].currency == currency]
        legs = draw(st.lists(st.tuples(st.sampled_from(codes), AMOUNTS), min_size=1, max_size=5))
        postings += [Posting(account=c, currency=currency, amount=a) for c, a in legs]
        rest = -sum((a for _, a in legs), D(0))
        if rest != 0:
            postings.append(
                Posting(account=draw(st.sampled_from(codes)), currency=currency, amount=rest)
            )
    # Every currency has a non-zero leg and its balancing posting: at least two postings.
    key = f"p:{draw(st.integers(min_value=0, max_value=10**9))}:{index}"
    return JournalEntry(
        key=key,
        occurred_at=T0,
        description="property",
        source=EntrySource.MANUAL,
        postings=tuple(postings),
    )


@settings(max_examples=150, deadline=None)
@given(st.lists(balanced_entries(), min_size=1, max_size=25), st.randoms())
def test_trial_balance_is_zero_after_any_sequence_of_entries_and_reversals(
    entries: list[JournalEntry], rng: random.Random
) -> None:
    ledger = list(entries)
    for i, e in enumerate(entries):
        if rng.random() < 0.4:
            ledger.append(reversal(e, key=f"r:{i}:{e.key}"[:160], at=T0, reason="property"))
    assert all(total == 0 for total in trial_balance(ledger).values())
    by_currency: dict[str, Decimal] = {}
    for code, net in balances(ledger).items():
        currency = ACCOUNTS[code].currency
        by_currency[currency] = by_currency.get(currency, D(0)) + net
    assert all(total == 0 for total in by_currency.values())


@settings(max_examples=100, deadline=None)
@given(balanced_entries(), st.data())
def test_changing_any_single_posting_unbalances_the_entry(
    e: JournalEntry, data: st.DataObject
) -> None:
    i = data.draw(st.integers(min_value=0, max_value=len(e.postings) - 1))
    delta = data.draw(AMOUNTS)
    postings = list(e.postings)
    changed = postings[i].amount + delta
    if changed == 0:
        return
    postings[i] = postings[i].model_copy(update={"amount": changed})
    with pytest.raises(ValidationError, match="do not balance"):
        JournalEntry.model_validate({**e.model_dump(), "postings": postings})


# --- chart --------------------------------------------------------------------------------


def test_the_example_chart_is_valid() -> None:
    c = chart()
    assert len({a.code for a in c.accounts}) == len(c.accounts)


def test_chart_rules() -> None:
    clearing = Account(
        code="clearing:x:ugx",
        name="x",
        type=AccountType.ASSET,
        currency="UGX",
        role=AccountRole.CLEARING,
    )
    with pytest.raises(ValidationError, match="one account per role"):
        Chart(accounts=(*chart().accounts, clearing))
    with pytest.raises(ValidationError, match="unique"):
        Chart(accounts=(*chart().accounts, chart().accounts[0]))
    dup_rail = Account(
        code="assets:mtn2:ugx",
        name="x",
        type=AccountType.ASSET,
        currency="UGX",
        rails=("MTNMobileMoney",),
    )
    with pytest.raises(ValidationError, match="one account only"):
        Chart(accounts=(*chart().accounts, dup_rail))
    with pytest.raises(ValidationError):
        Account(
            code="assets:x:usdt", name="x", type=AccountType.ASSET, currency="USDT", rails=("BANK",)
        )
    with pytest.raises(ValidationError):
        Account(
            code="equity:x:ugx",
            name="x",
            type=AccountType.ASSET,
            currency="UGX",
            role=AccountRole.CONVERSION,
        )


# --- posting rules ---------------------------------------------------------------------------


def test_a_taker_buy_receives_the_asset_and_owes_the_fiat() -> None:
    e = order_entry(order(), ACCOUNTS)
    assert e is not None
    assert balances([e]) == {
        "assets:binance:usdt": D(100),
        "equity:conversion:usdt": D(-100),
        "equity:conversion:ugx": D(380000),
        "clearing:p2p:ugx": D(-380000),
    }
    assert e.key == "binance:order:1001"


def test_a_taker_sell_with_commission() -> None:
    o = order("1002", side=OrderSide.SELL, quantity="50", fiat_total="192500", commission="0.05")
    e = order_entry(o, ACCOUNTS)
    assert e is not None
    b = balances([e])
    assert b["assets:binance:usdt"] == D("-50.05")
    assert b["expenses:fees:binance:usdt"] == D("0.05")
    assert b["clearing:p2p:ugx"] == D(192500)
    assert o.warnings() == (RecordWarning.COMMISSION_BASIS_UNVERIFIED,)


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"role": AdvertisementRole.MAKER}, NotPostedReason.MAKER_SIDE_UNVERIFIED),
        ({"role": None}, NotPostedReason.ROLE_UNKNOWN),
        ({"status": OrderStatus.CANCELLED}, NotPostedReason.NOT_COMPLETED),
    ],
)
def test_orders_that_are_not_posted(changes: dict[str, object], reason: NotPostedReason) -> None:
    o = order(**changes)  # type: ignore[arg-type]
    assert o.not_posted_reason() is reason
    assert order_entry(o, ACCOUNTS) is None


def test_a_closed_cycle_realises_the_fiat_difference() -> None:
    buy = order_entry(order("1", quantity="100", fiat_total="380000"), ACCOUNTS)
    sell = order_entry(
        order("2", side=OrderSide.SELL, quantity="99.9", fiat_total="383616", commission="0.1"),
        ACCOUNTS,
    )
    assert buy is not None
    assert sell is not None
    result = cycle_result("c1", [buy, sell], ACCOUNTS)
    assert result.state is CycleState.CLOSED
    assert result.realised == {"UGX": D(3616)}
    assert result.residual == {"USDT": D(0)}
    assert result.costs == {"USDT": D("0.1")}


def test_an_open_cycle_has_no_realised_figure() -> None:
    buy = order_entry(order("1"), ACCOUNTS)
    sell = order_entry(
        order("2", side=OrderSide.SELL, quantity="60", fiat_total="230000"), ACCOUNTS
    )
    assert buy is not None
    assert sell is not None
    result = cycle_result("c2", [buy, sell], ACCOUNTS)
    assert result.state is CycleState.OPEN
    assert result.realised == {}
    assert result.residual == {"USDT": D(40)}


def line(
    amount: str,
    *,
    fee: str = "0",
    at_offset: int = 0,
    has_time: bool = True,
    txid: str | None = None,
    account: str = "assets:mtn:ugx",
) -> StatementLine:
    return StatementLine(
        source_key="mtn-momo",
        account=account,
        currency="UGX",
        occurred_at=T0 + timedelta(minutes=at_offset),
        has_time=has_time,
        amount=D(amount),
        fee=D(fee),
        transaction_id=txid,
    )


def test_a_statement_line_settles_clearing_and_books_its_fee() -> None:
    e = line_entry(line("-380000", fee="1500"), ACCOUNTS, fee_account="expenses:fees:mtn:ugx")
    assert balances([e]) == {
        "assets:mtn:ugx": D(-381500),
        "clearing:p2p:ugx": D(380000),
        "expenses:fees:mtn:ugx": D(1500),
    }
    with pytest.raises(LedgerError, match="fee_account"):
        line_entry(line("-1", fee="1"), ACCOUNTS, fee_account=None)


def test_a_matched_order_and_line_leave_clearing_at_zero() -> None:
    o = order_entry(order(), ACCOUNTS)
    assert o is not None
    entries = [o, line_entry(line("-380000"), ACCOUNTS, fee_account=None)]
    assert balances(entries)["clearing:p2p:ugx"] == 0


def test_statement_line_keys_are_stable_and_ignore_personal_fields() -> None:
    a = line("-5000")
    b = a.model_copy(update={"memo": "someone", "counterparty": "0700000000"})
    assert a.key == b.key
    assert a.key != line("-5000").model_copy(update={"occurrence": 2}).key
    assert line("-5000", txid="X1").key == line("-6000", txid="X1").key


def test_reclassification_moves_clearing_to_the_target() -> None:
    e = reclassification(
        key="reclass:x",
        at=T0,
        clearing=ACCOUNTS["clearing:p2p:ugx"],
        target=ACCOUNTS["equity:owner:ugx"],
        amount=D(-50000),
        note="own deposit",
    )
    assert balances([e]) == {"clearing:p2p:ugx": D(50000), "equity:owner:ugx": D(-50000)}
    with pytest.raises(LedgerError):
        reclassification(
            key="reclass:y",
            at=T0,
            clearing=ACCOUNTS["clearing:p2p:ugx"],
            target=ACCOUNTS["assets:binance:usdt"],
            amount=D(1),
            note="x",
        )


# --- key permissions -------------------------------------------------------------------------

READ_ONLY = {
    "ipRestrict": True,
    "createTime": 1623840271000,
    "enableReading": True,
    "enableWithdrawals": False,
    "enableInternalTransfer": False,
    "enableMargin": False,
    "enableFutures": False,
    "permitsUniversalTransfer": False,
    "enableVanillaOptions": False,
    "enableFixApiTrade": False,
    "enableFixReadOnly": True,
    "enableSpotAndMarginTrading": False,
    "enablePortfolioMarginTrading": False,
}


def test_a_read_only_ip_restricted_key_passes() -> None:
    assert KeyPermissions.from_response(READ_ONLY).problems() == ()


@pytest.mark.parametrize(
    "change",
    [
        {"enableWithdrawals": True},
        {"enableInternalTransfer": True},
        {"permitsUniversalTransfer": True},
        {"enableSpotAndMarginTrading": True},
        {"enableFutures": True},
        {"enableFixApiTrade": True},
        {"enableSomethingNew": True},
        {"permitsSomethingNew": True},
        {"enableReading": False},
        {"ipRestrict": False},
    ],
)
def test_any_other_permission_or_no_ip_restriction_is_refused(change: dict[str, bool]) -> None:
    assert KeyPermissions.from_response({**READ_ONLY, **change}).problems()


def test_malformed_permissions_fail_closed() -> None:
    with pytest.raises(ValueError):
        KeyPermissions.from_response({k: v for k, v in READ_ONLY.items() if k != "ipRestrict"})
    with pytest.raises(ValueError):
        KeyPermissions.from_response({**READ_ONLY, "enableWithdrawals": "false"})


# --- reconciliation --------------------------------------------------------------------------

RULES = ReconciliationRules(window_minutes=120, timezone="Africa/Kampala")


def oitem(
    key: str,
    *,
    side: OrderSide = OrderSide.BUY,
    amount: str = "380000",
    offset: int = 0,
    rail: str | None = "MTNMobileMoney",
    not_posted: NotPostedReason | None = None,
) -> OrderItem:
    return OrderItem(key, side, "UGX", D(amount), T0 + timedelta(minutes=offset), rail, not_posted)


def litem(
    key: str,
    amount: str = "-380000",
    *,
    offset: int = 0,
    has_time: bool = True,
    account: str = "assets:mtn:ugx",
) -> LineItem:
    return LineItem(key, account, "UGX", D(amount), T0 + timedelta(minutes=offset), has_time)


def test_an_exact_match_in_the_window() -> None:
    r = reconcile([oitem("o1")], [litem("l1", offset=30)], ACCOUNTS, RULES)
    assert [(m.order_key, m.line_key, m.delta_seconds) for m in r.matches] == [("o1", "l1", 1800)]
    assert r.open_items == ()


@pytest.mark.parametrize(
    ("o", "line_item"),
    [
        (oitem("o1"), litem("l1", "-380001")),  # amount differs by 1 UGX
        (oitem("o1"), litem("l1", "380000")),  # wrong direction for a BUY
        (oitem("o1"), litem("l1", offset=121)),  # outside the window
        (oitem("o1"), litem("l1", account="assets:airtel:ugx")),  # other rail's account
    ],
)
def test_no_match_leaves_both_sides_open(o: OrderItem, line_item: LineItem) -> None:
    r = reconcile([o], [line_item], ACCOUNTS, RULES)
    assert r.matches == ()
    assert {i.kind for i in r.open_items} == {
        ExceptionKind.ORDER_WITHOUT_STATEMENT_LINE,
        ExceptionKind.STATEMENT_LINE_WITHOUT_ORDER,
    }


def test_a_sell_matches_money_in_and_a_date_only_line_matches_its_local_day() -> None:
    # T0 is 12:00 in Kampala; a date-only line is stored at local midnight of that day.
    midnight = T0.replace(hour=21, minute=0) - timedelta(days=1)  # 00:00 EAT on 2026-12-20
    line_item = LineItem("l1", "assets:mtn:ugx", "UGX", D(192500), midnight, has_time=False)
    r = reconcile([oitem("o1", side=OrderSide.SELL, amount="192500")], [line_item], ACCOUNTS, RULES)
    assert len(r.matches) == 1
    assert r.matches[0].delta_seconds == 0


def test_unmapped_rails_and_unposted_orders_are_exceptions_and_cancellations_are_not() -> None:
    r = reconcile(
        [
            oitem("o1", rail="SomeOtherWallet"),
            oitem("o2", not_posted=NotPostedReason.MAKER_SIDE_UNVERIFIED),
            oitem("o3", not_posted=NotPostedReason.NOT_COMPLETED),
        ],
        [],
        ACCOUNTS,
        RULES,
    )
    assert [(i.record_key, i.kind) for i in r.open_items] == [
        ("o1", ExceptionKind.UNMAPPED_PAYMENT_METHOD),
        ("o2", ExceptionKind.ORDER_NOT_POSTED),
    ]


def test_the_closest_line_wins_and_stored_matches_are_kept() -> None:
    r = reconcile(
        [oitem("o1")], [litem("far", offset=90), litem("near", offset=-5)], ACCOUNTS, RULES
    )
    assert r.matches[0].line_key == "near"
    again = reconcile(
        [oitem("o1")],
        [litem("far", offset=90), litem("near", offset=-5)],
        ACCOUNTS,
        RULES,
        already_matched=r.matches,
    )
    assert again.matches == ()
    assert [i.record_key for i in again.open_items] == ["far"]


@settings(max_examples=120, deadline=None)
@given(
    st.lists(
        st.tuples(
            st.sampled_from(["1000", "2000", "3000"]),
            st.integers(-200, 200),
            st.sampled_from([OrderSide.BUY, OrderSide.SELL]),
        ),
        max_size=12,
    ),
    st.lists(
        st.tuples(
            st.sampled_from(["1000", "-1000", "2000", "-2000", "3000"]), st.integers(-200, 200)
        ),
        max_size=12,
    ),
    st.randoms(),
)
def test_matching_is_one_to_one_valid_and_independent_of_input_order(
    raw_orders: list[tuple[str, int, OrderSide]],
    raw_lines: list[tuple[str, int]],
    rng: random.Random,
) -> None:
    orders = [oitem(f"o{i}", side=s, amount=a, offset=t) for i, (a, t, s) in enumerate(raw_orders)]
    lines = [litem(f"l{i}", a, offset=t) for i, (a, t) in enumerate(raw_lines)]
    first = reconcile(orders, lines, ACCOUNTS, RULES)
    rng.shuffle(orders)
    rng.shuffle(lines)
    assert reconcile(orders, lines, ACCOUNTS, RULES) == first
    order_keys = [m.order_key for m in first.matches]
    line_keys = [m.line_key for m in first.matches]
    assert len(set(order_keys)) == len(order_keys)
    assert len(set(line_keys)) == len(line_keys)
    by_order = {o.key: o for o in orders}
    by_line = {li.key: li for li in lines}
    for m in first.matches:
        o, li = by_order[m.order_key], by_line[m.line_key]
        assert li.amount == (-o.amount if o.side is OrderSide.BUY else o.amount)
        assert abs(li.at - o.at) <= timedelta(minutes=RULES.window_minutes)
    accounted = set(order_keys) | set(line_keys) | {i.record_key for i in first.open_items}
    assert accounted == set(by_order) | set(by_line)


# --- valuation -------------------------------------------------------------------------------


def snapshot(
    rail: str,
    price: str,
    *,
    age: int = 10,
    available: str = "500",
    direction: TradeDirection = TradeDirection.USER_SELLS_ASSET,
    data_mode: DataMode = DataMode.LIVE,
) -> SnapshotRecord:
    return SnapshotRecord(
        query=IngestionQuery(
            pair=TradingPair(asset="USDT", fiat="UGX"), direction=direction, payment_method_id=rail
        ),
        provider_id="binance" if data_mode is DataMode.LIVE else "mock",
        data_mode=data_mode,
        status=SnapshotStatus.OK,
        observed_at=T0 - timedelta(seconds=age),
        latency_ms=100,
        truncated_by_provider=False,
        summary=SnapshotSummary(
            ad_count=1,
            best_price=D(price),
            worst_price=D(price),
            total_available_quantity=D(available),
            merchant_ad_count=1,
        ),
        advertisements=(
            AdvertisementRecord(
                rank=1,
                advertisement_id="ad-1",
                price=D(price),
                available_quantity=D(available),
                min_limit=D(1),
                max_limit=D(available),
                limit_unit=LimitUnit.ASSET,
                limit_unit_verified=False,
                payment_method_ids=(rail,),
                advertiser_key="0" * PSEUDONYM_LENGTH,
                is_merchant=True,
            ),
        ),
    )


def test_the_conservative_bid_is_the_lowest_fresh_rail_best_bid() -> None:
    quote = conservative_bid(
        [
            snapshot("MTNMobileMoney", "3790.50"),
            snapshot("airtelmoney", "3770.10"),
            snapshot("BANK", "3600", age=10_000),  # stale
            snapshot("BANK", "3500", direction=TradeDirection.USER_BUYS_ASSET),  # other side
        ],
        asset="USDT",
        fiat="UGX",
        now=T0,
        stale_after_seconds=180,
    )
    assert quote is not None
    assert (quote.price, quote.payment_method, quote.rails_considered) == (
        D("3770.10"),
        "airtelmoney",
        2,
    )
    valued = value_holding(D("10.55"), asset="USDT", fiat="UGX", quote=quote)
    assert valued.state is ValuationState.VALUED
    assert valued.value == D(39774)  # 39774.555 rounded down: the operator receives it
    assert not valued.exceeds_visible_depth
    assert value_holding(D(600), asset="USDT", fiat="UGX", quote=quote).exceeds_visible_depth


def test_without_a_fresh_snapshot_the_value_is_unknown() -> None:
    assert (
        conservative_bid(
            [snapshot("BANK", "3600", age=10_000)],
            asset="USDT",
            fiat="UGX",
            now=T0,
            stale_after_seconds=180,
        )
        is None
    )
    unknown = value_holding(D(5), asset="USDT", fiat="UGX", quote=None)
    assert unknown.reason == "no fresh live snapshot of advertisers buying the asset"
    assert unknown.state is ValuationState.UNKNOWN
    assert unknown.value is None
    assert value_holding(D(0), asset="USDT", fiat="UGX", quote=None).value == 0


def test_real_books_are_never_valued_at_mock_prices() -> None:
    assert (
        conservative_bid(
            [snapshot("MTNMobileMoney", "3790", data_mode=DataMode.MOCK)],
            asset="USDT",
            fiat="UGX",
            now=T0,
            stale_after_seconds=180,
        )
        is None
    )
    quote = conservative_bid(
        [
            snapshot("MTNMobileMoney", "3790"),
            snapshot("airtelmoney", "1", data_mode=DataMode.MOCK),
        ],
        asset="USDT",
        fiat="UGX",
        now=T0,
        stale_after_seconds=180,
    )
    assert quote is not None
    assert (quote.price, quote.data_mode) == (D(3790), DataMode.LIVE)


def test_amounts_of_38_digits_stay_exact_through_entries_reversals_and_sums() -> None:
    # More digits than both the default context (28) and financial_context() (34).
    quantity = "12345678901234567890.123456789012345678"
    fiat_total = "98765432109876543210.987654321098765432"
    a = accounts()
    sell = order_entry(order("9", side=OrderSide.SELL, quantity=quantity, fiat_total=fiat_total), a)
    assert sell is not None
    amounts = {p.account: p.amount for p in sell.postings}
    assert amounts["assets:binance:usdt"] == D(quantity).copy_negate()
    assert -D(quantity) != D(quantity).copy_negate()  # unary minus rounds to 28 digits
    assert str(amounts["assets:binance:usdt"]) == "-" + quantity
    assert str(amounts["clearing:p2p:ugx"]) == fiat_total
    undo = reversal(sell, key="manual:undo-9", at=T0, reason="test")
    assert [str(p.amount) for p in undo.postings] == [
        str(p.amount.copy_negate()) for p in sell.postings
    ]
    assert all(v == 0 for v in trial_balance([sell, undo]).values())
    assert str(balances([sell])["assets:binance:usdt"]) == "-" + quantity
