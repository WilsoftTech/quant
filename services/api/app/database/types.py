"""Column types for financial values. Floating-point column types are never used for money.

See docs/architecture/FINANCIAL_PRECISION.md for the scale choices.
"""

from __future__ import annotations

from typing import Final

from sqlalchemy import Numeric

from app.domain.precision import (
    CRYPTO_STORAGE_SCALE,
    FIAT_STORAGE_SCALE,
    RATE_STORAGE_SCALE,
    RATIO_STORAGE_SCALE,
)

#: Fiat amounts, e.g. UGX. NUMERIC(38, 8): 30 integer digits, wider than any ISO minor unit.
FiatAmount: Final = Numeric(38, FIAT_STORAGE_SCALE, asdecimal=True)
#: Crypto quantities. NUMERIC(38, 18) covers 18-decimal tokens without truncation.
CryptoAmount: Final = Numeric(38, CRYPTO_STORAGE_SCALE, asdecimal=True)
#: Exchange rates (fiat per unit of asset).
ExchangeRateValue: Final = Numeric(38, RATE_STORAGE_SCALE, asdecimal=True)
#: Ratios such as fees, completion rates and returns (0.0125 = 1.25 %).
RatioValue: Final = Numeric(20, RATIO_STORAGE_SCALE, asdecimal=True)
