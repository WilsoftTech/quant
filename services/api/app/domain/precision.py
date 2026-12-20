"""Decimal precision and rounding policy for all authoritative financial values.

Rules (see docs/architecture/FINANCIAL_PRECISION.md):

* Authoritative monetary values are ``decimal.Decimal``. Binary floats are rejected at every
  entry point because they cannot represent most decimal fractions exactly.
* Intermediate calculations run at full precision inside :data:`FINANCIAL_CONTEXT`
  (34 significant digits, IEEE 754 decimal128) with traps for invalid operations,
  division by zero and overflow.
* Rounding happens only at defined financial boundaries (display, storage, settlement),
  using the explicit policies declared in this module.
"""

from __future__ import annotations

import decimal
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import Final

FINANCIAL_CONTEXT: Final = decimal.Context(
    prec=34,
    rounding=ROUND_HALF_EVEN,
    traps=[decimal.InvalidOperation, decimal.DivisionByZero, decimal.Overflow],
)


class FloatNotAllowedError(TypeError):
    """Raised when a binary float is offered where an exact decimal value is required."""


class SettlementSide(StrEnum):
    """Which side of a cash flow a rounded value sits on.

    Conservative rounding always rounds *against* the platform's user: amounts the user pays
    are rounded up, amounts the user receives are rounded down. This prevents rounding from
    ever manufacturing profit that does not exist.
    """

    PAY = "PAY"
    RECEIVE = "RECEIVE"


# ----------------------------------------------------------------------------------------
# Scales (number of fractional digits) at each boundary
# ----------------------------------------------------------------------------------------

#: Internal storage scale for crypto quantities (PostgreSQL NUMERIC(38, 18) column).
CRYPTO_STORAGE_SCALE: Final = 18
#: Internal storage scale for exchange rates (fiat per unit of asset), NUMERIC(38, 18).
RATE_STORAGE_SCALE: Final = 18
#: Internal storage scale for fiat amounts, NUMERIC(38, 8). Wider than any ISO 4217 minor unit.
FIAT_STORAGE_SCALE: Final = 8
#: Ratios (e.g. 0.0125 = 1.25 %) are stored at 10 fractional digits.
RATIO_STORAGE_SCALE: Final = 10
#: Percentages are displayed with 2 fractional digits (e.g. "1.25 %").
PERCENT_DISPLAY_SCALE: Final = 2


def to_decimal(value: Decimal | int | str) -> Decimal:
    """Convert an exact representation to ``Decimal``.

    ``float`` is rejected (it is already inexact). Strings must be finite decimal literals.
    """

    if isinstance(value, bool):
        raise TypeError("bool is not a valid monetary value")
    if isinstance(value, float):
        raise FloatNotAllowedError(
            "Binary floats are not permitted for financial values; pass a str or Decimal."
        )
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, str):
        try:
            result = Decimal(value.strip())
        except decimal.InvalidOperation as exc:
            raise ValueError(f"Invalid decimal literal: {value!r}") from exc
    else:  # pragma: no cover - defensive, guarded by typing
        raise TypeError(f"Unsupported type for decimal conversion: {type(value).__name__}")
    if not result.is_finite():
        raise ValueError("Financial values must be finite (no NaN or Infinity).")
    return result


@contextmanager
def financial_context() -> Iterator[decimal.Context]:
    """Run a block of arithmetic inside the financial decimal context."""

    with decimal.localcontext(FINANCIAL_CONTEXT) as ctx:
        yield ctx


def quantize(value: Decimal, scale: int, rounding: str) -> Decimal:
    """Round ``value`` to ``scale`` fractional digits with an explicit rounding mode."""

    if scale < 0:
        raise ValueError("scale must be >= 0")
    exponent = Decimal(1).scaleb(-scale)
    with financial_context():
        return value.quantize(exponent, rounding=rounding)


def round_fiat(value: Decimal, minor_units: int, side: SettlementSide | None = None) -> Decimal:
    """Round a fiat amount to its ISO 4217 minor units.

    Without ``side`` the neutral display policy (half-up, the convention people expect on
    receipts) is used. With ``side`` the conservative settlement policy applies.
    """

    return quantize(value, minor_units, _side_rounding(side, neutral=ROUND_HALF_UP))


def round_crypto(value: Decimal, scale: int, side: SettlementSide | None = None) -> Decimal:
    """Round a crypto quantity to ``scale`` digits (e.g. a provider's asset scale)."""

    return quantize(value, scale, _side_rounding(side, neutral=ROUND_HALF_EVEN))


def round_rate(value: Decimal, scale: int = RATE_STORAGE_SCALE) -> Decimal:
    """Round an exchange rate. Rates are neutral (banker's rounding)."""

    return quantize(value, scale, ROUND_HALF_EVEN)


def ratio_to_percent(ratio: Decimal, scale: int = PERCENT_DISPLAY_SCALE) -> Decimal:
    """Convert a ratio (0.0125) to a displayed percentage (1.25) with banker's rounding."""

    with financial_context():
        return quantize(ratio * 100, scale, ROUND_HALF_EVEN)


def _side_rounding(side: SettlementSide | None, *, neutral: str) -> str:
    if side is None:
        return neutral
    return ROUND_CEILING if side is SettlementSide.PAY else ROUND_FLOOR
