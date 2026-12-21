# Financial Precision Policy

Applies to every authoritative monetary, quantity, rate and return value in Wilsoft Quant.
Code: `services/api/app/domain/precision.py`, `money.py`, `calculations.py`, `database/types.py`.

## 1. Representation

| Rule | Detail |
|---|---|
| Type | Python `decimal.Decimal` in the backend. PostgreSQL `NUMERIC(p, s)` in storage. Decimal strings over JSON. |
| Floats are banned | `to_decimal()` raises `FloatNotAllowedError` for `float`. Pydantic domain models reject floats (`ExactDecimal`). Provider JSON is parsed with `parse_float=Decimal`. |
| Non-finite values | NaN and ±Infinity are rejected everywhere. |
| JSON output | Pydantic serializes `Decimal` as a **string** (e.g. `"4313.98"`). Clients must not `parseFloat` authoritative values. |
| Frontend | Treats financial values as strings. Any future arithmetic in the browser is display-only, never authoritative. |

## 2. Arithmetic context

`FINANCIAL_CONTEXT`: 34 significant digits (IEEE 754 decimal128), `ROUND_HALF_EVEN`. Traps are enabled for `InvalidOperation`, `DivisionByZero` and `Overflow`. Every operation in `Money`, `CryptoQuantity`, `ExchangeRate` and `calculations` runs inside it.

Python's default context has only 28 digits. A test (`test_gross_spread_ratio`) proves the difference, so computations must not rely on the default context.

## 3. Rounding happens only at boundaries

Intermediate results are **never** rounded. Rounding is applied only when a value crosses a defined boundary:

| Boundary | Function | Example |
|---|---|---|
| Display / receipt of a fiat amount | `round_fiat(v, minor_units)` / `Money.rounded()` | `150000.6 UGX → 150001` |
| Settlement (cash actually paid or received) | `round_fiat(v, minor_units, side)` | pay `1000.01 → 1001`, receive `1000.99 → 1000` |
| Crypto quantity at a venue's scale | `round_crypto(v, scale, side)` | Binance P2P USDT asset scale is 2 |
| Exchange-rate storage or display | `round_rate(v, scale)` | `4313.98765 → 4313.99` (scale 2) |
| Percentage display | `ratio_to_percent(ratio)` | `0.012345 → 1.23` |
| Snapshot storage (Phase 02 ingestion) | `fit_scale(v, column_scale)` in `app/domain/ingestion.py` | half-even, **only** if the value has more digits than the column: `4313.00` stays `4313.00`; a ratio `0.12345678905` becomes `0.1234567890` |
| Browser display of API decimals | `formatDecimal` / `formatRatioAsPercent` in `apps/web/lib/format.ts` | string arithmetic, half-up for display only: `"4005.000000000000000000" → "4,005.00"`, `"0.978" → "97.8 %"` |

## 4. Rounding policies

| Quantity | Storage scale | Display scale | Neutral mode | Settlement mode |
|---|---|---|---|---|
| **UGX amounts** | 8 (`NUMERIC(38, 8)`) | **0**: ISO 4217 minor unit for UGX is 0 | `ROUND_HALF_UP` | **Conservative**: amounts the user *pays* → `ROUND_CEILING`; amounts the user *receives* → `ROUND_FLOOR` |
| Other fiat | 8 | ISO 4217 minor units (e.g. KES 2) | `ROUND_HALF_UP` | Conservative (as above) |
| **USDT quantities** | 18 (`NUMERIC(38, 18)`) | Venue asset scale (Binance P2P: 2) | `ROUND_HALF_EVEN` | Conservative (as above) |
| **Exchange rates** (fiat per asset) | 18 (`NUMERIC(38, 18)`) | Provider price scale (Binance UGX: 2) | `ROUND_HALF_EVEN` | n/a (rates are not settled) |
| **Ratios / percentage returns** | 10 (`NUMERIC(20, 10)`, stored as a ratio: 0.0125 = 1.25 %) | 2 decimals of percent | `ROUND_HALF_EVEN` | n/a |

**Why conservative settlement rounding:** rounding must never manufacture profit. When an opportunity is evaluated (Phase 03), costs round up and proceeds round down, so a marginal trade cannot look profitable because of rounding alone.

**Why banker's rounding for rates and ratios:** it is statistically unbiased over many values, which matters for aggregated analytics.

## 5. Currency rules

* Fiat codes are ISO 4217 and validated against a registry (`app/domain/currency.py`). Unknown codes are rejected, not passed through.
* UGX: numeric code 800, **0 minor units**. Provider prices such as 4313.98 UGX per USDT are **rates**, not amounts, so they may have decimals.
* `Money` values in different currencies cannot be added or subtracted (`CurrencyMismatchError`).
* `ExchangeRate.to_fiat` / `to_crypto` return unrounded results. The caller rounds at the boundary.

## 6. Provider data specifics (Binance P2P)

* `monthFinishRate` and `positiveRate` are **fractions in [0, 1]**, not percentages. Validated as such.
* `minTransAmount` / `maxTransAmount` units are undocumented. Observed: asset units. They are stored with `unit_verified = false` and must not be used as authoritative until verified (see the feasibility report §5). The Phase 03 engine uses them as asset limits but marks every opportunity `limits_verified = false` with the `LIMIT_UNIT_UNVERIFIED` warning, and they are never the only size bound (available quantity always applies).

## 7. Testing

`tests/test_precision.py` and `tests/test_money.py` cover: float rejection, non-finite rejection, exact decimal sums, every rounding mode and side (including negatives), ISO minor units, currency mismatch, rate conversion and the 34-digit context. `tests/test_database.py` proves exact NUMERIC round-trips through PostgreSQL.

`tests/test_opportunity_domain.py` covers the Phase 03 formulas below: a hand-calculated cycle, every size bound, fiat-denominated limits, rounding direction, fee tiers, unknown costs, cross-rail transfers, and a seeded randomized test (400 cycles) asserting that the amount paid is never below the exact value, the amount received never above it, costs are never under-counted, a qualifying cycle always has a positive exact net profit, and adding costs never adds profit.

## 8. Opportunity evaluation (Phase 03)

Code: `app/domain/opportunity.py`, `app/domain/costs.py`. Definition and lifecycle: ADR 0010. Notation: `q` quantity of asset, `p_b` buy-ad price, `p_s` sell-ad price (fiat per asset), `m` the fiat's ISO minor units (UGX: 0). ↑ = `ROUND_CEILING` (user pays), ↓ = `ROUND_FLOOR` (user receives), both via `round_fiat(…, side)`.

| Value | Formula | Rounding |
|---|---|---|
| Size `q` | `min(every known bound)`; limits in `FIAT` units are divided by the ad's price; rail limits and the capital ceiling by `p_b` (send, capital) or `p_s` (receive). Must be ≥ both ads' minimum. | ↓ to the venue asset scale (Binance P2P: 2) |
| Fiat paid | `q × p_b` | ↑ to `m` |
| Proceeds (exact) | `q × p_s` | none: used for fees |
| Fiat received | proceeds | ↓ to `m` |
| Gross profit | received − paid | exact (both already rounded) |
| Gross spread ratio | `(p_s − p_b) / p_b` | ↓ to 10 digits |
| P2P fee, each leg | `ratio × proceeds` (asset given up is valued at the sell price) | ↑ to `m` |
| Rail send fee (rail A) | `fee_A(fiat paid)` | ↑ to `m` |
| Rail receive fee (rail B) | `fee_B(proceeds)` | ↑ to `m` |
| Transfer fee B→A (cross-rail only) | `fee_BA(proceeds)` | ↑ to `m` |
| Total costs | Σ cost lines | exact; **null if any line is unknown** |
| Net profit | gross profit − total costs | exact; null if any cost is unknown |
| Capital required | fiat paid + send fee (0 when unknown) | exact |
| Net return ratio | net profit / capital required | ↓ to 10 digits |
| Worst-case time | both payment windows + both rails' settlement minutes (+ transfer minutes) | null if any part is unknown |

A fee schedule's value is `tier fixed + fixed + ratio × amount`, clamped to its `min`/`max`; an amount above the last tier has an unknown fee. Fees are computed on the **unrounded** proceeds, which are never below the rounded amount, so a fee can only come out higher. Every rounding step therefore moves profit down or leaves it unchanged.

Display: the web app shows fiat with exactly two decimals (`fiat()`), and returns and spreads with two percent digits **truncated**, not rounded (`returnPercent()` in `features/opportunities/opportunities-view.tsx`), so the screen never shows more return than the engine computed.
