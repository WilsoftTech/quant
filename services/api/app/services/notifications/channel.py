"""Notification channels (Phase 05, docs/decisions/0015).

The first outbound write to a third party. It lives here, not in ``providers/``: providers are
read-only market-data sources, and their "no POST" rule stays intact.

``TelegramChannel`` sends one plain-text message to one configured chat with ``sendMessage``
(docs/api/TELEGRAM_BOT_API.md). The bot token is part of the request URL, so the URL is a
secret: no error, log line or exception chain here ever carries it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Final, Protocol

import httpx
from pydantic import SecretStr

TELEGRAM_API_HOST: Final = "api.telegram.org"
TELEGRAM_API_BASE: Final = f"https://{TELEGRAM_API_HOST}"


class DeliveryError(Exception):
    """A message was not delivered. ``code`` is ours, never Telegram's free text."""

    def __init__(
        self,
        code: str,
        *,
        retryable: bool,
        http_status: int | None = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.retryable = retryable
        self.http_status = http_status
        self.retry_after = retry_after


@dataclass(frozen=True, slots=True)
class SendResult:
    message_id: int | None


class NotificationChannel(Protocol):
    channel_id: str

    async def send(self, text: str, *, silent: bool = False) -> SendResult:
        """Deliver ``text`` or raise ``DeliveryError``."""
        ...


class TelegramChannel:
    channel_id = "telegram"

    def __init__(
        self,
        *,
        token: SecretStr,
        chat_id: str,
        client: httpx.AsyncClient,
        timeout_seconds: float,
    ) -> None:
        if not token.get_secret_value() or not chat_id:
            raise ValueError("Telegram needs a bot token and a chat id")
        self._token = token
        self._chat_id = chat_id
        self._client = client
        self._timeout = timeout_seconds

    def _url(self) -> str:
        return f"{TELEGRAM_API_BASE}/bot{self._token.get_secret_value()}/sendMessage"

    async def send(self, text: str, *, silent: bool = False) -> SendResult:
        body = {
            "chat_id": self._chat_id,
            "text": text,
            "link_preview_options": {"is_disabled": True},
            "disable_notification": silent,
        }
        try:
            response = await self._client.post(self._url(), json=body, timeout=self._timeout)
        except httpx.TimeoutException:
            # ``from None``: the original exception holds the request, and so the token.
            raise DeliveryError("TELEGRAM_TIMEOUT", retryable=True) from None
        except httpx.HTTPError:
            raise DeliveryError("TELEGRAM_NETWORK_ERROR", retryable=True) from None
        return _result(response)


def _result(response: httpx.Response) -> SendResult:
    status = response.status_code
    try:
        payload = json.loads(response.content)
    except ValueError:
        payload = None
    parameters = payload.get("parameters") if isinstance(payload, dict) else None
    parameters = parameters if isinstance(parameters, dict) else {}
    retry_after = parameters.get("retry_after")
    retry_after = retry_after if isinstance(retry_after, int) and retry_after >= 0 else None

    if status == 429 or retry_after is not None:
        raise DeliveryError(
            "TELEGRAM_RATE_LIMITED", retryable=True, http_status=status, retry_after=retry_after
        )
    if status >= 500:
        raise DeliveryError("TELEGRAM_UNAVAILABLE", retryable=True, http_status=status)
    if "migrate_to_chat_id" in parameters:
        raise DeliveryError("TELEGRAM_CHAT_MIGRATED", retryable=False, http_status=status)
    if status == 401:
        raise DeliveryError("TELEGRAM_UNAUTHORIZED", retryable=False, http_status=status)
    if status >= 400:
        raise DeliveryError("TELEGRAM_REJECTED", retryable=False, http_status=status)
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        raise DeliveryError("TELEGRAM_INVALID_RESPONSE", retryable=False, http_status=status)
    result = payload.get("result")
    message_id = result.get("message_id") if isinstance(result, dict) else None
    return SendResult(message_id=message_id if isinstance(message_id, int) else None)
