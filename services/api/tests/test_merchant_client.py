"""Phase 09: the closed merchant client and provider, against mocked HTTP only."""

from __future__ import annotations

import json
from collections.abc import Callable
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest
from pydantic import SecretStr

from app.domain.merchant_actions import build_reprice_body
from app.providers.binance_merchant import client as merchant_client
from app.providers.binance_merchant.client import (
    MerchantKeyRejectedError,
    MerchantSignedClient,
    WriteOutcome,
    WritesDisabledError,
    dump_json,
    encode_query,
    sign,
    writes_allowed,
)
from app.providers.binance_merchant.provider import MerchantAds, WriteResult, parse_ad
from app.providers.errors import ProviderResponseError, ProviderTimeoutError
from tests.merchant_helpers import ADV_NO, CODES, ad_raw

pytestmark = pytest.mark.anyio

SECRET = "mock-secret-not-real"
Handler = Callable[[httpx.Request], httpx.Response]


def make_client(handler: Handler, *, allow_writes: bool = True) -> MerchantSignedClient:
    return MerchantSignedClient(
        base_url="https://api.binance.com",
        api_key=SecretStr("mock-key-not-real"),
        api_secret=SecretStr(SECRET),
        timeout_seconds=5,
        recv_window_ms=5000,
        allow_writes=allow_writes,
        transport=httpx.MockTransport(handler),
        clock_ms=lambda: 1766739600000,
    )


def ok(data: Any) -> httpx.Response:
    return httpx.Response(
        200, json={"code": "000000", "message": None, "data": data, "success": True}
    )


def ad_json() -> dict[str, Any]:
    parsed: dict[str, Any] = json.loads(dump_json(ad_raw()))
    return parsed


def record(seen: list[httpx.Request], data: Any) -> Any:
    """A handler that keeps each request and answers each with a fresh ``ok(data)``."""

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return ok(data)

    return handle


# --- the gate ---------------------------------------------------------------------------------


def test_live_send_gates_are_closed() -> None:
    assert merchant_client.LIVE_SEND_GATES_MET is False
    for acknowledged in (False, True):
        for dry_run in (False, True):
            assert writes_allowed(acknowledged=acknowledged, dry_run=dry_run) is False


async def test_a_client_without_write_permission_never_sends() -> None:
    seen: list[httpx.Request] = []
    client = make_client(record(seen, True), allow_writes=False)
    with pytest.raises(WritesDisabledError):
        await client.write(merchant_client.PATH_ADS_UPDATE, {"advNo": ADV_NO})
    assert seen == []


async def test_paths_outside_the_allow_lists_are_refused_before_sending() -> None:
    seen: list[httpx.Request] = []
    client = make_client(record(seen, True))
    for path in (
        "/sapi/v1/c2c/agent/ads/post",
        "/sapi/v1/c2c/agent/complaint/cancel-complaint",
        "/sapi/v1/c2c/agent/complaint/submit-evidence",
        "/sapi/v1/capital/withdraw/apply",
        merchant_client.PATH_API_RESTRICTIONS,  # a read path is not a write path
    ):
        with pytest.raises(ValueError, match="allow-listed"):
            await client.write(path, {})
    with pytest.raises(ValueError, match="allow-listed"):
        await client.read(merchant_client.PATH_ADS_UPDATE)
    assert seen == []


# --- signing -------------------------------------------------------------------------------------


async def test_reads_are_signed_over_the_exact_encoded_query() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return ok(ad_json())

    ads = MerchantAds(make_client(handler))
    await ads.ad_detail(ADV_NO)
    request = seen[0]
    assert request.method == "POST"
    assert request.url.path == merchant_client.PATH_AD_DETAIL
    query = urlsplit(str(request.url)).query
    unsigned, _, signature = query.rpartition("&signature=")
    assert unsigned == f"advNo={ADV_NO}&recvWindow=5000&timestamp=1766739600000"  # order kept
    assert signature == sign(unsigned, SECRET)
    assert request.headers["X-MBX-APIKEY"] == "mock-key-not-real"


def test_query_encoding_is_rfc_3986() -> None:
    assert encode_query({"b": "a b", "a": "x/y~z"}) == "b=a%20b&a=x%2Fy~z"


def test_json_bodies_keep_decimals_exact() -> None:
    assert dump_json({"price": Decimal("3710.50"), "n": 1, "s": "x", "t": True}) == (
        '{"price":3710.50,"n":1,"s":"x","t":true}'
    )
    with pytest.raises(TypeError):
        dump_json({"price": 3710.5})


async def test_redirects_are_never_followed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://evil.example/"})

    client = make_client(handler)
    with pytest.raises(ProviderResponseError):
        await client.read(merchant_client.PATH_API_RESTRICTIONS)
    reply = await client.write(merchant_client.PATH_ADS_UPDATE_STATUS, {"advNos": [ADV_NO]})
    assert reply.outcome is WriteOutcome.REFUSED


# --- write outcome classification -----------------------------------------------------------------


def raising(exc: Exception) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        raise exc

    return handler


@pytest.mark.parametrize(
    ("handler", "expected"),
    [
        (raising(httpx.ConnectError("refused")), WriteOutcome.NOT_SENT),
        (raising(httpx.ConnectTimeout("slow")), WriteOutcome.NOT_SENT),
        (raising(httpx.ReadTimeout("slow")), WriteOutcome.UNKNOWN),
        (raising(httpx.RemoteProtocolError("cut")), WriteOutcome.UNKNOWN),
        (lambda r: httpx.Response(500), WriteOutcome.UNKNOWN),
        (lambda r: httpx.Response(503), WriteOutcome.UNKNOWN),
        (lambda r: httpx.Response(200, content=b"<html>"), WriteOutcome.UNKNOWN),
        (lambda r: httpx.Response(200, json=[1]), WriteOutcome.UNKNOWN),
        (lambda r: httpx.Response(400, json={"code": -9000}), WriteOutcome.REFUSED),
        (lambda r: httpx.Response(429), WriteOutcome.REFUSED),
        (lambda r: httpx.Response(403), WriteOutcome.REFUSED),
        (lambda r: ok(True), WriteOutcome.ANSWERED),
    ],
)
async def test_every_write_failure_is_classified(handler: Handler, expected: WriteOutcome) -> None:
    reply = await make_client(handler).write(merchant_client.PATH_ADS_UPDATE, {"advNo": ADV_NO})
    assert reply.outcome is expected


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"code": "000000", "success": True, "data": True}, WriteResult.OK),
        ({"code": "000000", "success": True, "data": False}, WriteResult.REJECTED),
        ({"code": "-9000", "success": False, "data": None}, WriteResult.REJECTED),
        ({"code": "000000", "success": True}, WriteResult.UNKNOWN),  # partial
        ({"code": "000000", "data": True}, WriteResult.UNKNOWN),  # partial
    ],
)
async def test_update_responses(body: dict[str, Any], expected: WriteResult) -> None:
    ads = MerchantAds(make_client(lambda r: httpx.Response(200, json=body)))
    read = parse_ad(ad_raw())
    report = await ads.reprice_offline_ad(read, build_reprice_body(read, Decimal("3710.00")))
    assert report.result is expected


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"status": True, "failList": []}, WriteResult.OK),
        (
            {"status": False, "failList": [{"advNo": ADV_NO, "errorCode": "x"}]},
            WriteResult.REJECTED,
        ),
        ({"status": True}, WriteResult.UNKNOWN),
        ({"status": False, "failList": []}, WriteResult.UNKNOWN),
        (None, WriteResult.UNKNOWN),
    ],
)
async def test_status_responses(data: Any, expected: WriteResult) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return ok(data)

    ads = MerchantAds(make_client(handler))
    report = await ads.set_offline(ADV_NO, CODES)
    assert report.result is expected
    assert json.loads(seen[0].content) == {"advNos": [ADV_NO], "advStatus": CODES.offline}


async def test_a_reprice_body_with_any_other_change_is_refused_before_sending() -> None:
    seen: list[httpx.Request] = []
    ads = MerchantAds(make_client(record(seen, True)))
    read = parse_ad(ad_raw())
    body = build_reprice_body(read, Decimal("3710.00"))
    for bad in ({**body, "remarks": "x"}, {**body, "advStatus": 1}, dict(read.raw)):
        with pytest.raises(ValueError):
            await ads.reprice_offline_ad(read, bad)
    assert seen == []


# --- reads ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"tradeType": 1},  # integer encoding: unverified, refused
        {"tradeType": "sell"},
        {"advStatus": "1"},
        {"priceType": True},
        {"advNo": None},
    ],
)
def test_malformed_or_unverified_ads_are_refused(change: dict[str, Any]) -> None:
    with pytest.raises(ProviderResponseError):
        parse_ad(ad_raw(**change))


def test_a_float_price_is_refused() -> None:
    with pytest.raises(ProviderResponseError):
        parse_ad(ad_raw(price=3700.0))


async def test_prices_arrive_as_exact_decimals() -> None:
    raw = (
        '{"code":"000000","success":true,"data":'
        + dump_json(ad_raw(price=Decimal("3700.10")))
        + "}"
    )
    ads = MerchantAds(make_client(lambda r: httpx.Response(200, content=raw.encode())))
    read = await ads.ad_detail(ADV_NO)
    assert read.price == Decimal("3700.10")
    assert isinstance(read.raw["price"], Decimal)


async def test_another_ad_in_the_response_is_refused() -> None:
    ads = MerchantAds(make_client(lambda r: ok({**ad_json(), "advNo": "999"})))
    with pytest.raises(ProviderResponseError, match="another ad"):
        await ads.ad_detail(ADV_NO)


async def test_read_errors_map_to_provider_errors() -> None:
    timeout = MerchantAds(make_client(raising(httpx.ReadTimeout("slow"))))
    with pytest.raises(ProviderTimeoutError):
        await timeout.ad_detail(ADV_NO)
    rejected = MerchantAds(make_client(lambda r: httpx.Response(401, json={"code": -2015})))
    with pytest.raises(MerchantKeyRejectedError):
        await rejected.key_permissions()
    failed = MerchantAds(
        make_client(lambda r: httpx.Response(200, json={"code": "1", "success": False}))
    )
    with pytest.raises(ProviderResponseError):
        await failed.ad_detail(ADV_NO)


async def test_listing_pages_until_a_short_page() -> None:
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        if body["page"] == 1:
            return ok([{**ad_json(), "advNo": str(i)} for i in range(20)])
        return ok([{**ad_json(), "advNo": "x1"}])

    ads = MerchantAds(make_client(handler), spacing_seconds=0)
    found = await ads.list_ads()
    assert len(found) == 21
    assert [c["page"] for c in calls] == [1, 2]
    assert all(dict(parse_qsl(urlsplit(str(u)).query)) for u in ["https://x/?a=1"])
