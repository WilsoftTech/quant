from __future__ import annotations

import decimal
from decimal import Decimal

import pytest

from app.domain.precision import (
    FloatNotAllowedError,
    SettlementSide,
    financial_context,
    quantize,
    ratio_to_percent,
    round_crypto,
    round_fiat,
    round_rate,
    to_decimal,
)


class TestToDecimal:
    def test_rejects_binary_float(self) -> None:
        with pytest.raises(FloatNotAllowedError):
            to_decimal(0.1)  # type: ignore[arg-type]

    def test_rejects_bool(self) -> None:
        with pytest.raises(TypeError):
            to_decimal(True)

    @pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity"])
    def test_rejects_non_finite(self, value: str) -> None:
        with pytest.raises(ValueError):
            to_decimal(value)

    def test_rejects_garbage(self) -> None:
        with pytest.raises(ValueError):
            to_decimal("12,5")

    def test_accepts_exact_representations(self) -> None:
        assert to_decimal("4313.98") == Decimal("4313.98")
        assert to_decimal(" 10 ") == Decimal(10)
        assert to_decimal(7) == Decimal(7)
        assert to_decimal(Decimal("0.1")) == Decimal("0.1")

    def test_decimal_sum_is_exact_where_float_is_not(self) -> None:
        assert to_decimal("0.1") + to_decimal("0.2") == Decimal("0.3")
        assert 0.1 + 0.2 != 0.3  # the reason floats are banned


class TestFiatRounding:
    def test_ugx_neutral_rounding_is_half_up_to_whole_shillings(self) -> None:
        assert round_fiat(Decimal("1000.5"), 0) == Decimal("1001")
        assert round_fiat(Decimal("1000.49"), 0) == Decimal("1000")

    def test_pay_side_rounds_up_receive_side_rounds_down(self) -> None:
        assert round_fiat(Decimal("1000.01"), 0, SettlementSide.PAY) == Decimal("1001")
        assert round_fiat(Decimal("1000.99"), 0, SettlementSide.RECEIVE) == Decimal("1000")

    def test_conservative_rounding_for_negative_values(self) -> None:
        assert round_fiat(Decimal("-1000.5"), 0, SettlementSide.PAY) == Decimal("-1000")
        assert round_fiat(Decimal("-1000.5"), 0, SettlementSide.RECEIVE) == Decimal("-1001")

    def test_two_minor_units(self) -> None:
        assert round_fiat(Decimal("10.005"), 2) == Decimal("10.01")


class TestCryptoAndRateRounding:
    def test_crypto_uses_bankers_rounding_by_default(self) -> None:
        assert round_crypto(Decimal("1.125"), 2) == Decimal("1.12")
        assert round_crypto(Decimal("1.135"), 2) == Decimal("1.14")

    def test_crypto_settlement_sides(self) -> None:
        assert round_crypto(Decimal("25.001"), 2, SettlementSide.PAY) == Decimal("25.01")
        assert round_crypto(Decimal("25.009"), 2, SettlementSide.RECEIVE) == Decimal("25.00")

    def test_rate_rounding(self) -> None:
        assert round_rate(Decimal("4313.98765"), 2) == Decimal("4313.99")
        assert round_rate(Decimal("1") / Decimal("3")).as_tuple().exponent == -18

    def test_ratio_to_percent(self) -> None:
        assert ratio_to_percent(Decimal("0.012345")) == Decimal("1.23")
        assert ratio_to_percent(Decimal("0.0125")) == Decimal("1.25")

    def test_negative_scale_rejected(self) -> None:
        with pytest.raises(ValueError):
            quantize(Decimal(1), -1, decimal.ROUND_HALF_EVEN)


class TestFinancialContext:
    def test_division_by_zero_traps(self) -> None:
        with financial_context(), pytest.raises(decimal.DivisionByZero):
            Decimal(1) / Decimal(0)

    def test_precision_is_34_digits(self) -> None:
        with financial_context():
            third = Decimal(1) / Decimal(3)
        assert len(third.as_tuple().digits) == 34
