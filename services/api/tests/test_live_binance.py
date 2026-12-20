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


async def test_live_ingestion_cycle_covers_every_configured_slice() -> None:
    """One real ingestion cycle (6 spaced GETs), no storage. Proves the Phase 02 query plan
    (per payment method and direction) works against the live interface."""

    from app.domain.ingestion import CycleOutcome, SnapshotStatus, plan_queries
    from app.services.ingestion.repository import RetentionPolicy
    from app.services.ingestion.service import IngestionConfig, IngestionService
    from app.services.provider_registry import ProviderRegistry

    methods = ("MTNMobileMoney", "airtelmoney", "BANK")
    live = BinanceP2PProvider(
        pairs=(PAIR,), base_url="https://www.binance.com", timeout_seconds=15, max_age_seconds=60
    )
    service = IngestionService(
        config=IngestionConfig(
            enabled=False,  # run one cycle by hand; never start the background loop
            interval_seconds=60,
            payment_method_ids=methods,
            ads_per_query=20,
            request_spacing_seconds=2.0,
            max_backoff_seconds=900,
            flush_interval_seconds=0,
            stale_after_seconds=180,
            failure_threshold=3,
            retention=RetentionPolicy(
                advertisement_days=7, market_summary_days=90, health_check_days=30, alert_days=90
            ),
        ),
        registry=ProviderRegistry({"binance": live}, "binance", health_ttl_seconds=60),
        repository=None,
        queries=plan_queries((PAIR,), methods),
        pseudonym_key=b"live-test-key-not-stored-anywhere-0000",
    )
    try:
        report = await service.run_cycle()
    finally:
        await live.aclose()
    assert report.rate_limited is False, report
    assert report.outcome is not CycleOutcome.FAILED, report
    ok = [s.last_ok for s in service.latest() if s.last_ok is not None]
    assert ok, "no slice returned data"
    for record in ok:
        assert record.status is SnapshotStatus.OK
        assert record.data_mode is DataMode.LIVE
        for ad in record.advertisements:
            assert record.query.payment_method_id in ad.payment_method_ids
