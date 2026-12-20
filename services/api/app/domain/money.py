"""Exact monetary value objects: fiat money, crypto quantities and exchange rates.

All values are immutable and built on ``Decimal``. Arithmetic across different currencies
raises instead of producing a meaningless number.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app.domain.currency import CryptoAsset, FiatCurrency, get_crypto_asset, get_fiat_currency
from app.domain.precision import (
    SettlementSide,
    financial_context,
    round_crypto,
    round_fiat,
    round_rate,
    to_decimal,
)


class CurrencyMismatchError(ValueError):
    """Raised when values in different currencies are combined."""


@dataclass(frozen=True, slots=True)
class Money:
    """An exact fiat amount, e.g. ``Money.of("150000", "UGX")``."""

    amount: Decimal
    currency: FiatCurrency

    @classmethod
    def of(cls, amount: Decimal | int | str, currency: str | FiatCurrency) -> Money:
        fiat = currency if isinstance(currency, FiatCurrency) else get_fiat_currency(currency)
        return cls(to_decimal(amount), fiat)

    def __post_init__(self) -> None:
        # Guards direct construction as well as ``of``.
        object.__setattr__(self, "amount", to_decimal(self.amount))

    def _check(self, other: Money) -> None:
        if not isinstance(other, Money):
            raise TypeError("Money can only be combined with Money")
        if other.currency.code != self.currency.code:
            raise CurrencyMismatchError(
                f"Cannot combine {self.currency.code} with {other.currency.code}"
            )

    def __add__(self, other: Money) -> Money:
        self._check(other)
        with financial_context():
            return Money(self.amount + other.amount, self.currency)

    def __sub__(self, other: Money) -> Money:
        self._check(other)
        with financial_context():
            return Money(self.amount - other.amount, self.currency)

    def __neg__(self) -> Money:
        return Money(-self.amount, self.currency)

    def times(self, factor: Decimal | int | str) -> Money:
        with financial_context():
            return Money(self.amount * to_decimal(factor), self.currency)

    def rounded(self, side: SettlementSide | None = None) -> Money:
        """Round to the currency's ISO 4217 minor units (a financial boundary)."""

        return Money(round_fiat(self.amount, self.currency.minor_units, side), self.currency)

    def __str__(self) -> str:
        return f"{self.amount} {self.currency.code}"


@dataclass(frozen=True, slots=True)
class CryptoQuantity:
    """An exact crypto amount, e.g. ``CryptoQuantity.of("25.5", "USDT")``."""

    amount: Decimal
    asset: CryptoAsset

    @classmethod
    def of(cls, amount: Decimal | int | str, asset: str | CryptoAsset) -> CryptoQuantity:
        crypto = asset if isinstance(asset, CryptoAsset) else get_crypto_asset(asset)
        return cls(to_decimal(amount), crypto)

    def __post_init__(self) -> None:
        object.__setattr__(self, "amount", to_decimal(self.amount))

    def _check(self, other: CryptoQuantity) -> None:
        if not isinstance(other, CryptoQuantity):
            raise TypeError("CryptoQuantity can only be combined with CryptoQuantity")
        if other.asset.code != self.asset.code:
            raise CurrencyMismatchError(f"Cannot combine {self.asset.code} with {other.asset.code}")

    def __add__(self, other: CryptoQuantity) -> CryptoQuantity:
        self._check(other)
        with financial_context():
            return CryptoQuantity(self.amount + other.amount, self.asset)

    def __sub__(self, other: CryptoQuantity) -> CryptoQuantity:
        self._check(other)
        with financial_context():
            return CryptoQuantity(self.amount - other.amount, self.asset)

    def rounded(self, scale: int, side: SettlementSide | None = None) -> CryptoQuantity:
        return CryptoQuantity(round_crypto(self.amount, scale, side), self.asset)

    def __str__(self) -> str:
        return f"{self.amount} {self.asset.code}"


@dataclass(frozen=True, slots=True)
class ExchangeRate:
    """Units of ``quote`` fiat per one unit of ``base`` asset, e.g. 4313.98 UGX per USDT."""

    base: CryptoAsset
    quote: FiatCurrency
    rate: Decimal

    @classmethod
    def of(
        cls,
        rate: Decimal | int | str,
        base: str | CryptoAsset,
        quote: str | FiatCurrency,
    ) -> ExchangeRate:
        asset = base if isinstance(base, CryptoAsset) else get_crypto_asset(base)
        fiat = quote if isinstance(quote, FiatCurrency) else get_fiat_currency(quote)
        return cls(asset, fiat, to_decimal(rate))

    def __post_init__(self) -> None:
        value = to_decimal(self.rate)
        if value <= 0:
            raise ValueError("Exchange rate must be positive")
        object.__setattr__(self, "rate", value)

    def to_fiat(self, quantity: CryptoQuantity) -> Money:
        """Convert a crypto quantity to fiat at full precision (no rounding)."""

        if quantity.asset.code != self.base.code:
            raise CurrencyMismatchError(
                f"Rate is for {self.base.code}, quantity is {quantity.asset.code}"
            )
        with financial_context():
            return Money(quantity.amount * self.rate, self.quote)

    def to_crypto(self, money: Money) -> CryptoQuantity:
        """Convert a fiat amount to crypto at full precision (no rounding)."""

        if money.currency.code != self.quote.code:
            raise CurrencyMismatchError(
                f"Rate is quoted in {self.quote.code}, amount is {money.currency.code}"
            )
        with financial_context():
            return CryptoQuantity(money.amount / self.rate, self.base)

    def rounded(self, scale: int) -> ExchangeRate:
        return ExchangeRate(self.base, self.quote, round_rate(self.rate, scale))

    def __str__(self) -> str:
        return f"{self.rate} {self.quote.code}/{self.base.code}"
