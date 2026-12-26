"""The text-model contract: one prompt in, one text out. No tools, no streaming, no state."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum


class ModelErrorCode(StrEnum):
    TIMEOUT = "AI_TIMEOUT"
    UNAVAILABLE = "AI_UNAVAILABLE"  # connection refused, 5xx, overloaded
    RATE_LIMITED = "AI_RATE_LIMITED"  # 429 (including spend and quota limits)
    AUTHENTICATION = "AI_AUTHENTICATION"  # 401 / 403
    MODEL_NOT_FOUND = "AI_MODEL_NOT_FOUND"
    REJECTED = "AI_REQUEST_REJECTED"  # other 4xx
    INVALID_RESPONSE = "AI_INVALID_RESPONSE"
    INCOMPLETE = "AI_INCOMPLETE"  # the model stopped before finishing (length, filter)


class ModelError(Exception):
    """A model call failed. The message is safe to log: it never holds prompt or key."""

    def __init__(self, code: ModelErrorCode, message: str, *, http_status: int | None = None):
        super().__init__(message)
        self.code = code
        self.http_status = http_status


@dataclass(frozen=True, slots=True)
class ModelRequest:
    #: Instructions (system / developer message).
    instructions: str
    #: The user message: the fact sheet and the task.
    prompt: str
    max_output_tokens: int


@dataclass(frozen=True, slots=True)
class ModelReply:
    text: str
    input_tokens: int | None
    output_tokens: int | None
    #: The model id the provider reports having used.
    model: str


class TextModel(ABC):
    #: ``ollama`` or ``openai``.
    provider: str
    model: str
    #: True when inference runs on the operator's own host or network.
    local: bool
    #: Host the prompts are sent to (shown in the UI).
    destination: str

    @abstractmethod
    async def complete(self, request: ModelRequest) -> ModelReply:
        """Generate one reply. Raises ``ModelError``."""
