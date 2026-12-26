"""Typed merchant ad operations on top of the closed signed client (Phase 09, ADR 0022).

Reads: the key's permissions, the operator's own ads, one ad. Writes, exactly three, each on one
ad: ``reprice_offline_ad`` (``ads/update``, a full body built by the domain from a fresh read with
``price`` as the only change), ``set_online`` and ``set_offline`` (``ads/updateStatus`` with one
``advNo``). There is no generic request method and no path for any other endpoint.

Responses are validated strictly. An ad whose ``tradeType`` is not the string ``BUY`` or ``SELL``
is refused: the Skill also describes integers, and that conflict is settled by the live read
check (docs/api/BINANCE_C2C_MERCHANT_ADS.md §5), not by guessing.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any, Final

from pydantic import ValidationError

from app.domain.ledger_sources import KeyPermissions
from app.domain.merchant_actions import (
    AdRead,
    AdvertiserSide,
    StatusCodes,
    body_changes,
)
from app.providers.binance_merchant.client import (
    PATH_AD_DETAIL,
    PATH_ADS_LIST,
    PATH_ADS_UPDATE,
    PATH_ADS_UPDATE_STATUS,
    PATH_API_RESTRICTIONS,
    PROVIDER_ID,
    MerchantSignedClient,
    WriteOutcome,
    WriteReply,
)
from app.providers.errors import ProviderResponseError

SUCCESS_CODE: Final = "000000"
PAGE_ROWS: Final = 20
MAX_PAGES: Final = 10


class WriteResult(StrEnum):
    #: Binance reported success.
    OK = "OK"
    #: Binance refused or reported failure: not executed.
    REJECTED = "REJECTED"
    #: It may or may not have been executed. Never resent automatically.
    UNKNOWN = "UNKNOWN"
    #: Never left the host.
    NOT_SENT = "NOT_SENT"


@dataclass(frozen=True, slots=True)
class WriteReport:
    result: WriteResult
    http_status: int | None
    code: str | None


def parse_ad(raw: Any) -> AdRead:
    """A Binance ad object → :class:`AdRead`. Raises ``ProviderResponseError`` when malformed."""

    if not isinstance(raw, dict):
        raise ProviderResponseError(PROVIDER_ID, "ad is not an object")
    try:
        side_text = raw["tradeType"]
        if side_text not in ("BUY", "SELL"):
            raise ValueError("tradeType is not BUY or SELL (encoding unverified)")
        methods = raw.get("tradeMethods") or []
        if not isinstance(methods, list):
            raise ValueError("tradeMethods is not a list")
        identifiers = tuple(
            str(m["identifier"]) for m in methods if isinstance(m, dict) and m.get("identifier")
        )
        status = raw.get("advStatus")
        if status is not None and (isinstance(status, bool) or not isinstance(status, int)):
            raise ValueError("advStatus is not an integer")
        price_type = raw["priceType"]
        if isinstance(price_type, bool) or not isinstance(price_type, int):
            raise ValueError("priceType is not an integer")
        price = raw["price"]
        if isinstance(price, float):
            raise ValueError("price arrived as a float")
        for name in ("advNo", "asset", "fiatUnit"):
            if not isinstance(raw[name], str) or not raw[name]:
                raise ValueError(f"{name} is missing or not a string")
        return AdRead(
            adv_no=str(raw["advNo"]),
            side=AdvertiserSide(side_text),
            asset=str(raw["asset"]),
            fiat=str(raw["fiatUnit"]),
            price_type=price_type,
            price=Decimal(str(price)),
            status_code=status,
            payment_methods=identifiers,
            raw=raw,
        )
    except (KeyError, ValueError, TypeError, ArithmeticError, ValidationError) as exc:
        raise ProviderResponseError(PROVIDER_ID, f"malformed ad: {type(exc).__name__}") from exc


def _envelope(raw: Any, what: str) -> Any:
    if not isinstance(raw, dict):
        raise ProviderResponseError(PROVIDER_ID, f"{what}: not an object")
    if str(raw.get("code")) != SUCCESS_CODE or raw.get("success") is not True:
        raise ProviderResponseError(PROVIDER_ID, f"{what} reported code={raw.get('code')}")
    return raw.get("data")


def _report(reply: WriteReply, interpret: Any) -> WriteReport:
    if reply.outcome is WriteOutcome.NOT_SENT:
        return WriteReport(WriteResult.NOT_SENT, None, None)
    if reply.outcome is WriteOutcome.REFUSED:
        return WriteReport(WriteResult.REJECTED, reply.http_status, reply.code)
    if reply.outcome is WriteOutcome.UNKNOWN:
        return WriteReport(WriteResult.UNKNOWN, reply.http_status, reply.code)
    result: WriteResult = interpret(reply.body)
    return WriteReport(result, reply.http_status, reply.code)


def _update_result(body: Mapping[str, Any]) -> WriteResult:
    """``CommonRet<Boolean>``: true if the update succeeded."""

    code, success, data = str(body.get("code")), body.get("success"), body.get("data")
    if code == SUCCESS_CODE and success is True and data is True:
        return WriteResult.OK
    if success is False or data is False:
        return WriteResult.REJECTED
    return WriteResult.UNKNOWN  # partial or unexpected body: may have been applied


def _status_result(adv_no: str) -> Any:
    def interpret(body: Mapping[str, Any]) -> WriteResult:
        if body.get("success") is False:
            return WriteResult.REJECTED
        data = body.get("data")
        if str(body.get("code")) != SUCCESS_CODE or not isinstance(data, dict):
            return WriteResult.UNKNOWN
        fails = data.get("failList")
        if not isinstance(fails, list):
            return WriteResult.UNKNOWN
        if any(isinstance(f, dict) and str(f.get("advNo")) == adv_no for f in fails):
            return WriteResult.REJECTED
        if data.get("status") is True and not fails:
            return WriteResult.OK
        return WriteResult.UNKNOWN

    return interpret


class MerchantAds:
    """The operator's own ads. Built only by the operator CLI (never by the API process)."""

    def __init__(self, client: MerchantSignedClient, *, spacing_seconds: float = 1.0) -> None:
        self._client = client
        self._spacing = spacing_seconds

    @property
    def sends_writes(self) -> bool:
        return self._client.allows_writes

    async def aclose(self) -> None:
        await self._client.aclose()

    # --- reads --------------------------------------------------------------------------
    async def key_permissions(self) -> KeyPermissions:
        raw = await self._client.read(PATH_API_RESTRICTIONS)
        if not isinstance(raw, dict):
            raise ProviderResponseError(PROVIDER_ID, "malformed apiRestrictions response")
        try:
            return KeyPermissions.from_response(raw)
        except (ValueError, ValidationError) as exc:
            raise ProviderResponseError(PROVIDER_ID, "malformed apiRestrictions response") from exc

    async def list_ads(self) -> list[AdRead]:
        ads: dict[str, AdRead] = {}
        for page in range(1, MAX_PAGES + 1):
            if page > 1:
                await asyncio.sleep(self._spacing)
            raw = await self._client.read(PATH_ADS_LIST, body={"page": page, "rows": PAGE_ROWS})
            data = _envelope(raw, "listWithPagination")
            if not isinstance(data, list):
                raise ProviderResponseError(PROVIDER_ID, "listWithPagination: data is not a list")
            for item in data:
                ad = parse_ad(item)
                ads[ad.adv_no] = ad
            if len(data) < PAGE_ROWS:
                break
        return sorted(ads.values(), key=lambda a: a.adv_no)

    async def ad_detail(self, adv_no: str) -> AdRead:
        raw = await self._client.read(PATH_AD_DETAIL, {"advNo": adv_no})
        ad = parse_ad(_envelope(raw, "getDetailByNo"))
        if ad.adv_no != adv_no:
            raise ProviderResponseError(PROVIDER_ID, "getDetailByNo returned another ad")
        return ad

    # --- the three writes -----------------------------------------------------------------
    async def reprice_offline_ad(self, ad: AdRead, body: Mapping[str, Any]) -> WriteReport:
        """Send a reprice body built from ``ad``. Refused unless ``price`` is its only change."""

        changes = body_changes(ad, body)
        if changes != {"price"}:
            raise ValueError(f"a reprice may change price only, not {sorted(changes)}")
        if "advStatus" in body:
            raise ValueError("a reprice never sends a status")
        reply = await self._client.write(PATH_ADS_UPDATE, body)
        return _report(reply, _update_result)

    async def set_online(self, adv_no: str, codes: StatusCodes) -> WriteReport:
        return await self._set_status(adv_no, codes.online)

    async def set_offline(self, adv_no: str, codes: StatusCodes) -> WriteReport:
        return await self._set_status(adv_no, codes.offline)

    async def _set_status(self, adv_no: str, code: int) -> WriteReport:
        reply = await self._client.write(
            PATH_ADS_UPDATE_STATUS, {"advNos": [adv_no], "advStatus": code}
        )
        return _report(reply, _status_result(adv_no))
