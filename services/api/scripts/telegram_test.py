"""Send ONE test message to the configured Telegram chat and print a sanitized result.

Manual use only (never in CI). It reads TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID from the same
settings as the API (``services/api/.env`` and environment variables). It needs
TELEGRAM_ALERTS_ENABLED=true. It prints our result code and Telegram's message id, never the
token, the chat id or Telegram's free-text error description.

Usage (from services/api)::

    uv run python -m scripts.telegram_test
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

import httpx

from app.core.config import CURRENT_PHASE, get_settings
from app.services.notifications.channel import DeliveryError, TelegramChannel

TEXT = (
    "Wilsoft Quant test message ({phase}).\n"
    "Alert delivery works. Information only: nothing is traded automatically.\n"
    "Sent {at}"
)


async def run() -> dict[str, object]:
    settings = get_settings()
    token, chat = settings.telegram_bot_token, settings.telegram_chat_id
    if not settings.telegram_alerts_enabled or token is None or not chat:
        return {"result": "NOT_CONFIGURED", "sent": False}
    async with httpx.AsyncClient(follow_redirects=False) as client:
        channel = TelegramChannel(
            token=token,
            chat_id=chat,
            client=client,
            timeout_seconds=settings.telegram_request_timeout_seconds,
        )
        at = datetime.now(UTC)
        text = TEXT.format(phase=CURRENT_PHASE, at=at.isoformat(timespec="seconds"))
        try:
            result = await channel.send(text)
        except DeliveryError as exc:
            return {"result": exc.code, "http_status": exc.http_status, "sent": False}
    return {"result": "SENT", "message_id": result.message_id, "sent": True, "at": at.isoformat()}


def main() -> None:
    print(json.dumps(asyncio.run(run()), indent=2))


if __name__ == "__main__":
    main()
