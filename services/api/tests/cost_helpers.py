"""Builders for tariffs, reviews and settlement profiles. Every number here is fictitious."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from app.domain.costs import (
    CostBook,
    Deduction,
    P2PTariffs,
    ProfileVersion,
    Review,
    ReviewDecision,
    RouteAction,
    RouteStep,
    SafetyBuffers,
    SettlementOutcome,
    SettlementProfile,
    SettlementRoute,
    Tariff,
    TariffBracket,
    TariffService,
    TariffSource,
    TariffVersion,
    content_hash,
    new_version,
)
from app.domain.profitability import CycleFacts, ResolvedCosts
from app.domain.provider import DataMode, FreshnessState

D = Decimal
T0 = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
TODAY = T0.date()
MTN, AIRTEL, BANK = "MTNMobileMoney", "airtelmoney", "BANK"
FREE = "Fictitious statement that this service is free."

ADDED, DEDUCTED = Deduction.ADDED_TO_DEBIT, Deduction.DEDUCTED_FROM_AMOUNT
_EXCHANGE = {TariffService.P2P_TAKER, TariffService.P2P_MAKER}


def bracket(low: str = "0", high: str | None = None, **values: str) -> TariffBracket:
    """``bracket("500", "2500", fixed="100")``. Without charges the bracket is free."""

    return TariffBracket(
        min_amount=D(low),
        max_amount=D(high) if high is not None else None,
        **{name: D(value) for name, value in values.items()},
    )


def tariff(
    key: str,
    service: TariffService,
    *brackets: TariffBracket,
    rail: str | None = MTN,
    deduction: Deduction | None = ADDED,
    **overrides: Any,
) -> Tariff:
    exchange = service in _EXCHANGE
    currency = "USDT" if exchange else "UGX"
    values: dict[str, Any] = {
        "key": key,
        "provider": "Fictitious provider",
        "service": service,
        "payment_method_id": None if exchange else rail,
        "description": f"Fictitious {service.value}",
        "amount_currency": currency,
        "fee_currency": currency,
        "deduction": deduction,
        "brackets": brackets,
        "zero_evidence": FREE if any(b.is_free for b in brackets) else None,
        "source": TariffSource(
            url="https://example.test/tariffs",
            title="Fictitious tariffs",
            retrieved_at=T0,
            sha256="e" * 64,
            excerpt="Fictitious excerpt",
        ),
    }
    return Tariff.model_validate({**values, **overrides})


def review(
    digest: str,
    *,
    decision: ReviewDecision = ReviewDecision.VERIFIED,
    effective_from: date = date(2026, 1, 1),
    reverify_by: date = date(2027, 3, 1),
    reviewed_at: datetime = T0 - timedelta(days=1),
) -> Review:
    return Review(
        decision=decision,
        reviewer="Test Reviewer",
        reviewed_at=reviewed_at,
        content_sha256=digest,
        note="Fictitious review",
        effective_from=effective_from,
        reverify_by=reverify_by,
    )


def pending[T: (Tariff, SettlementProfile)](content: T, version: int = 1) -> Any:
    return new_version(content, version, T0 - timedelta(days=2))


def approved[T: (Tariff, SettlementProfile)](content: T, version: int = 1, **dates: Any) -> Any:
    item = new_version(content, version, T0 - timedelta(days=2))
    return item.model_copy(update={"reviews": (review(content_hash(content), **dates),)})


def rejected[T: (Tariff, SettlementProfile)](content: T, version: int = 1) -> Any:
    item = new_version(content, version, T0 - timedelta(days=2))
    decision = review(content_hash(content), decision=ReviewDecision.REJECTED)
    return item.model_copy(update={"reviews": (decision,)})


# --- a complete, simple set of tariffs ----------------------------------------------------------

BUY_FEE, SELL_FEE = "p2p-buy", "p2p-sell"
MTN_SEND, MTN_RECEIVE = "mtn-send", "mtn-receive"
MTN_WITHDRAW, MTN_TAX = "mtn-withdraw", "mtn-tax"
AIRTEL_SEND, AIRTEL_RECEIVE = "airtel-send", "airtel-receive"

S = TariffService


def tariffs(**replace: Tariff | None) -> list[Tariff]:
    """The standard set. ``mtn_send=...`` replaces one, ``mtn_send=None`` removes it."""

    items = {
        "p2p_buy": tariff(BUY_FEE, S.P2P_TAKER, bracket(), deduction=DEDUCTED),
        "p2p_sell": tariff(SELL_FEE, S.P2P_TAKER, bracket()),
        "mtn_send": tariff(MTN_SEND, S.WALLET_SEND, bracket(fixed="500", ratio="0.005")),
        "mtn_receive": tariff(MTN_RECEIVE, S.WALLET_RECEIVE, bracket(), deduction=DEDUCTED),
        "mtn_withdraw": tariff(
            MTN_WITHDRAW, S.AGENT_WITHDRAWAL, bracket(fixed="12500"), tax_inclusive=False
        ),
        "mtn_tax": tariff(MTN_TAX, S.WITHDRAWAL_TAX, bracket(ratio="0.005")),
        "airtel_send": tariff(AIRTEL_SEND, S.WALLET_SEND, bracket(fixed="1000"), rail=AIRTEL),
        "airtel_receive": tariff(
            AIRTEL_RECEIVE, S.WALLET_RECEIVE, bracket(), rail=AIRTEL, deduction=DEDUCTED
        ),
    }
    assert set(replace) <= set(items), replace
    return [t for t in {**items, **replace}.values() if t is not None]


def step(action: RouteAction, rail: str, *keys: str, to: str | None = None) -> RouteStep:
    return RouteStep(action=action, rail=rail, to_rail=to, tariffs=keys, minutes=5)


PAY = step(RouteAction.PAY_SELLER, MTN, MTN_SEND)
RECEIVE = step(RouteAction.RECEIVE_PAYMENT, MTN, MTN_RECEIVE)
RECEIVE_AIRTEL = step(RouteAction.RECEIVE_PAYMENT, AIRTEL, AIRTEL_RECEIVE)
WITHDRAW = step(RouteAction.CASH_WITHDRAWAL, MTN, MTN_WITHDRAW, MTN_TAX)
MOVE_BACK = step(RouteAction.MOVE_FUNDS, AIRTEL, AIRTEL_SEND, MTN_RECEIVE, to=MTN)

RETAINED = SettlementRoute(
    buy_rail=MTN, sell_rail=MTN, outcome=SettlementOutcome.WALLET_RETAINED, steps=(PAY, RECEIVE)
)
WITHDRAWN = SettlementRoute(
    buy_rail=MTN,
    sell_rail=MTN,
    outcome=SettlementOutcome.CASH_WITHDRAWN,
    steps=(PAY, RECEIVE, WITHDRAW),
)
RETURNED = SettlementRoute(
    buy_rail=MTN,
    sell_rail=AIRTEL,
    outcome=SettlementOutcome.RETURNED_TO_BUY_RAIL,
    steps=(PAY, RECEIVE_AIRTEL, MOVE_BACK),
)


def settlement(
    *routes: SettlementRoute,
    slippage: str = "0",
    risk: str = "0",
    fixed: str = "0",
    capital: str = "100000000",
    **overrides: Any,
) -> SettlementProfile:
    values: dict[str, Any] = {
        "key": "test-operator",
        "description": "Fictitious operator",
        "asset": "USDT",
        "fiat": "UGX",
        "p2p": P2PTariffs(buy_taker=BUY_FEE, sell_taker=SELL_FEE),
        "routes": routes or (RETAINED,),
        "capital_ceiling": D(capital),
        "max_ad_share": D(1),
        "min_counterparty_orders": 0,
        "accept_unverified_ad_limits": True,
        "buffers": SafetyBuffers(slippage_ratio=D(slippage), risk_ratio=D(risk), fixed=D(fixed)),
    }
    return SettlementProfile.model_validate({**values, **overrides})


def book(
    tariff_versions: Iterable[TariffVersion],
    profiles: Iterable[ProfileVersion],
    loaded_at: datetime = T0,
) -> CostBook:
    grouped: dict[str, tuple[TariffVersion, ...]] = {}
    for item in tariff_versions:
        grouped[item.content.key] = (*grouped.get(item.content.key, ()), item)
    return CostBook(tariffs=grouped, profiles=tuple(profiles), loaded_at=loaded_at)


def verified_book(
    *routes: SettlementRoute,
    loaded_at: datetime = T0,
    profile: SettlementProfile | None = None,
    **replace: Tariff | None,
) -> CostBook:
    """Every tariff and the profile verified: the only state in which a net figure exists."""

    return book(
        [approved(t) for t in tariffs(**replace)],
        [approved(profile or settlement(*routes))],
        loaded_at,
    )


def verified_costs(*routes: SettlementRoute, today: date = TODAY, **kwargs: Any) -> ResolvedCosts:
    return ResolvedCosts(verified_book(*routes, **kwargs), today)


def no_costs() -> ResolvedCosts:
    return ResolvedCosts(CostBook(loaded_at=T0), TODAY)


def facts(sell_rail: str = MTN, **overrides: Any) -> CycleFacts:
    """Buy 200 USDT at 3,700 and sell at 3,760: 740,000 out, 752,000 back, 12,000 gross."""

    values: dict[str, Any] = {
        "data_mode": DataMode.LIVE,
        "freshness": FreshnessState.LIVE,
        "asset": "USDT",
        "fiat": "UGX",
        "fiat_minor_units": 0,
        "asset_scale": 2,
        "buy_rail": MTN,
        "sell_rail": sell_rail,
        "buy_price": D("3700"),
        "sell_price": D("3760"),
        "quantity": D("200"),
        "buy_available": D("1000"),
        "sell_available": D("1000"),
        "sell_minimum": D("10"),
        "limits_verified": True,
        "counterparty_orders": (250, 250),
    }
    return CycleFacts.model_validate({**values, **overrides})
