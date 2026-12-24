"""Phase 05 Telegram channel, secret handling and API (mocked transport; no real request).

The token below is fictitious and shaped like the example in Telegram's documentation.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable

import httpx
import pytest
from pydantic import SecretStr

from app.core.logging import REDACTED, RedactionFilter, redact_text
from app.services.notifications.channel import (
    TELEGRAM_API_HOST,
    DeliveryError,
    TelegramChannel,
)
from tests.conftest import client_for, make_settings

pytestmark = pytest.mark.anyio

TOKEN = "123456789:AAFakeTokenForTestsOnly_abcdefghijklmnop"
CHAT = "-1001234567890"

Handler = Callable[[httpx.Request], httpx.Response]


def _channel(handler: Handler) -> TelegramChannel:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return TelegramChannel(token=SecretStr(TOKEN), chat_id=CHAT, client=client, timeout_seconds=5)


def _ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"ok": True, "result": {"message_id": 42}})


async def test_send_message_request_shape() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _ok(request)

    result = await _channel(handler).send("Hello", silent=True)
    assert result.message_id == 42
    request = seen[0]
    assert request.method == "POST"
    assert request.url.host == TELEGRAM_API_HOST
    assert request.url.scheme == "https"
    assert request.url.path == f"/bot{TOKEN}/sendMessage"
    assert request.url.query == b""  # the text never travels in the URL
    assert json.loads(request.content) == {
        "chat_id": CHAT,
        "text": "Hello",
        "link_preview_options": {"is_disabled": True},
        "disable_notification": True,
    }


@pytest.mark.parametrize(
    ("status", "body", "code", "retryable", "retry_after"),
    [
        (429, {"ok": False, "parameters": {"retry_after": 9}}, "TELEGRAM_RATE_LIMITED", True, 9),
        (429, {"ok": False}, "TELEGRAM_RATE_LIMITED", True, None),
        (502, None, "TELEGRAM_UNAVAILABLE", True, None),
        (400, {"ok": False, "description": f"bad {TOKEN}"}, "TELEGRAM_REJECTED", False, None),
        (401, {"ok": False}, "TELEGRAM_UNAUTHORIZED", False, None),
        (
            400,
            {"ok": False, "parameters": {"migrate_to_chat_id": -100987}},
            "TELEGRAM_CHAT_MIGRATED",
            False,
            None,
        ),
        (200, {"ok": False}, "TELEGRAM_INVALID_RESPONSE", False, None),
        (200, None, "TELEGRAM_INVALID_RESPONSE", False, None),
    ],
)
async def test_error_classification(
    status: int, body: object, code: str, retryable: bool, retry_after: int | None
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if body is None:
            return httpx.Response(status, content=b"<html>not json</html>")
        return httpx.Response(status, json=body)

    with pytest.raises(DeliveryError) as raised:
        await _channel(handler).send("x")
    error = raised.value
    assert (error.code, error.retryable, error.retry_after) == (code, retryable, retry_after)
    assert TOKEN not in str(error)
    assert "description" not in vars(error)


@pytest.mark.parametrize(
    ("exception", "code"),
    [
        (httpx.ConnectTimeout("timed out"), "TELEGRAM_TIMEOUT"),
        (httpx.ConnectError("refused"), "TELEGRAM_NETWORK_ERROR"),
    ],
)
async def test_transport_errors_hide_the_request(exception: Exception, code: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise exception

    with pytest.raises(DeliveryError) as raised:
        await _channel(handler).send("x")
    assert raised.value.code == code
    assert raised.value.retryable
    # ``from None``: the httpx exception (which holds the URL, and so the token) is not chained.
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__


def test_channel_requires_credentials() -> None:
    client = httpx.AsyncClient()
    with pytest.raises(ValueError):
        TelegramChannel(token=SecretStr(""), chat_id=CHAT, client=client, timeout_seconds=5)
    with pytest.raises(ValueError):
        TelegramChannel(token=SecretStr(TOKEN), chat_id="", client=client, timeout_seconds=5)


# --- redaction -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        f"HTTP Request: POST https://api.telegram.org/bot{TOKEN}/sendMessage",
        f"token {TOKEN} leaked",
        f"{TOKEN}",
        f"url=https://api.telegram.org/bot{TOKEN}/getMe?x=1",
    ],
)
def test_redaction_removes_telegram_tokens(text: str) -> None:
    redacted = redact_text(text)
    assert TOKEN not in redacted
    assert TOKEN.split(":")[1] not in redacted
    assert REDACTED in redacted


def test_redaction_keeps_ordinary_text() -> None:
    for text in ("2026-12-24T10:00:00+03:00", "ratio 0.0123:1", "id 123456:short"):
        assert redact_text(text) == text


def test_log_records_never_carry_the_token(caplog: pytest.LogCaptureFixture) -> None:
    logger = logging.getLogger("app.test.telegram")
    logger.addFilter(RedactionFilter())
    try:
        with caplog.at_level(logging.INFO, logger="app.test.telegram"):
            logger.info(
                "sending to https://api.telegram.org/bot%s/sendMessage",
                TOKEN,
                extra={"url": f"https://api.telegram.org/bot{TOKEN}/x", "bot_token": TOKEN},
            )
    finally:
        logger.filters.clear()
    assert TOKEN not in caplog.text
    record = caplog.records[0]
    assert TOKEN not in str(vars(record))


# --- configuration and API -----------------------------------------------------------------


def test_enabling_alerts_requires_credentials_and_a_valid_chat_id() -> None:
    with pytest.raises(ValueError, match="TELEGRAM_BOT_TOKEN"):
        make_settings(telegram_alerts_enabled=True, telegram_chat_id=CHAT)
    with pytest.raises(ValueError, match="TELEGRAM_CHAT_ID"):
        make_settings(telegram_alerts_enabled=True, telegram_bot_token=TOKEN)
    with pytest.raises(ValueError, match="TELEGRAM_CHAT_ID must be"):
        make_settings(telegram_chat_id="not a chat")
    with pytest.raises(ValueError, match="go together"):
        make_settings(alert_quiet_hours_start="22:00")
    with pytest.raises(ValueError, match="payment-method"):
        make_settings(alert_rails="MTN Mobile")
    settings = make_settings(
        telegram_alerts_enabled=True,
        telegram_bot_token=TOKEN,
        telegram_chat_id="@wilsoft_alerts",
        alert_rails="MTNMobileMoney,airtelmoney",
        alert_quiet_hours_start="22:00",
        alert_quiet_hours_end="06:30",
    )
    assert settings.alert_rails == ["MTNMobileMoney", "airtelmoney"]
    assert str(settings.alert_quiet_hours_start) == "22:00:00"
    assert TOKEN not in repr(settings)


def test_status_and_deliveries_never_expose_the_token_or_chat_id() -> None:
    settings = make_settings(
        telegram_alerts_enabled=True,
        telegram_bot_token=TOKEN,
        telegram_chat_id=CHAT,
        alert_min_net_profit="5000",
        alert_quiet_hours_start="22:00",
        alert_quiet_hours_end="06:00",
    )
    transport = httpx.MockTransport(_ok)
    with client_for(settings, transport) as client:
        status = client.get("/api/v1/notifications/status")
        deliveries = client.get("/api/v1/notifications/deliveries")
        info = client.get("/api/v1/system/info")
    assert status.status_code == 200
    assert deliveries.status_code == 200
    data = status.json()["data"]
    assert data["enabled"]
    assert data["credentials_configured"]
    assert data["rules"]["min_net_profit"] == "5000"
    assert data["rules"]["trigger_state"] == "ACTIVE"
    assert data["rules"]["requires_verified_net_profit"] is True
    assert data["rules"]["quiet_hours_start"] == "22:00:00"
    assert data["limits"] == {
        "min_interval_seconds": 3.0,
        "max_per_minute": 20,
        "max_per_hour": 20,
        "max_attempts": 3,
        "opportunity_max_age_seconds": 300,
    }
    assert deliveries.json()["data"] == []
    for response in (status, deliveries, info):
        assert TOKEN not in response.text
        assert CHAT not in response.text
    integrations = {i["name"]: i["status"] for i in info.json()["data"]["integrations"]}
    assert integrations["telegram_alerts"] == "active"


def test_status_when_alerts_are_off(client: object) -> None:
    from fastapi.testclient import TestClient

    assert isinstance(client, TestClient)
    data = client.get("/api/v1/notifications/status").json()["data"]
    assert data["enabled"] is False
    assert data["credentials_configured"] is False
    response = client.get("/api/v1/notifications/deliveries", params={"status": "SENT"})
    assert response.status_code == 200
    assert response.json()["data"] == []
    assert client.get("/api/v1/notifications/deliveries?status=NOPE").status_code == 422
