"""Local Ollama adapter: ``POST /api/chat`` (docs/api/OLLAMA_API.md).

Only a loopback or private-network host is accepted (configuration validates it), and models
whose name ends in ``:cloud`` are refused: a local Ollama server forwards those to Ollama's cloud
service, so the prompt would leave the host. Operators should also set ``OLLAMA_NO_CLOUD=1`` on
the Ollama server itself.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any, Final
from urllib.parse import urlsplit

import httpx

from app.providers.ai.base import (
    ModelError,
    ModelErrorCode,
    ModelReply,
    ModelRequest,
    TextModel,
)

CHAT_PATH: Final = "/api/chat"


def is_cloud_model(name: str) -> bool:
    """Ollama cloud models are addressed as ``name:cloud`` or ``name:<size>-cloud``."""

    tag = name.rsplit(":", 1)[1] if ":" in name else ""
    return tag == "cloud" or tag.endswith("-cloud") or name.endswith("-cloud")


def _error(response: httpx.Response) -> ModelError:
    status = response.status_code
    if status == 404:
        return ModelError(ModelErrorCode.MODEL_NOT_FOUND, "model not found", http_status=status)
    if status == 429:
        return ModelError(ModelErrorCode.RATE_LIMITED, "rate limited", http_status=status)
    if status >= 500:
        return ModelError(ModelErrorCode.UNAVAILABLE, f"server error {status}", http_status=status)
    return ModelError(ModelErrorCode.REJECTED, f"request rejected ({status})", http_status=status)


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


class OllamaModel(TextModel):
    provider = "ollama"
    local = True

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        client: httpx.AsyncClient,
        timeout_seconds: float,
    ) -> None:
        if is_cloud_model(model):
            raise ValueError("Ollama cloud models send prompts off the host and are refused")
        self.model = model
        self.destination = urlsplit(base_url).netloc
        self._url = base_url.rstrip("/") + CHAT_PATH
        self._client = client
        self._timeout = timeout_seconds

    def payload(self, request: ModelRequest) -> dict[str, Any]:
        return {
            "model": self.model,
            "messages": [
                {"role": "system", "content": request.instructions},
                {"role": "user", "content": request.prompt},
            ],
            "stream": False,
            "options": {"temperature": 0, "seed": 1, "num_predict": request.max_output_tokens},
        }

    async def complete(self, request: ModelRequest) -> ModelReply:
        try:
            response = await self._client.post(
                self._url, json=self.payload(request), timeout=self._timeout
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
        message = body.get("message") if isinstance(body, dict) else None
        text = message.get("content") if isinstance(message, dict) else None
        if not isinstance(text, str) or body.get("done") is not True:
            raise ModelError(ModelErrorCode.INVALID_RESPONSE, "no completed message")
        if body.get("done_reason") == "length":
            raise ModelError(ModelErrorCode.INCOMPLETE, "stopped at the output token limit")
        reported = body.get("model")
        return ModelReply(
            text=text,
            input_tokens=_count(body.get("prompt_eval_count")),
            output_tokens=_count(body.get("eval_count")),
            model=reported if isinstance(reported, str) and reported else self.model,
        )
