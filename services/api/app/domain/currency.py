"""Fiat currencies (ISO 4217) and crypto assets known to the platform.

The registries are deliberately small: a code is only added when the platform supports it.
Unknown codes are rejected rather than silently accepted.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

_ISO_4217_PATTERN: Final = re.compile(r"^[A-Z]{3}$")
_ASSET_PATTERN: Final = re.compile(r"^[A-Z0-9]{2,10}$")


class UnsupportedCurrencyError(ValueError):
    """Raised for malformed or unsupported currency / asset codes."""


@dataclass(frozen=True, slots=True)
class FiatCurrency:
    """An ISO 4217 fiat currency.

    ``minor_units`` is the ISO 4217 exponent: the number of fractional digits used for
    amounts of this currency. UGX has 0 minor units (no cents are in circulation).
    """

    code: str
    numeric_code: str
    minor_units: int
    name: str


@dataclass(frozen=True, slots=True)
class CryptoAsset:
    """A crypto asset.

    ``storage_scale`` is the number of fractional digits the platform stores. It is at least
    the asset's on-chain precision so no stored quantity is ever truncated.
    """

    code: str
    name: str
    storage_scale: int


# ISO 4217 data (code, numeric code, minor units).
_FIAT_CURRENCIES: Final[dict[str, FiatCurrency]] = {
    c.code: c
    for c in (
        FiatCurrency("UGX", "800", 0, "Uganda Shilling"),
        FiatCurrency("KES", "404", 2, "Kenyan Shilling"),
        FiatCurrency("TZS", "834", 2, "Tanzanian Shilling"),
        FiatCurrency("RWF", "646", 0, "Rwanda Franc"),
        FiatCurrency("USD", "840", 2, "US Dollar"),
    )
}

_CRYPTO_ASSETS: Final[dict[str, CryptoAsset]] = {
    a.code: a
    for a in (
        # USDT uses 6 decimals on its major chains; 18 covers every supported chain.
        CryptoAsset("USDT", "Tether USD", 18),
    )
}


def get_fiat_currency(code: str) -> FiatCurrency:
    normalized = code.strip().upper() if isinstance(code, str) else code
    if not isinstance(normalized, str) or not _ISO_4217_PATTERN.fullmatch(normalized):
        raise UnsupportedCurrencyError(f"Invalid ISO 4217 currency code: {code!r}")
    try:
        return _FIAT_CURRENCIES[normalized]
    except KeyError as exc:
        raise UnsupportedCurrencyError(f"Unsupported fiat currency: {normalized}") from exc


def get_crypto_asset(code: str) -> CryptoAsset:
    normalized = code.strip().upper() if isinstance(code, str) else code
    if not isinstance(normalized, str) or not _ASSET_PATTERN.fullmatch(normalized):
        raise UnsupportedCurrencyError(f"Invalid crypto asset code: {code!r}")
    try:
        return _CRYPTO_ASSETS[normalized]
    except KeyError as exc:
        raise UnsupportedCurrencyError(f"Unsupported crypto asset: {normalized}") from exc


def supported_fiat_codes() -> tuple[str, ...]:
    return tuple(_FIAT_CURRENCIES)


def supported_asset_codes() -> tuple[str, ...]:
    return tuple(_CRYPTO_ASSETS)
