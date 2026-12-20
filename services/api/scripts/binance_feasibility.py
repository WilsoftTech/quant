"""Read-only Binance P2P feasibility probe (manual use only; never runs in CI).

Calls the documented public Binance P2P Skill endpoints a few times (with pauses) and prints a
sanitized summary: advertiser nicknames and ad numbers are omitted.

Usage (from services/api)::

    uv run python -m scripts.binance_feasibility --fiat UGX --asset USDT
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime

from app.domain.market import AdvertisementQuery, TradeDirection, TradingPair
from app.providers.binance.provider import BinanceP2PProvider, binance_trade_type
from app.providers.errors import ProviderError

PAUSE_SECONDS = 3.0


async def run(asset: str, fiat: str, payment_method: str | None) -> dict[str, object]:
    pair = TradingPair(asset=asset, fiat=fiat)
    provider = BinanceP2PProvider(
        pairs=(pair,), base_url="https://www.binance.com", timeout_seconds=15, max_age_seconds=60
    )
    report: dict[str, object] = {
        "run_at_utc": datetime.now(UTC).isoformat(),
        "pair": pair.symbol,
        "payment_method_filter": payment_method,
    }
    try:
        methods = await provider.list_payment_methods(pair)
        report["payment_methods"] = [m.identifier for m in methods]
        for direction in TradeDirection:
            await asyncio.sleep(PAUSE_SECONDS)
            page = await provider.get_advertisements(
                AdvertisementQuery(
                    pair=pair, direction=direction, payment_method_id=payment_method, limit=20
                )
            )
            prices = [str(ad.price) for ad in page.advertisements]
            report[direction.value] = {
                "binance_trade_type": binance_trade_type(direction),
                "advertiser_side": direction.advertiser_side,
                "ads_returned": len(page.advertisements),
                "truncated_by_provider": page.truncated_by_provider,
                "best_price": prices[0] if prices else None,
                "prices": prices,
                "merchant_flags": sum(ad.merchant.is_merchant for ad in page.advertisements),
            }
    except ProviderError as exc:
        report["error"] = {"code": exc.code, "detail": exc.detail}
    finally:
        await provider.aclose()
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--asset", default="USDT")
    parser.add_argument("--fiat", default="UGX")
    parser.add_argument("--payment-method", default=None)
    args = parser.parse_args()
    result = asyncio.run(run(args.asset, args.fiat, args.payment_method))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
