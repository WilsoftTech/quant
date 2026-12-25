# ADR 0019: Portfolio valuation at the conservative bid

**Date:** 2026-12-25 · **Status:** Accepted

## Context
The portfolio view shows the operator's capital in UGX. UGX balances need no price. USDT holdings do, and the choice of price is an accounting policy:

* **A mid price** (between the best buy and sell ads) overstates what a sale would bring, by about half the spread.
* **An external reference price** (an exchange rate feed, or CoinGecko, which Phase 04 deferred) adds a dependency and an unreviewed source. It is also not a price the operator can actually trade at on P2P.
* **The best bid on one rail** depends on which rail the operator happens to use, and a rail's best ad may be tiny.

The system's rule throughout is that it never overstates profit: conservative rounding (FINANCIAL_PRECISION §3–4), and the gate of ADR 0012. The operator chose the conservative option on 2026-12-25.

## Decision
* **Price.** A USDT holding is valued at the **conservative bid**:
  1. Take the fresh, successful `LIVE` snapshots of the user-sells direction, meaning advertisers who buy USDT, with UGX.
  2. Take each rail's best price.
  3. Use the **lowest** of those prices. Ties go to the smallest rail identifier.

  The result is a price the operator could get on every rail observed.
* **Freshness.** A snapshot counts while it is no older than `INGESTION_STALE_AFTER_SECONDS`. Prices come from the running ingestion service's latest successful snapshots. Without one, the holding's value is `UNKNOWN`, with a reason. It is never an old price, a substituted price, or a `MOCK` price: real books are not valued at simulated data.
* **Rounding.** The value is rounded **down** to the fiat's minor units (`SettlementSide.RECEIVE`).
* **Depth.** When the holding exceeds the visible quantity of the chosen slice, `exceeds_visible_depth` flags it. The top 20 ads may not absorb a large sale at that price.
* **Totals.** Capital is the sum of the asset accounts' values. It is reported only when every holding is valued (`capital_complete`). Otherwise capital and the shares are `null`, and the UI says *Incomplete*. The P2P clearing balance is shown separately, not as capital.
* **Realised result.** It counts **closed trade cycles only**: cycles whose asset postings net to zero, so every unit bought was sold. A cycle's result is the negative sum of its conversion, income and expense postings, per currency.
* **Unrealised profit is not computed.** The ledger records quantities, not a cost basis per lot.
* **Shown with its source.** Every valuation carries the price, rail, observation time, data mode, visible quantity and number of rails considered. The response's `data_mode` is that of the price, so the UI badge shows it.

## Consequences
* Capital is understated by up to the spread on the rail with the highest bid. That is intended.
* With ingestion off, or stale, USDT is unvalued and capital is not claimed. The view still shows quantities, clearing and realised results.
* No new data source or dependency.

## Revisit when
* A reviewed external reference price is integrated, for a second opinion next to the P2P bid.
* Lot-level cost basis is needed, for unrealised profit or tax exports. Tax treatment needs professional advice.
* Holdings regularly exceed the visible depth. A depth-weighted price would then be needed.
