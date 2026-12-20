from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.domain.calculations import apply_fee_ratio, gross_spread_ratio, return_ratio
from app.domain.currency import UnsupportedCurrencyError, get_crypto_asset, get_fiat_currency
from app.domain.market import MerchantStatistics, OrderLimits, TradingPair
from app.domain.money import CryptoQuantity, CurrencyMismatchError, ExchangeRate, Money
from app.domain.precision import FloatNotAllowedError, SettlementSide, financial_context


class TestCurrencies:
    def test_ugx_has_zero_minor_units_per_iso_4217(self) -> None:
        ugx = get_fiat_currency("ugx")
        assert (ugx.code, ugx.numeric_code, ugx.minor_units) == ("UGX", "800", 0)

    @pytest.mark.parametrize("code", ["", "UG", "UGXX", "u1x", "XYZ"])
    def test_invalid_or_unsupported_fiat(self, code: str) -> None:
        with pytest.raises(UnsupportedCurrencyError):
            get_fiat_currency(code)

    def test_unsupported_asset(self) -> None:
        with pytest.raises(UnsupportedCurrencyError):
            get_crypto_asset("DOGE")

    def test_trading_pair_validates_codes(self) -> None:
        assert TradingPair(asset="usdt", fiat="ugx").symbol == "USDT/UGX"
        with pytest.raises(ValidationError):
            TradingPair(asset="USDT", fiat="ABC")


class TestMoney:
    def test_construction_rejects_float(self) -> None:
        with pytest.raises(FloatNotAllowedError):
            Money.of(0.1, "UGX")  # type: ignore[arg-type]

    def test_addition_and_subtraction_are_exact(self) -> None:
        total = Money.of("0.1", "USD") + Money.of("0.2", "USD")
        assert total.amount == Decimal("0.3")
        assert (total - Money.of("0.3", "USD")).amount == Decimal("0.0")

    def test_currency_mismatch(self) -> None:
        with pytest.raises(CurrencyMismatchError):
            _ = Money.of(1, "UGX") + Money.of(1, "KES")

    def test_rounding_at_boundary(self) -> None:
        amount = Money.of("150000.6", "UGX")
        assert amount.rounded().amount == Decimal("150001")
        assert amount.rounded(SettlementSide.RECEIVE).amount == Decimal("150000")

    def test_immutability(self) -> None:
        money = Money.of(1, "UGX")
        with pytest.raises(AttributeError):
            money.amount = Decimal(2)  # type: ignore[misc]


class TestExchangeRate:
    def test_conversion_is_exact_and_unrounded(self) -> None:
        rate = ExchangeRate.of("4313.98", "USDT", "UGX")
        fiat = rate.to_fiat(CryptoQuantity.of("25.5", "USDT"))
        assert fiat.amount == Decimal("110006.490")
        assert fiat.rounded().amount == Decimal("110006")

    def test_round_trip(self) -> None:
        rate = ExchangeRate.of("4000", "USDT", "UGX")
        assert rate.to_crypto(Money.of("100000", "UGX")).amount == Decimal("25")

    def test_rejects_non_positive_rate(self) -> None:
        with pytest.raises(ValueError):
            ExchangeRate.of("0", "USDT", "UGX")

    def test_rejects_wrong_currency(self) -> None:
        rate = ExchangeRate.of("4000", "USDT", "UGX")
        with pytest.raises(CurrencyMismatchError):
            rate.to_crypto(Money.of(1, "KES"))


class TestCalculations:
    def test_gross_spread_ratio(self) -> None:
        buy = ExchangeRate.of("4313.98", "USDT", "UGX")
        sell = ExchangeRate.of("4345.12", "USDT", "UGX")
        ratio = gross_spread_ratio(buy, sell)
        with financial_context():  # 34 digits; the default context would give only 28
            expected = (Decimal("4345.12") - Decimal("4313.98")) / Decimal("4313.98")
        assert ratio == expected
        assert len(ratio.as_tuple().digits) == 34
        assert ratio > 0

    def test_fee_ratio_bounds(self) -> None:
        assert apply_fee_ratio(Money.of("100000", "UGX"), "0.001").amount == Decimal("100.000")
        with pytest.raises(ValueError):
            apply_fee_ratio(Money.of(1, "UGX"), "1")

    def test_return_ratio(self) -> None:
        assert return_ratio(Money.of("100", "UGX"), Money.of("101", "UGX")) == Decimal("0.01")
        with pytest.raises(ValueError):
            return_ratio(Money.of("0", "UGX"), Money.of("1", "UGX"))


class TestDomainValidation:
    def test_limits_reject_float_and_inverted_bounds(self) -> None:
        with pytest.raises(ValidationError):
            OrderLimits(minimum=1.5, maximum=Decimal(2), unit="ASSET", unit_verified=True)  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            OrderLimits(minimum=Decimal(5), maximum=Decimal(2), unit="ASSET", unit_verified=True)  # type: ignore[arg-type]

    def test_completion_ratio_must_be_a_fraction(self) -> None:
        with pytest.raises(ValidationError):
            MerchantStatistics(
                nickname="x", is_merchant=False, month_completion_ratio=Decimal("97.8")
            )
