"""Pure financial helper functions.

These are building blocks only. The arbitrage/profitability engine is Phase 03 and must be
built (and reviewed) on top of these, not inside them.
"""

from __future__ import annotations

from decimal import Decimal

from app.domain.money import CurrencyMismatchError, ExchangeRate, Money
from app.domain.precision import financial_context, to_decimal


def gross_spread_ratio(buy_rate: ExchangeRate, sell_rate: ExchangeRate) -> Decimal:
    """Gross spread between acquiring an asset at ``buy_rate`` and disposing at ``sell_rate``.

    Returns a ratio (0.0074 means 0.74 %). Excludes every fee and cost; it is *not* a profit
    figure. Negative values mean the sell rate is below the buy rate.
    """

    if (buy_rate.base.code, buy_rate.quote.code) != (sell_rate.base.code, sell_rate.quote.code):
        raise CurrencyMismatchError("Spread requires rates for the same pair")
    with financial_context():
        return (sell_rate.rate - buy_rate.rate) / buy_rate.rate


def apply_fee_ratio(amount: Money, fee_ratio: Decimal | int | str) -> Money:
    """Return the fee charged on ``amount`` at ``fee_ratio`` (0.001 = 0.1 %), unrounded."""

    ratio = to_decimal(fee_ratio)
    if ratio < 0 or ratio >= 1:
        raise ValueError("fee_ratio must be in [0, 1)")
    return amount.times(ratio)


def return_ratio(invested: Money, final: Money) -> Decimal:
    """Simple return ``(final - invested) / invested`` as a ratio, unrounded."""

    if invested.amount <= 0:
        raise ValueError("invested amount must be positive")
    difference = final - invested  # raises on currency mismatch
    with financial_context():
        return difference.amount / invested.amount
