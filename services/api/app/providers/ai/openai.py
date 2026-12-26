"""OpenAI adapter: ``POST https://api.openai.com/v1/responses`` (docs/api/OPENAI_RESPONSES_API.md).

Cloud: used only when ``AI_PROVIDER=openai`` is set. Every request sets ``store: false`` (the
Responses API stores responses by default), sends no tools and no temperature (some models only
accept the default), and goes to the one allow-listed host. Redirects are not followed.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any, Final

import httpx
from pydantic import SecretStr

from app.providers.ai.base import (
    ModelError,
    ModelErrorCode,
    ModelReply,
    ModelRequest,
    TextModel,
)

OPENAI_HOST: Final = "api.openai.com"
RESPONSES_URL: Final = f"https://{OPENAI_HOST}/v1/responses"


def _error(response: httpx.Response) -> ModelError:
    status = response.status_code
    if status in {401, 403}:
        return ModelError(ModelErrorCode.AUTHENTICATION, "not authorised", http_status=status)
    if status == 404:
        return ModelError(ModelErrorCode.MODEL_NOT_FOUND, "not found", http_status=status)
    if status == 429:
        return ModelError(
            ModelErrorCode.RATE_LIMITED, "rate, spend or quota limit", http_status=status
        )
    if status >= 500:
        return ModelError(ModelErrorCode.UNAVAILABLE, f"server error {status}", http_status=status)
    return ModelError(ModelErrorCode.REJECTED, f"request rejected ({status})", http_status=status)


def _count(usage: Any, name: str) -> int | None:
    if not isinstance(usage, dict):
        return None
    value = usage.get(name)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def output_text(body: dict[str, Any]) -> str | None:
    """Join the ``output_text`` parts of the assistant messages in ``output``."""

    output = body.get("output")
    if not isinstance(output, list):
        return None
    parts: list[str] = []
    for item in output:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        content = item.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if isinstance(part, dict) and part.get("type") == "output_text":
                text = part.get("text")
                if isinstance(text, str):
                    parts.append(text)
    return "".join(parts) if parts else None


class OpenAIModel(TextModel):
    provider = "openai"
    local = False
    destination = OPENAI_HOST

    def __init__(
        self,
        *,
        api_key: SecretStr,
        model: str,
        client: httpx.AsyncClient,
        timeout_seconds: float,
    ) -> None:
        self.model = model
        self._key = api_key
        self._client = client
        self._timeout = timeout_seconds

    def payload(self, request: ModelRequest) -> dict[str, Any]:
        return {
            "model": self.model,
            "instructions": request.instructions,
            "input": request.prompt,
            "max_output_tokens": request.max_output_tokens,
            "store": False,
        }

    async def complete(self, request: ModelRequest) -> ModelReply:
        headers = {"Authorization": f"Bearer {self._key.get_secret_value()}"}
        try:
            response = await self._client.post(
                RESPONSES_URL, json=self.payload(request), headers=headers, timeout=self._timeout
            )
        except httpx.TimeoutException as exc:
            raise ModelError(ModelErrorCode.TIMEOUT, "request timed out") from exc
        except httpx.HTTPError as exc:
            raise ModelError(ModelErrorCode.UNAVAILABLE, type(exc).__name__) from exc
        if response.status_code != 200:
            raise _error(response)
        try:
            body = json.loads(response.content, parse_float=Decimal)
        except ValueError as exc:
            raise ModelError(ModelErrorCode.INVALID_RESPONSE, "response is not JSON") from exc
        if not isinstance(body, dict):
            raise ModelError(ModelErrorCode.INVALID_RESPONSE, "response is not an object")
        status = body.get("status")
        if status == "incomplete":
            raise ModelError(ModelErrorCode.INCOMPLETE, "the response is incomplete")
        if status != "completed":
            raise ModelError(ModelErrorCode.INVALID_RESPONSE, "the response did not complete")
        text = output_text(body)
        if text is None:
            raise ModelError(ModelErrorCode.INVALID_RESPONSE, "no output text")
        usage = body.get("usage")
        reported = body.get("model")
        return ModelReply(
            text=text,
            input_tokens=_count(usage, "input_tokens"),
            output_tokens=_count(usage, "output_tokens"),
            model=reported if isinstance(reported, str) and reported else self.model,
        )
