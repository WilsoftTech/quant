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
| Frontend | Treats financial values as strings and formats them with string arithmetic (`lib/format.ts`, `lib/decimal.ts`). One exception: `lib/charts/adapter.ts` converts to `number` only to plot a chart, and nothing it produces is displayed as a figure or fed back into a calculation ([ADR 0013](../decisions/0013-chart-library-lightweight-charts.md)). A test fails if any other module calls `parseFloat`, `Number`, `parseInt` or `toFixed`. |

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

`tests/test_opportunity_domain.py` covers the §8 formulas (a hand-calculated cycle, every size bound, fiat-denominated limits, rounding direction). `tests/test_costs.py` and `tests/test_profitability.py` cover §9: brackets and their edges, tax, deduction methods, retained and withdrawn proceeds, buffers, every blocker, and seeded randomized checks of the invariants.

## 8. Opportunity evaluation (Phase 03)

Code: `app/domain/opportunity.py`. Definition and lifecycle: ADR 0010. Notation: `q` quantity of asset, `p_b` buy-ad price, `p_s` sell-ad price (fiat per asset), `m` the fiat's ISO minor units (UGX: 0). ↑ = `ROUND_CEILING` (user pays), ↓ = `ROUND_FLOOR` (user receives), both via `round_fiat(…, side)`.

| Value | Formula | Rounding |
|---|---|---|
| Size `q` | `min(every known bound)`; limits in `FIAT` units are divided by the ad's price; rail limits and the capital ceiling by `p_b` (send, capital) or `p_s` (receive). Must be ≥ both ads' minimum. | ↓ to the venue asset scale (Binance P2P: 2) |
| Fiat paid | `q × p_b` | ↑ to `m` |
| Proceeds (exact) | `q × p_s` | none: used for fees |
| Fiat received | proceeds | ↓ to `m` |
| Gross profit | received − paid | exact (both already rounded) |
| Gross spread ratio | `(p_s − p_b) / p_b` | ↓ to 10 digits |
| Costs and net profit | see §9 | null unless the gate passes |
| Capital required, gate blocked | fiat paid (the sending charge is not known) | exact |
| Worst-case time | both payment windows + both rails' settlement minutes (+ transfer minutes) | null if any part is unknown |

Every rounding step moves the result down or leaves it unchanged.

Display: the web app shows fiat with exactly two decimals (`fiat()`), and returns and spreads with two percent digits **truncated**, not rounded (`returnPercent()` in `features/opportunities/opportunities-view.tsx`), so the screen never shows more return than the engine computed.

## 9. Costs and projected net profit (Phase 03A)

Code: `app/domain/profitability.py` (the only place that computes net figures) and `app/domain/costs.py`. Design: [ADR 0012](../decisions/0012-verified-tariffs-and-profitability-gate.md). Nothing below runs unless every charge on the route is verified and applicable.

**Charge of a bracket:** `fixed + ratio × amount`, clamped to the bracket's `minimum` and `maximum`. The bracket is the one containing the amount. An amount no bracket covers blocks: charges are never extrapolated.

| Step | Formula | Rounding |
|---|---|---|
| Fiat paid | `q × p_b` | ↑ to `m` |
| Buy fee (asset) | `charge(q)`, taken from the asset bought | ↑ to 8 decimals |
| Asset received | `q − buy fee` | exact |
| Sell fee (asset) | `charge(sold)`, on top of the asset sold | ↑ to 8 decimals |
| Asset sold | the most that can be sold while the balance also covers the sell fee | ↓ to the venue scale (2) |
| Fiat received | `sold × p_s` | ↓ to `m` |
| Rail charge, `ADDED_TO_DEBIT` | `charge(amount)`; the amount is reduced until the balance covers amount + charge | ↑ to `m` |
| Rail charge, `DEDUCTED_FROM_AMOUNT` | `charge(amount)`, taken from what arrives | ↑ to `m` |
| Withdrawal tax | `charge(amount withdrawn)`, once; not charged separately when the verified fee states it includes the tax | ↑ to `m` |
| Buffers | `slippage × fiat received`, `risk × fiat paid`, `fixed` | ↑ to `m` |
| Capital required | `fiat paid + sending charge` | exact |
| **Net profit (projected)** | `cash withdrawn + balance retained − capital required − buffers` | exact |
| Net return ratio | `net profit / capital required` | ↓ to 10 digits |

* Exchange fees are shown in the asset and as their effect in fiat. What cannot be sold because orders use whole steps appears as its own `ROUNDING` line.
* The net figure is computed twice, by following the money and as gross proceeds minus all lines. A difference raises an error instead of returning a number.
* Buffers are assumptions the operator chose. They are totalled separately from costs.
* Worst-case time is both payment windows plus the minutes of every route step, and null when any step does not state its time.
* All figures are **projected**: they assume both orders fill at the observed prices.

## 10. Simulation metrics (Phase 06)

Code: `app/domain/performance.py`. Design: [ADR 0016](../decisions/0016-simulation-execution-assumptions.md). Every figure describes a simulation labelled `PAPER`. It is not a realized result.

Each cycle's net figure is the gate's projected net profit (§9) less execution friction from the assumptions:

* a timed-out order loses the sending charge (`capital required − fiat paid`)
* a transfer failure costs `transfer_failure_cost`
* cost stress costs `cost_stress_ratio × capital required`, ↑ to `m`
* a stranded asset is written down by its whole capital

A cycle that paid nothing (missed, cancelled) nets 0. An abandoned cycle has no result and is left out of every sum.

Inputs are already whole fiat minor units, so sums are exact. Only ratios and averages round, and they round **against the strategy**: profit measures down, loss measures up.

| Metric | Formula | Rounding |
|---|---|---|
| Net P&L | Σ net over cycles with a result | exact |
| Gross profit | Σ (projected net + gate lines) over completed cycles | exact |
| Costs / buffers / friction | Σ `CHARGE`+`TAX`+`ROUNDING` lines / Σ `ASSUMPTION` lines (completed) / Σ friction (all) | exact |
| Check | net = gross − costs − buffers − friction; otherwise an error, not a number | — |
| Hit rate | profitable completed / completed | ↓ to 10 digits |
| Return on capital | net P&L / capital limit | ↓ to 10 digits |
| Average net | Σ net of completed / completed | ↓ to `m` |
| Best / worst cycle | max / min net over completed, timed-out and stranded cycles | exact |
| Max drawdown | largest fall of the cumulative net (by decision time, starting at 0) from an earlier peak | exact |
| Drawdown ratio | max drawdown / capital limit | ↑ to 10 digits |
| Capital utilisation | Σ (capital locked × overlap of its lock with the window) / (capital limit × window), in microseconds | half-even to 10 digits |

* Sensitivity scenarios report the same metrics, each with the hash of its assumptions and results.
* Draws are 9-digit decimals from SHA-512 (no floats, no global random state).
* Partial-fill sizes are `min ratio + (1 − min ratio) × draw` of the planned quantity, ↓ to the venue scale.

## 11. Ledger and portfolio (Phase 07)

Code: `app/domain/ledger.py`, `app/domain/ledger_sources.py`, `app/domain/portfolio.py`. Design: [ADR 0018](../decisions/0018-signed-read-only-account-history-and-ledger.md), [ADR 0019](../decisions/0019-portfolio-valuation-conservative-bid.md). These are the operator's real books, labelled `REAL`.

* **Amounts.** Every posting is signed (debit positive), non-zero, with at most 18 fractional digits and below 10²⁰ in absolute value. Stored as `NUMERIC(38,18)`. UGX amounts arrive in whole shillings and USDT amounts at Binance's scale, so nothing is rounded on the way in.
* **Exact arithmetic.** Ledger amounts can have 38 digits, more than `financial_context()` holds (34). Ledger sums therefore run in `ledger_context()`: 80 digits with `Inexact` trapped, so a sum is exact or raises. Signs are flipped with `copy_negate()` and magnitudes taken with `copy_abs()`, because unary minus and `abs()` round to the current context, which is 28 digits by default. A test checks a 38-digit order through its entry, its reversal and the sums.
* **Balance.** An entry sums to zero **per currency**. A currency exchange uses one conversion (trading) account per currency, so no exchange rate is ever applied inside an entry. The database repeats the check at commit.
* **Posting rules** (one per source, fixed):

  | Source | Postings |
  |---|---|
  | Binance BUY (taker, completed) | exchange wallet +q · asset conversion −q · fiat conversion +f · P2P clearing −f |
  | Binance SELL | the same with opposite signs |
  | Commission c (in the asset) | exchange fee expense +c · exchange wallet −c |
  | Statement line a (signed, money in positive) | rail account +a · P2P clearing −a |
  | Statement fee e | fee expense +e · rail account −e |
  | Reversal | every posting of the original with its sign flipped |

  `q` is `amount`, `f` is `totalPrice`, `c` is `commission`, exactly as Binance sends them. Maker orders are not posted (`MAKER_SIDE_UNVERIFIED`).
* **Clearing.** The clearing balance is the fiat of orders not yet matched by a statement line. It is zero when everything is reconciled.
* **Realised result of a cycle.** Per currency, the result is minus the sum of the cycle's postings on conversion, income and expense accounts. A cycle is `CLOSED` when that sum is zero in every asset (non-fiat) currency, meaning every unit bought was sold, fees included. Only closed cycles report a realised figure. It is exact: no rounding.
* **Valuation** (ADR 0019): `value = quantity × conservative bid`, computed in `financial_context()` and rounded **down** to the fiat's minor units (`RECEIVE`). There is no value without a fresh `LIVE` price. Capital is the exact sum of the values, reported only when every holding is valued.
* **Shares** are `value / capital`, half-even to 10 digits. They are display only and never summed back.
* **Statement parsing:**
  * plain decimals only, with an optional thousands separator and parentheses for negatives;
  * exponents, currency symbols and floats are refused, and so is an amount beyond the ledger's scale;
  * a debit column is read as money out, whatever its sign.
