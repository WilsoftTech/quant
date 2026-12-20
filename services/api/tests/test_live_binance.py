"""LIVE feasibility tests against the public Binance P2P Skill endpoints.

Excluded from normal runs and CI (``-m 'not live'`` in pyproject). Run explicitly with::

    uv run pytest -m live

These make a handful of read-only GET requests. They are the only tests whose passing says
anything about live Binance availability.
"""

from __future__ import annotations

import pytest

from app.domain.market import AdvertisementQuery, TradeDirection, TradingPair
from app.domain.provider import DataMode, FreshnessState, HealthStatus
from app.providers.binance.provider import BinanceP2PProvider

PAIR = TradingPair(asset="USDT", fiat="UGX")
pytestmark = [pytest.mark.live, pytest.mark.anyio]


@pytest.fixture
async def provider() -> BinanceP2PProvider:
    return BinanceP2PProvider(
        pairs=(PAIR,), base_url="https://www.binance.com", timeout_seconds=15, max_age_seconds=60
    )


async def test_live_health(provider: BinanceP2PProvider) -> None:
    health = await provider.check_health()
    await provider.aclose()
    assert health.status is HealthStatus.HEALTHY, health


async def test_live_payment_methods_include_mobile_money(provider: BinanceP2PProvider) -> None:
    methods = await provider.list_payment_methods(PAIR)
    await provider.aclose()
    ids = {m.identifier for m in methods}
    assert "MTNMobileMoney" in ids
    assert "airtelmoney" in ids


@pytest.mark.parametrize(
    "direction", [TradeDirection.USER_BUYS_ASSET, TradeDirection.USER_SELLS_ASSET]
)
async def test_live_advertisements(provider: BinanceP2PProvider, direction: TradeDirection) -> None:
    page = await provider.get_advertisements(
        AdvertisementQuery(pair=PAIR, direction=direction, limit=10)
    )
    await provider.aclose()
    assert page.freshness.state is FreshnessState.LIVE
    assert page.advertisements, "no UGX advertisements returned"
    prices = [ad.price for ad in page.advertisements]
    expected = sorted(prices, reverse=not direction.best_price_is_lowest)
    assert prices == expected, "ordering no longer matches the documented direction semantics"
    assert all(ad.data_mode is DataMode.LIVE for ad in page.advertisements)
