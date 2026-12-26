"""Signed HTTP client for the merchant ad endpoints (Phase 09, ADR 0022, AGENTS.md §3).

The **only** module that may send a signed non-GET request. It is closed by construction:

* reads go to ``READ_PATHS`` only, each with its documented method;
* writes go to ``WRITE_PATHS`` only (two paths), and only when the client was built with
  ``allow_writes=True``. :func:`writes_allowed` is the single place that decides it, and it
  requires :data:`LIVE_SEND_GATES_MET`, which stays ``False`` until every live-send gate of
  ADR 0022 §9 is recorded as met and a reviewed change flips it;
* redirects are never followed, the key goes only to the allow-listed SAPI host (``Settings``),
  and no query string, body, signature or key is ever logged.

Signing as documented in the P2P Skill (``references/authentication.md``): every parameter plus
``timestamp`` (and ``recvWindow``) in the query string, in insertion order (never sorted),
percent-encoded per RFC 3986; HMAC-SHA256 of that exact encoded string, hex, appended as
``signature``; the key in ``X-MBX-APIKEY``. Business fields of the write endpoints go in a JSON
body. Whether Binance includes that body in the signature is **UNKNOWN** (the Skill only signs
the query); the live read check (ADR 0022 §9 gate 4) settles it before any write.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any, Final
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.providers.errors import (
    ProviderError,
    ProviderRateLimitedError,
    ProviderResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)

logger = logging.getLogger("app.providers.binance_merchant")

PROVIDER_ID: Final = "binance"
USER_AGENT: Final = "WilsoftQuant/0.6 (operator-confirmed merchant ad actions)"

#: **False until every live-send gate of ADR 0022 §9 is met.** Changing it needs a reviewed
#: change, separate operator approval and an updated ADR; a safety test pins it.
LIVE_SEND_GATES_MET: Final = False

# Reads (developer docs for apiRestrictions; P2P Skill agent-sapi-api.md for the ads).
PATH_API_RESTRICTIONS: Final = "/sapi/v1/account/apiRestrictions"
PATH_ADS_LIST: Final = "/sapi/v1/c2c/agent/ads/listWithPagination"
PATH_AD_DETAIL: Final = "/sapi/v1/c2c/agent/ads/getDetailByNo"
# Writes: the only two the system can ever send.
PATH_ADS_UPDATE: Final = "/sapi/v1/c2c/agent/ads/update"
PATH_ADS_UPDATE_STATUS: Final = "/sapi/v1/c2c/agent/ads/updateStatus"

READ_PATHS: Final[Mapping[str, str]] = {
    PATH_API_RESTRICTIONS: "GET",
    PATH_ADS_LIST: "POST",
    PATH_AD_DETAIL: "POST",
}
WRITE_PATHS: Final = frozenset({PATH_ADS_UPDATE, PATH_ADS_UPDATE_STATUS})

#: Binance codes that mean the key, its IP restriction, the signature or the clock was refused.
_KEY_REJECTED: Final = frozenset({-1021, -1022, -2014, -2015})


class MerchantKeyRejectedError(ProviderError):
    code = "MERCHANT_KEY_REJECTED"
    http_status = 502
    public_message_template = "Binance rejected the merchant key, its IP restriction or signature."


class WritesDisabledError(RuntimeError):
    """A write was attempted on a client built without write permission. Nothing was sent."""


def writes_allowed(*, acknowledged: bool, dry_run: bool) -> bool:
    """Whether a real write may leave the process. False while any live-send gate is open."""

    return LIVE_SEND_GATES_MET and acknowledged and not dry_run


def encode_query(params: Mapping[str, str | int]) -> str:
    """RFC 3986 percent-encoding, insertion order kept (the Skill: "DO NOT sort")."""

    return "&".join(
        f"{quote(str(k), safe='-_.~')}={quote(str(v), safe='-_.~')}" for k, v in params.items()
    )


def sign(query: str, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), query.encode("utf-8"), hashlib.sha256).hexdigest()


def dump_json(value: Any) -> str:
    """JSON with ``Decimal`` written as an exact number literal (never through a float)."""

    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("non-finite decimal")
        return format(value, "f")
    if isinstance(value, bool) or value is None or isinstance(value, (int, str)):
        return json.dumps(value)
    if isinstance(value, Mapping):
        items = ",".join(f"{json.dumps(str(k))}:{dump_json(v)}" for k, v in value.items())
        return "{" + items + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(dump_json(v) for v in value) + "]"
    raise TypeError(f"cannot encode {type(value).__name__}")


class WriteOutcome(StrEnum):
    #: Binance answered 200 with a parseable body (the caller interprets it).
    ANSWERED = "ANSWERED"
    #: Binance refused it (4xx, rate limit, WAF): not executed.
    REFUSED = "REFUSED"
    #: The request may or may not have been executed (timeout after sending, 5xx, bad body).
    UNKNOWN = "UNKNOWN"
    #: The request never left the host (connection could not be opened).
    NOT_SENT = "NOT_SENT"


@dataclass(frozen=True, slots=True)
class WriteReply:
    outcome: WriteOutcome
    http_status: int | None
    code: str | None
    body: Any


def _body_code(content: bytes) -> tuple[Any, str | None]:
    try:
        body = json.loads(content, parse_float=Decimal)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None, None
    code = body.get("code") if isinstance(body, dict) else None
    return body, None if code is None else str(code)


class MerchantSignedClient:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: SecretStr,
        api_secret: SecretStr,
        timeout_seconds: float,
        recv_window_ms: int,
        allow_writes: bool,
        transport: httpx.AsyncBaseTransport | None = None,
        clock_ms: Callable[[], int] | None = None,
    ) -> None:
        self._secret = api_secret
        self._recv_window_ms = recv_window_ms
        self._allow_writes = allow_writes
        self._clock_ms = clock_ms or (lambda: time.time_ns() // 1_000_000)
        self._client = httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(timeout_seconds),
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json",
                "X-MBX-APIKEY": api_key.get_secret_value(),
            },
            follow_redirects=False,
            transport=transport,
        )

    @property
    def allows_writes(self) -> bool:
        return self._allow_writes

    async def aclose(self) -> None:
        await self._client.aclose()

    def signed_query(self, params: Mapping[str, str | int]) -> str:
        query = encode_query(
            {**params, "recvWindow": self._recv_window_ms, "timestamp": self._clock_ms()}
        )
        return f"{query}&signature={sign(query, self._secret.get_secret_value())}"

    def _build(
        self, method: str, path: str, params: Mapping[str, str | int], body: Any
    ) -> httpx.Request:
        content = None if body is None else dump_json(body).encode("utf-8")
        headers = {} if content is None else {"Content-Type": "application/json"}
        return self._client.build_request(
            method, f"{path}?{self.signed_query(params)}", content=content, headers=headers
        )

    async def read(
        self, path: str, params: Mapping[str, str | int] | None = None, body: Any = None
    ) -> Any:
        """A signed read of one allow-listed path; the parsed JSON body."""

        method = READ_PATHS.get(path)
        if method is None:
            raise ValueError(f"{path} is not an allow-listed merchant read")
        request = self._build(method, path, params or {}, body)
        try:
            response = await self._client.send(request)
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError(PROVIDER_ID, f"timeout calling {path}") from exc
        except httpx.TransportError as exc:
            raise ProviderUnavailableError(
                PROVIDER_ID, f"transport error calling {path}: {type(exc).__name__}"
            ) from exc
        status = response.status_code
        if status in (418, 429):
            raise ProviderRateLimitedError(PROVIDER_ID, f"HTTP {status} from {path}")
        if status == 403:
            raise ProviderUnavailableError(PROVIDER_ID, f"HTTP 403 (WAF) from {path}")
        if status >= 500:
            raise ProviderUnavailableError(PROVIDER_ID, f"HTTP {status} from {path}")
        parsed, code = _body_code(response.content)
        if status != 200:
            logger.warning("merchant read refused", extra={"path": path, "status": status})
            if status == 401 or (
                code is not None and code.lstrip("-").isdigit() and int(code) in _KEY_REJECTED
            ):
                raise MerchantKeyRejectedError(PROVIDER_ID, f"HTTP {status} code {code}")
            raise ProviderResponseError(PROVIDER_ID, f"HTTP {status} code {code} from {path}")
        if parsed is None:
            raise ProviderResponseError(PROVIDER_ID, f"non-JSON body from {path}")
        return parsed

    async def write(self, path: str, body: Mapping[str, Any]) -> WriteReply:
        """One signed POST to an allow-listed write path. Never retried, never raised past.

        Every failure is classified, so the caller always knows whether the write may have
        been executed (``UNKNOWN``) or certainly was not (``REFUSED``, ``NOT_SENT``).
        """

        if path not in WRITE_PATHS:
            raise ValueError(f"{path} is not an allow-listed merchant write")
        if not self._allow_writes:
            raise WritesDisabledError("this client may not send writes (dry run or gates open)")
        request = self._build("POST", path, {}, dict(body))
        try:
            response = await self._client.send(request)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            logger.warning("merchant write not sent", extra={"path": path})
            return WriteReply(WriteOutcome.NOT_SENT, None, None, None)
        except httpx.HTTPError as exc:
            logger.error(
                "merchant write outcome unknown", extra={"path": path, "error": type(exc).__name__}
            )
            return WriteReply(WriteOutcome.UNKNOWN, None, None, None)
        status = response.status_code
        parsed, code = _body_code(response.content)
        if status >= 500:
            return WriteReply(WriteOutcome.UNKNOWN, status, code, None)
        if status != 200:
            logger.warning(
                "merchant write refused", extra={"path": path, "status": status, "code": code}
            )
            return WriteReply(WriteOutcome.REFUSED, status, code, None)
        if not isinstance(parsed, dict):
            return WriteReply(WriteOutcome.UNKNOWN, status, code, None)
        return WriteReply(WriteOutcome.ANSWERED, status, code, parsed)
