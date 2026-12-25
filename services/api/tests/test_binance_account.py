"""Phase 07: the signed, read-only Binance account-history client (mocked HTTP only).

Mocked responses follow the documented examples (docs/api/BINANCE_C2C_ORDER_HISTORY.md). They
are not evidence that the endpoints work with the operator's key: that needs a live check.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest
from pydantic import SecretStr

from app.core.logging import RedactionFilter
from app.domain.ledger_sources import C2COrder, KeyPermissions, OrderSide
from app.providers.account_history import AccountHistoryProvider
from app.providers.binance_account.client import (
    PATH_API_RESTRICTIONS,
    PATH_C2C_ORDER_HISTORY,
    AccountKeyRejectedError,
    BinanceSignedClient,
    sign,
)
from app.providers.binance_account.provider import (
    MAX_WINDOW,
    BinanceAccountHistory,
    HistoryRangeError,
    windows,
)
from app.providers.errors import ProviderRateLimitedError, ProviderResponseError
from app.services.ledger.sync import UnsafeKeyError, check_key
from tests.ledger_helpers import T0, raw_order
from tests.test_ledger_domain import READ_ONLY

pytestmark = pytest.mark.anyio
KEY = SecretStr("fictitious-api-key-" + "k" * 40)
SECRET = SecretStr("fictitious-secret-" + "s" * 40)
NOW = T0 + timedelta(days=1)


def client(handler: Callable[[httpx.Request], httpx.Response]) -> BinanceSignedClient:
    return BinanceSignedClient(
        base_url="https://api.binance.com",
        api_key=KEY,
        api_secret=SECRET,
        timeout_seconds=5,
        recv_window_ms=5000,
        transport=httpx.MockTransport(handler),
        clock_ms=lambda: 1_700_000_000_000,
    )


def test_signature_matches_the_documented_example() -> None:
    """The HMAC-SHA256 example of Binance's signed-endpoint documentation."""

    query = (
        "symbol=LTCBTC&side=BUY&type=LIMIT&timeInForce=GTC&quantity=1&price=0.1"
        "&recvWindow=5000&timestamp=1499827319559"
    )
    secret = "NhqPtmdSJYdKjVHjA7PZj4Mge3R5YNiP1e3UZjInClVN65XAbvqqM6A7H5fATj0j"
    assert sign(query, secret) == (
        "c8db56825ae71d6d79447849e617115f4a920fa2acdcab2b053c4b2838bd6b71"
    )


async def test_requests_are_signed_gets_with_the_key_header() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=READ_ONLY)

    c = client(handler)
    await BinanceAccountHistory(c).key_permissions()
    await c.aclose()
    request = seen[0]
    assert request.method == "GET"
    assert request.url.path == PATH_API_RESTRICTIONS
    assert request.headers["X-MBX-APIKEY"] == KEY.get_secret_value()
    query = urlsplit(str(request.url)).query
    unsigned, signature = query.rsplit("&signature=", 1)
    assert dict(parse_qsl(unsigned)) == {"timestamp": "1700000000000", "recvWindow": "5000"}
    assert signature == sign(unsigned, SECRET.get_secret_value())
    assert SECRET.get_secret_value() not in str(request.url)


async def test_only_the_two_documented_paths_can_be_signed() -> None:
    c = client(lambda request: httpx.Response(200, json={}))
    with pytest.raises(ValueError, match="not a documented"):
        await c.get("/sapi/v1/capital/withdraw/apply", {})
    await c.aclose()


def history(orders: list[dict[str, Any]], total: int) -> dict[str, Any]:
    return {"code": "000000", "message": "success", "data": orders, "total": total, "success": True}


async def test_order_history_pages_and_windows() -> None:
    calls: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == PATH_C2C_ORDER_HISTORY
        params = dict(parse_qsl(urlsplit(str(request.url)).query))
        calls.append(params)
        if params["page"] == "1":
            return httpx.Response(200, json=history([raw_order(str(i)) for i in range(100)], 101))
        return httpx.Response(200, json=history([raw_order("100", tradeType="SELL")], 101))

    provider = BinanceAccountHistory(client(handler), now=NOW, spacing_seconds=0)
    orders = await provider.order_history(T0 - timedelta(days=10), NOW)
    await provider.aclose()
    assert len(orders) == 101
    assert [c["page"] for c in calls] == ["1", "2"]
    assert all(c["rows"] == "100" for c in calls)
    assert isinstance(orders[0], C2COrder)
    assert orders[0].created_at == T0
    assert next(o for o in orders if o.order_number == "100").side is OrderSide.SELL
    # The counterparty's nickname is never kept.
    assert "Fictitious" not in json.dumps([o.model_dump(mode="json") for o in orders])


def test_ranges_are_split_into_documented_windows() -> None:
    parts = windows(NOW - timedelta(days=75), NOW, now=NOW)
    assert len(parts) == 3
    assert all(end - start <= MAX_WINDOW for start, end in parts)
    assert parts[0][0] == NOW - timedelta(days=75)
    assert parts[-1][1] == NOW
    with pytest.raises(HistoryRangeError, match="6 months"):
        windows(NOW - timedelta(days=181), NOW, now=NOW)
    with pytest.raises(HistoryRangeError, match="future"):
        windows(NOW, NOW + timedelta(days=1), now=NOW)


@pytest.mark.parametrize(
    ("status", "body", "error"),
    [
        (429, {}, ProviderRateLimitedError),
        (418, {}, ProviderRateLimitedError),
        (
            401,
            {"code": -2015, "msg": "Invalid API-key, IP, or permissions for action."},
            AccountKeyRejectedError,
        ),
        (
            400,
            {"code": -1021, "msg": "Timestamp for this request is outside of the recvWindow."},
            AccountKeyRejectedError,
        ),
        (
            400,
            {"code": -1022, "msg": "Signature for this request is not valid."},
            AccountKeyRejectedError,
        ),
        (400, {"code": -1100, "msg": "Illegal characters"}, ProviderResponseError),
        (200, {"code": "000001", "data": [], "total": 0, "success": False}, ProviderResponseError),
        (200, {"unexpected": True}, ProviderResponseError),
    ],
)
async def test_errors_are_mapped_and_never_substituted(
    status: int, body: dict[str, Any], error: type[Exception]
) -> None:
    provider = BinanceAccountHistory(
        client(lambda request: httpx.Response(status, json=body)), now=NOW, spacing_seconds=0
    )
    with pytest.raises(error):
        await provider.order_history(T0, NOW)
    await provider.aclose()


class _FakeHistory(AccountHistoryProvider):
    provider_id = "fake"

    def __init__(self, permissions: dict[str, Any]) -> None:
        self.permissions = permissions
        self.fetched = False

    async def key_permissions(self) -> KeyPermissions:
        return KeyPermissions.from_response(self.permissions)

    async def order_history(self, start: Any, end: Any) -> list[C2COrder]:
        self.fetched = True
        return []


async def test_an_unsafe_key_stops_before_any_order_is_fetched() -> None:
    provider = _FakeHistory({**READ_ONLY, "enableWithdrawals": True})
    with pytest.raises(UnsafeKeyError, match="enableWithdrawals"):
        await check_key(provider)
    assert not provider.fetched
    assert (await check_key(_FakeHistory(READ_ONLY))).problems() == ()


def test_signatures_and_keys_are_redacted_from_logs() -> None:
    record = logging.LogRecord(
        "httpx",
        logging.INFO,
        __file__,
        1,
        "HTTP Request: GET https://api.binance.com/sapi/v1/account/apiRestrictions?"
        'timestamp=1&recvWindow=5000&signature=abcdef0123 "HTTP/1.1 200 OK"',
        None,
        None,
    )
    record.__dict__["X-MBX-APIKEY"] = KEY.get_secret_value()
    RedactionFilter().filter(record)
    assert "abcdef0123" not in record.getMessage()
    assert record.__dict__["X-MBX-APIKEY"] != KEY.get_secret_value()
