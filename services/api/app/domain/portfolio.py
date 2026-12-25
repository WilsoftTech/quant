"""Portfolio: balances, valuation of asset holdings in fiat, realised results (Phase 07).

**Valuation policy (docs/decisions/0019): conservative bid.** An asset holding is valued at the
price the operator could sell it for now. Among the fresh successful snapshots of the user-sells
direction (advertisers who buy the asset), take each rail's best price, then the **lowest** of
those: a price available on every rail observed. The value is rounded down to the fiat's minor
units. Only ``LIVE`` snapshots count: real books are never valued at simulated (``MOCK``) prices.
Without a fresh live snapshot the value is ``UNKNOWN``, never an old or substituted price. The
holding is flagged when it exceeds the visible quantity of that slice: the top 20 ads may not
absorb it at that price.

Pure: no I/O.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from pydantic import AwareDatetime

from app.domain.costs import CostModel
from app.domain.currency import get_fiat_currency
from app.domain.ingestion import SnapshotRecord, SnapshotStatus
from app.domain.market import TradeDirection
from app.domain.precision import SettlementSide, financial_context, round_fiat
from app.domain.provider import DataMode


class ValuationState(StrEnum):
    VALUED = "VALUED"
    UNKNOWN = "UNKNOWN"


class BidQuote(CostModel):
    asset: str
    fiat: str
    price: Decimal
    payment_method: str
    observed_at: AwareDatetime
    data_mode: DataMode
    visible_quantity: Decimal
    rails_considered: int


class Valuation(CostModel):
    asset: str
    fiat: str
    quantity: Decimal
    state: ValuationState
    value: Decimal | None = None
    quote: BidQuote | None = None
    exceeds_visible_depth: bool = False
    reason: str | None = None


def conservative_bid(
    snapshots: Iterable[SnapshotRecord],
    *,
    asset: str,
    fiat: str,
    now: datetime,
    stale_after_seconds: int,
) -> BidQuote | None:
    """The lowest per-rail best bid among fresh LIVE snapshots; None without one."""

    oldest = now - timedelta(seconds=stale_after_seconds)
    fresh = [
        (s, s.summary.best_price, s.summary.total_available_quantity)
        for s in snapshots
        if s.status is SnapshotStatus.OK
        and s.data_mode is DataMode.LIVE
        and s.query.direction is TradeDirection.USER_SELLS_ASSET
        and s.query.pair.asset == asset
        and s.query.pair.fiat == fiat
        and s.summary is not None
        and s.summary.best_price is not None
        and oldest <= s.observed_at <= now
    ]
    if not fresh:
        return None
    chosen, price, visible = min(fresh, key=lambda f: (f[1], f[0].query.payment_method_id))
    return BidQuote(
        asset=asset,
        fiat=fiat,
        price=price,
        payment_method=chosen.query.payment_method_id,
        observed_at=chosen.observed_at,
        data_mode=chosen.data_mode,
        visible_quantity=visible,
        rails_considered=len({f[0].query.payment_method_id for f in fresh}),
    )


def value_holding(quantity: Decimal, *, asset: str, fiat: str, quote: BidQuote | None) -> Valuation:
    if quantity == 0:
        return Valuation(
            asset=asset, fiat=fiat, quantity=quantity, state=ValuationState.VALUED, value=Decimal(0)
        )
    if quote is None:
        return Valuation(
            asset=asset,
            fiat=fiat,
            quantity=quantity,
            state=ValuationState.UNKNOWN,
            reason="no fresh live snapshot of advertisers buying the asset",
        )
    if quantity < 0:
        return Valuation(
            asset=asset,
            fiat=fiat,
            quantity=quantity,
            state=ValuationState.UNKNOWN,
            quote=quote,
            reason="the holding is negative: the books are incomplete",
        )
    with financial_context():
        exact = quantity * quote.price
    value = round_fiat(exact, get_fiat_currency(fiat).minor_units, SettlementSide.RECEIVE)
    return Valuation(
        asset=asset,
        fiat=fiat,
        quantity=quantity,
        state=ValuationState.VALUED,
        value=value,
        quote=quote,
        exceeds_visible_depth=quantity > quote.visible_quantity,
    )
