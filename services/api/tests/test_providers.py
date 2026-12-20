"""Provider contract, mock determinism, Binance normalization and failure handling.

Binance tests use recorded, sanitized responses (tests/fixtures/binance) served through
``httpx.MockTransport``. They prove parsing behaviour only; they are NOT evidence of live
API availability (see tests/test_live_binance.py and docs/api/BINANCE_P2P_FEASIBILITY.md).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest

from app.domain.market import AdvertisementQuery, LimitUnit, TradeDirection, TradingPair
from app.domain.provider import (
    CapabilityStatus,
    DataFreshness,
    DataMode,
    FreshnessState,
    HealthStatus,
)
from app.providers.binance.provider import BinanceP2PProvider, binance_trade_type
from app.providers.errors import (
    CapabilityNotSupportedError,
    MarketNotSupportedError,
    ProviderRateLimitedError,
    ProviderResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from app.providers.mock import MockMarketDataProvider
from tests.conftest import fixture_bytes

PAIR = TradingPair(asset="USDT", fiat="UGX")
FIXED_NOW = datetime(2026, 12, 20, 10, 10, tzinfo=UTC)
pytestmark = pytest.mark.anyio


def binance(handler: Callable[[httpx.Request], httpx.Response]) -> BinanceP2PProvider:
    return BinanceP2PProvider(
        pairs=(PAIR,),
        base_url="https://www.binance.com",
        timeout_seconds=2,
        max_age_seconds=60,
        transport=httpx.MockTransport(handler),
        clock=lambda: FIXED_NOW,
    )


def fixture_router(requests: list[httpx.Request] | None = None) -> Callable[..., httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(request)
        path = request.url.path
        if path.endswith("/trade-methods"):
            return httpx.Response(200, content=fixture_bytes("binance/trade_methods_ugx.json"))
        if path.endswith("/ad-list"):
            side = request.url.params["tradeType"].lower()
            return httpx.Response(200, content=fixture_bytes(f"binance/ad_list_ugx_{side}.json"))
        return httpx.Response(404)

    return handler


# --- trade direction semantics --------------------------------------------------------------


def test_trade_direction_semantics() -> None:
    buy = TradeDirection.USER_BUYS_ASSET
    sell = TradeDirection.USER_SELLS_ASSET
    assert (buy.advertiser_side, buy.best_price_is_lowest) == ("SELL", True)
    assert (sell.advertiser_side, sell.best_price_is_lowest) == ("BUY", False)
    # Binance tradeType is the user's (taker's) side, verified live 2026-12-20.
    assert binance_trade_type(buy) == "BUY"
    assert binance_trade_type(sell) == "SELL"


async def test_recorded_binance_ordering_matches_direction_semantics() -> None:
    provider = binance(fixture_router())
    buy = await provider.get_advertisements(
        AdvertisementQuery(pair=PAIR, direction=TradeDirection.USER_BUYS_ASSET, limit=5)
    )
    sell = await provider.get_advertisements(
        AdvertisementQuery(pair=PAIR, direction=TradeDirection.USER_SELLS_ASSET, limit=5)
    )
    buy_prices = [ad.price for ad in buy.advertisements]
    sell_prices = [ad.price for ad in sell.advertisements]
    assert buy_prices == sorted(buy_prices)  # cheapest first when the user buys
    assert sell_prices == sorted(sell_prices, reverse=True)  # highest first when selling


# --- mock provider --------------------------------------------------------------------------


async def test_mock_provider_is_deterministic_and_labelled() -> None:
    provider = MockMarketDataProvider((PAIR,), clock=lambda: FIXED_NOW)
    query = AdvertisementQuery(pair=PAIR, direction=TradeDirection.USER_BUYS_ASSET)
    first = await provider.get_advertisements(query)
    second = await provider.get_advertisements(query)
    assert first == second
    assert first.freshness.state is FreshnessState.MOCK
    assert all(ad.data_mode is DataMode.MOCK for ad in first.advertisements)
    assert all(ad.merchant.nickname.startswith("SIMULATED-") for ad in first.advertisements)
    assert all(ad.advertisement_id.startswith("SIM-") for ad in first.advertisements)
    prices = [ad.price for ad in first.advertisements]
    assert prices == sorted(prices)


async def test_mock_provider_sell_side_filter_and_limit() -> None:
    provider = MockMarketDataProvider((PAIR,), clock=lambda: FIXED_NOW)
    page = await provider.get_advertisements(
        AdvertisementQuery(
            pair=PAIR,
            direction=TradeDirection.USER_SELLS_ASSET,
            payment_method_id="MTNMobileMoney",
            limit=2,
        )
    )
    assert len(page.advertisements) == 2
    assert all("MTNMobileMoney" in ad.payment_method_ids for ad in page.advertisements)
    prices = [ad.price for ad in page.advertisements]
    assert prices == sorted(prices, reverse=True)


async def test_mock_provider_rejects_unknown_pair() -> None:
    provider = MockMarketDataProvider((PAIR,))
    with pytest.raises(MarketNotSupportedError):
        await provider.list_payment_methods(TradingPair(asset="USDT", fiat="KES"))


async def test_mock_health_and_capabilities() -> None:
    provider = MockMarketDataProvider((PAIR,), clock=lambda: FIXED_NOW)
    health = await provider.check_health()
    assert (health.status, health.data_mode) == (HealthStatus.HEALTHY, DataMode.MOCK)
    assert {c.status for c in provider.capabilities()} == {CapabilityStatus.SIMULATED}


# --- binance normalization ------------------------------------------------------------------


async def test_binance_normalizes_recorded_ads_exactly() -> None:
    requests: list[httpx.Request] = []
    provider = binance(fixture_router(requests))
    page = await provider.get_advertisements(
        AdvertisementQuery(pair=PAIR, direction=TradeDirection.USER_BUYS_ASSET, limit=5)
    )
    first = page.advertisements[0]
    assert first.price == Decimal("4313.00")
    assert isinstance(first.price, Decimal)
    assert first.available_quantity == Decimal("156.54")
    assert first.limits.minimum == Decimal("4.63")
    assert first.limits.unit is LimitUnit.ASSET
    assert first.limits.unit_verified is False  # undocumented unit: never claimed as verified
    assert first.merchant.month_completion_ratio == Decimal("0.978")
    assert first.merchant.month_order_count == 698
    assert first.data_mode is DataMode.LIVE
    assert page.freshness == DataFreshness.live(FIXED_NOW, 60)
    assert page.truncated_by_provider is True

    params = requests[0].url.params
    assert dict(params) == {"fiat": "UGX", "asset": "USDT", "tradeType": "BUY", "limit": "5"}


async def test_binance_request_shape_payment_filter_and_limit_cap() -> None:
    requests: list[httpx.Request] = []
    provider = binance(fixture_router(requests))
    with pytest.raises(ProviderResponseError, match="payment filter"):
        # The recorded (unfiltered) SELL page contains non-MTN ads: a "filtered" response with
        # non-matching ads must be rejected, never passed through.
        await provider.get_advertisements(
            AdvertisementQuery(
                pair=PAIR,
                direction=TradeDirection.USER_SELLS_ASSET,
                payment_method_id="MTNMobileMoney",
                limit=20,
            )
        )
    params = requests[0].url.params
    assert params["tradeMethodIdentifiers"] == "MTNMobileMoney"  # plain string, not JSON array
    assert params["limit"] == "20"
    assert params["tradeType"] == "SELL"


async def test_binance_sends_no_credentials() -> None:
    requests: list[httpx.Request] = []
    provider = binance(fixture_router(requests))
    await provider.list_payment_methods(PAIR)
    headers = {k.lower() for k in requests[0].headers}
    assert "x-mbx-apikey" not in headers
    assert "authorization" not in headers
    assert "signature" not in str(requests[0].url)
    assert requests[0].method == "GET"


async def test_binance_payment_methods_include_ugandan_mobile_money() -> None:
    methods = await binance(fixture_router()).list_payment_methods(PAIR)
    ids = {m.identifier for m in methods}
    assert {"MTNMobileMoney", "airtelmoney", "BANK"} <= ids


def _respond(status: int, body: bytes | str = b"") -> Callable[[httpx.Request], httpx.Response]:
    content = body.encode() if isinstance(body, str) else body
    return lambda request: httpx.Response(status, content=content)


@pytest.mark.parametrize(
    ("handler", "error"),
    [
        (_respond(429), ProviderRateLimitedError),
        (_respond(418), ProviderRateLimitedError),
        (_respond(403), ProviderUnavailableError),
        (_respond(502), ProviderUnavailableError),
        (_respond(404), ProviderResponseError),
        (_respond(200, "<html>not json</html>"), ProviderResponseError),
        (_respond(200, '{"unexpected": true}'), ProviderResponseError),
        (
            _respond(200, '{"code":"000002","message":"illegal","success":false,"data":null}'),
            ProviderResponseError,
        ),
        (_respond(200, '{"code":"000000","success":true,"data":null}'), ProviderResponseError),
        (
            _respond(200, '{"code":"000000","success":true,"data":[{"identifier":""}]}'),
            ProviderResponseError,
        ),
    ],
)
async def test_binance_failures_raise_structured_errors(
    handler: Callable[[httpx.Request], httpx.Response], error: type[Exception]
) -> None:
    with pytest.raises(error):
        await binance(handler).list_payment_methods(PAIR)


async def test_binance_timeout() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    with pytest.raises(ProviderTimeoutError):
        await binance(handler).list_payment_methods(PAIR)


async def test_binance_connection_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(ProviderUnavailableError):
        await binance(handler).list_payment_methods(PAIR)


async def test_binance_rejects_ads_for_another_pair() -> None:
    payload = json.loads(fixture_bytes("binance/ad_list_ugx_buy.json"))
    payload["data"]["items"][0]["fiat"] = "KES"
    handler = _respond(200, json.dumps(payload))
    with pytest.raises(ProviderResponseError, match="expected USDT/UGX"):
        await binance(handler).get_advertisements(
            AdvertisementQuery(pair=PAIR, direction=TradeDirection.USER_BUYS_ASSET)
        )


async def test_binance_rejects_float_typed_financial_values() -> None:
    """A float reaching the domain model must become a structured error, not a crash."""

    from app.domain.market import OrderLimits

    with pytest.raises(ValueError, match="floats"):
        OrderLimits(minimum=1.5, maximum=Decimal(2), unit=LimitUnit.ASSET, unit_verified=True)  # type: ignore[arg-type]


async def test_binance_rejects_missing_price() -> None:
    payload = json.loads(fixture_bytes("binance/ad_list_ugx_buy.json"))
    del payload["data"]["items"][0]["price"]
    with pytest.raises(ProviderResponseError, match="schema mismatch"):
        await binance(_respond(200, json.dumps(payload))).get_advertisements(
            AdvertisementQuery(pair=PAIR, direction=TradeDirection.USER_BUYS_ASSET)
        )


async def test_binance_health_reports_failure_without_raising() -> None:
    health = await binance(_respond(503)).check_health()
    assert health.status is HealthStatus.UNAVAILABLE
    assert health.error_code == "PROVIDER_UNAVAILABLE"
    assert health.data_mode is DataMode.LIVE


async def test_binance_health_ok() -> None:
    health = await binance(fixture_router()).check_health()
    assert health.status is HealthStatus.HEALTHY


def test_binance_capabilities_are_classified_honestly() -> None:
    caps = {c.capability.value: c for c in BinanceP2PProvider.capabilities()}
    assert caps["ADVERTISEMENT_SEARCH"].status is CapabilityStatus.VERIFIED_LIVE
    assert caps["PERSONAL_TRADE_HISTORY"].status is CapabilityStatus.REQUIRES_AUTHENTICATION
    assert caps["ORDER_PLACEMENT"].status is CapabilityStatus.UNSUPPORTED
    assert caps["ADVERTISEMENT_MANAGEMENT"].implemented is False
    # Nothing unverified is implemented.
    for cap in caps.values():
        if cap.implemented:
            assert cap.status is CapabilityStatus.VERIFIED_LIVE


def test_require_capability() -> None:
    provider = binance(fixture_router())
    from app.domain.provider import Capability

    provider.require_capability(Capability.ADVERTISEMENT_SEARCH)
    with pytest.raises(CapabilityNotSupportedError):
        provider.require_capability(Capability.ORDER_PLACEMENT)


def test_freshness_becomes_stale() -> None:
    fresh = DataFreshness.live(FIXED_NOW, 60)
    assert fresh.evaluated_at(FIXED_NOW + timedelta(seconds=30)).state is FreshnessState.LIVE
    assert fresh.evaluated_at(FIXED_NOW + timedelta(seconds=61)).state is FreshnessState.STALE
    assert DataFreshness.mock(FIXED_NOW).evaluated_at().state is FreshnessState.MOCK
