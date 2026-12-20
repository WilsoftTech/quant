"""HTTP client for the public (unauthenticated) Binance P2P Skill endpoints.

Only endpoints documented in the official Binance P2P Skill are called. No credentials are
sent, no signing is performed, and no write endpoints exist in this client.
"""

from __future__ import annotations

import json
import logging
from decimal import Decimal
from typing import Final, TypeVar

import httpx
from pydantic import TypeAdapter, ValidationError

from app.providers.binance.schemas import BinanceEnvelope
from app.providers.errors import (
    ProviderRateLimitedError,
    ProviderResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)

logger = logging.getLogger("app.providers.binance")

PROVIDER_ID: Final = "binance"
USER_AGENT: Final = "WilsoftQuant/0.1 (read-only market data)"

# Documented in Binance P2P Skill v1.1.0, "Public Queries (MGS C2C Agent API — No Auth)".
PATH_TRADE_METHODS: Final = "/bapi/c2c/v1/public/c2c/agent/trade-methods"
PATH_QUOTE_PRICE: Final = "/bapi/c2c/v1/public/c2c/agent/quote-price"
PATH_AD_LIST: Final = "/bapi/c2c/v1/public/c2c/agent/ad-list"

SUCCESS_CODE: Final = "000000"

T = TypeVar("T")


class BinancePublicP2PClient:
    def __init__(
        self,
        base_url: str,
        timeout_seconds: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(timeout_seconds),
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            follow_redirects=False,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def get(self, path: str, params: dict[str, str | int], data_type: TypeAdapter[T]) -> T:
        """GET ``path`` and return the validated ``data`` payload of the envelope."""

        try:
            response = await self._client.get(path, params=params)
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
            # Binance documents 403 as a WAF rejection; could also be geographic blocking.
            raise ProviderUnavailableError(PROVIDER_ID, f"HTTP 403 (blocked) from {path}")
        if status >= 500:
            raise ProviderUnavailableError(PROVIDER_ID, f"HTTP {status} from {path}")
        if status != 200:
            raise ProviderResponseError(PROVIDER_ID, f"unexpected HTTP {status} from {path}")

        try:
            # parse_float=Decimal: prices must never pass through binary floating point.
            raw = json.loads(response.content, parse_float=Decimal)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ProviderResponseError(PROVIDER_ID, f"non-JSON body from {path}") from exc

        try:
            envelope = BinanceEnvelope.model_validate(raw)
        except ValidationError as exc:
            raise ProviderResponseError(PROVIDER_ID, f"malformed envelope from {path}") from exc
        if not envelope.success or envelope.code != SUCCESS_CODE:
            raise ProviderResponseError(
                PROVIDER_ID, f"provider reported failure code={envelope.code} for {path}"
            )
        if envelope.data is None:
            raise ProviderResponseError(PROVIDER_ID, f"empty data from {path}")
        try:
            return data_type.validate_python(envelope.data)
        except ValidationError as exc:
            raise ProviderResponseError(
                PROVIDER_ID, f"schema mismatch from {path}: {exc.error_count()} error(s)"
            ) from exc
