"""Signed, read-only HTTP client for two documented Binance SAPI endpoints (Phase 07).

AGENTS.md §3 as amended by docs/decisions/0018: this module is the **only** place in the codebase
that signs a request, and it signs **GET** requests to exactly the two paths below. It has no other
HTTP method, sends the key only to an allow-listed Binance host (``Settings``), follows no redirect,
and never logs a query string, a signature or a key.

Signing, as documented for USER_DATA endpoints (developers.binance.com, Wallet "General Info"):
the query string, including ``timestamp`` (ms) and ``recvWindow``, is signed with HMAC-SHA256 under
the secret key; the hex digest is appended as ``signature``; the key goes in ``X-MBX-APIKEY``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from collections.abc import Callable
from decimal import Decimal
from typing import Any, Final
from urllib.parse import urlencode

import httpx
from pydantic import SecretStr

from app.providers.errors import (
    ProviderError,
    ProviderRateLimitedError,
    ProviderResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)

logger = logging.getLogger("app.providers.binance_account")

PROVIDER_ID: Final = "binance"
USER_AGENT: Final = "WilsoftQuant/0.4 (read-only account history)"

# Documented: "Get C2C Trade History (USER_DATA)", weight 1 (IP).
PATH_C2C_ORDER_HISTORY: Final = "/sapi/v1/c2c/orderMatch/listUserOrderHistory"
# Documented: "Get API Key Permission (USER_DATA)", weight 1 (IP).
PATH_API_RESTRICTIONS: Final = "/sapi/v1/account/apiRestrictions"

SIGNED_PATHS: Final = frozenset({PATH_C2C_ORDER_HISTORY, PATH_API_RESTRICTIONS})


class AccountKeyRejectedError(ProviderError):
    """Binance refused the key, its IP or its signature (-2014, -2015, -1022), or the clock."""

    code = "ACCOUNT_KEY_REJECTED"
    http_status = 502
    public_message_template = "Binance rejected the API key, its IP restriction or the signature."


def sign(query: str, secret: str) -> str:
    """HMAC-SHA256 of the query string under the secret key, as lower-case hex."""

    return hmac.new(secret.encode("utf-8"), query.encode("utf-8"), hashlib.sha256).hexdigest()


def _error_code(content: bytes) -> int | None:
    try:
        body = json.loads(content)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    code = body.get("code") if isinstance(body, dict) else None
    return code if isinstance(code, int) else None


class BinanceSignedClient:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: SecretStr,
        api_secret: SecretStr,
        timeout_seconds: float,
        recv_window_ms: int,
        transport: httpx.AsyncBaseTransport | None = None,
        clock_ms: Callable[[], int] | None = None,
    ) -> None:
        self._secret = api_secret
        self._recv_window_ms = recv_window_ms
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

    async def aclose(self) -> None:
        await self._client.aclose()

    def signed_query(self, params: dict[str, str | int]) -> str:
        query = urlencode(
            {**params, "timestamp": self._clock_ms(), "recvWindow": self._recv_window_ms}
        )
        return f"{query}&signature={sign(query, self._secret.get_secret_value())}"

    async def get(self, path: str, params: dict[str, str | int]) -> Any:
        """Signed GET of one of the two documented paths; the parsed JSON body."""

        if path not in SIGNED_PATHS:
            raise ValueError(f"{path} is not a documented read-only endpoint")
        url = f"{path}?{self.signed_query(params)}"
        try:
            response = await self._client.get(url)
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
        if status != 200:
            code = _error_code(response.content)
            logger.warning(
                "signed request refused", extra={"path": path, "status": status, "code": code}
            )
            if code in (-1021, -1022, -2014, -2015) or status == 401:
                raise AccountKeyRejectedError(PROVIDER_ID, f"HTTP {status} code {code} from {path}")
            raise ProviderResponseError(PROVIDER_ID, f"HTTP {status} code {code} from {path}")
        try:
            return json.loads(response.content, parse_float=Decimal)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ProviderResponseError(PROVIDER_ID, f"non-JSON body from {path}") from exc
