"""Ollama and OpenAI adapters against recorded responses (no network)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.providers.ai.base import ModelError, ModelErrorCode, ModelRequest
from app.providers.ai.ollama import OllamaModel, is_cloud_model
from app.providers.ai.openai import RESPONSES_URL, OpenAIModel

pytestmark = pytest.mark.anyio

REQUEST = ModelRequest(instructions="rules", prompt="facts and task", max_output_tokens=300)


def transport(status: int, body: Any, seen: list[httpx.Request]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        content = body if isinstance(body, bytes) else json.dumps(body).encode()
        return httpx.Response(status, content=content)

    return httpx.MockTransport(handler)


OLLAMA_OK = {
    "model": "qwen2.5:7b",
    "created_at": "2026-12-26T09:00:00Z",
    "message": {"role": "assistant", "content": "Prices were steady [F2]."},
    "done": True,
    "done_reason": "stop",
    "prompt_eval_count": 812,
    "eval_count": 41,
}

OPENAI_OK = {
    "id": "resp_1",
    "object": "response",
    "status": "completed",
    "model": "gpt-6-luna",
    "output": [
        {"type": "reasoning", "summary": []},
        {
            "type": "message",
            "role": "assistant",
            "status": "completed",
            "content": [
                {"type": "output_text", "text": "Prices were steady ", "annotations": []},
                {"type": "output_text", "text": "[F2].", "annotations": []},
            ],
        },
    ],
    "usage": {"input_tokens": 900, "output_tokens": 55, "total_tokens": 955},
}


async def ollama(status: int, body: Any, seen: list[httpx.Request]) -> OllamaModel:
    client = httpx.AsyncClient(transport=transport(status, body, seen))
    return OllamaModel(
        base_url="http://localhost:11434", model="qwen2.5:7b", client=client, timeout_seconds=5
    )


async def openai(status: int, body: Any, seen: list[httpx.Request]) -> OpenAIModel:
    client = httpx.AsyncClient(transport=transport(status, body, seen))
    return OpenAIModel(
        api_key=SecretStr("sk-test-key"), model="gpt-6-luna", client=client, timeout_seconds=5
    )


async def test_ollama_chat_request_and_reply() -> None:
    seen: list[httpx.Request] = []
    model = await ollama(200, OLLAMA_OK, seen)
    reply = await model.complete(REQUEST)
    assert reply.text == "Prices were steady [F2]."
    assert (reply.input_tokens, reply.output_tokens, reply.model) == (812, 41, "qwen2.5:7b")
    sent = json.loads(seen[0].content)
    assert str(seen[0].url) == "http://localhost:11434/api/chat"
    assert seen[0].method == "POST"
    assert sent == {
        "model": "qwen2.5:7b",
        "messages": [
            {"role": "system", "content": "rules"},
            {"role": "user", "content": "facts and task"},
        ],
        "stream": False,
        "options": {"temperature": 0, "seed": 1, "num_predict": 300},
    }
    assert "tools" not in sent
    assert model.local is True


@pytest.mark.parametrize(
    ("status", "body", "code"),
    [
        (404, {"error": "model not found"}, ModelErrorCode.MODEL_NOT_FOUND),
        (503, {"error": "overloaded"}, ModelErrorCode.UNAVAILABLE),
        (400, {"error": "bad"}, ModelErrorCode.REJECTED),
        (200, b"not json", ModelErrorCode.INVALID_RESPONSE),
        (200, {**OLLAMA_OK, "done": False}, ModelErrorCode.INVALID_RESPONSE),
        (200, {**OLLAMA_OK, "done_reason": "length"}, ModelErrorCode.INCOMPLETE),
    ],
)
async def test_ollama_errors(status: int, body: Any, code: ModelErrorCode) -> None:
    model = await ollama(status, body, [])
    with pytest.raises(ModelError) as caught:
        await model.complete(REQUEST)
    assert caught.value.code is code


@pytest.mark.parametrize(
    ("name", "cloud"),
    [
        ("gemma4:cloud", True),
        ("gpt-oss:120b-cloud", True),
        ("deepseek-cloud", True),
        ("qwen2.5:7b", False),
        ("llama3.2", False),
    ],
)
def test_ollama_cloud_models_are_recognised(name: str, cloud: bool) -> None:
    assert is_cloud_model(name) is cloud


async def test_ollama_refuses_a_cloud_model() -> None:
    with pytest.raises(ValueError, match="cloud"):
        OllamaModel(
            base_url="http://localhost:11434",
            model="gemma4:cloud",
            client=httpx.AsyncClient(),
            timeout_seconds=5,
        )


async def test_openai_responses_request_and_reply() -> None:
    seen: list[httpx.Request] = []
    model = await openai(200, OPENAI_OK, seen)
    reply = await model.complete(REQUEST)
    assert reply.text == "Prices were steady [F2]."
    assert (reply.input_tokens, reply.output_tokens) == (900, 55)
    request = seen[0]
    assert str(request.url) == RESPONSES_URL == "https://api.openai.com/v1/responses"
    assert request.headers["Authorization"] == "Bearer sk-test-key"
    sent = json.loads(request.content)
    assert sent == {
        "model": "gpt-6-luna",
        "instructions": "rules",
        "input": "facts and task",
        "max_output_tokens": 300,
        "store": False,
    }
    assert model.local is False


@pytest.mark.parametrize(
    ("status", "body", "code"),
    [
        (401, {"error": {"message": "Incorrect API key"}}, ModelErrorCode.AUTHENTICATION),
        (429, {"error": {"code": "insufficient_quota"}}, ModelErrorCode.RATE_LIMITED),
        (500, {}, ModelErrorCode.UNAVAILABLE),
        (200, {**OPENAI_OK, "status": "incomplete"}, ModelErrorCode.INCOMPLETE),
        (200, {**OPENAI_OK, "status": "failed"}, ModelErrorCode.INVALID_RESPONSE),
        (200, {**OPENAI_OK, "output": []}, ModelErrorCode.INVALID_RESPONSE),
    ],
)
async def test_openai_errors(status: int, body: Any, code: ModelErrorCode) -> None:
    model = await openai(status, body, [])
    with pytest.raises(ModelError) as caught:
        await model.complete(REQUEST)
    assert caught.value.code is code
    assert "sk-test-key" not in str(caught.value)


async def test_timeouts_and_connection_errors() -> None:
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    for handler, code in ((slow, ModelErrorCode.TIMEOUT), (refused, ModelErrorCode.UNAVAILABLE)):
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        model = OllamaModel(
            base_url="http://127.0.0.1:11434", model="m", client=client, timeout_seconds=1
        )
        with pytest.raises(ModelError) as caught:
            await model.complete(REQUEST)
        assert caught.value.code is code
