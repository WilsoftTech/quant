"""Structured logging with request correlation and secret redaction.

Every record is emitted as one JSON object (or a readable line in console mode) carrying the
service, environment and request ID. A redaction filter scrubs secrets from messages and
structured fields before any handler sees them.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any, Final

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

REDACTED: Final = "[REDACTED]"

_SENSITIVE_KEY = re.compile(
    r"(pass(word)?|secret|token|api[_-]?key|apikey|authorization|cookie|signature|"
    r"credential|private[_-]?key|database_url|dsn|encryption[_-]?keys?|counterparty|memo|phone)",
    re.IGNORECASE,
)
_KEY_VALUE = re.compile(
    # key=value / key: value pairs where the key is sensitive (query strings, headers)
    r"(?i)\b([\w-]*(?:secret|token|api[_-]?key|apikey|signature|password|authorization|"
    r"encryption[_-]?keys?|counterparty|memo|phone)"
    r"[\w-]*)(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|(?:bearer\s+|basic\s+)?[^\s&,;]+)"
)
_AUTH_SCHEME = re.compile(r"(?i)\b(bearer|basic)(\s+)([A-Za-z0-9._~+/=-]{8,})")
_URL_CREDENTIALS = re.compile(r"([a-z][a-z0-9+.-]*://[^:/\s@]+:)([^@\s]+)(@)")
#: Telegram bot tokens (``<bot id>:<secret>``), bare or as the ``/bot<token>/`` URL segment
#: (docs/api/TELEGRAM_BOT_API.md §5). The token is part of every Bot API URL.
_TELEGRAM_TOKEN = re.compile(r"(?<![A-Za-z0-9])(bot)?[0-9]{6,12}:[A-Za-z0-9_-]{30,}")

#: Standard ``LogRecord`` attributes; anything else on a record is a structured field.
_RESERVED_ATTRS: Final = frozenset(
    vars(logging.LogRecord("", 0, "", 0, "", (), None)).keys()
    | {"message", "asctime", "color_message"}
)


def redact_text(text: str) -> str:
    """Remove secrets from free text."""

    result = _TELEGRAM_TOKEN.sub(lambda m: f"{m.group(1) or ''}{REDACTED}", text)
    result = _URL_CREDENTIALS.sub(lambda m: f"{m.group(1)}{REDACTED}{m.group(3)}", result)
    result = _KEY_VALUE.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", result)
    return _AUTH_SCHEME.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", result)


def redact_value(key: str, value: Any) -> Any:
    """Redact a structured field: by key name first, then recursively by content."""

    if _SENSITIVE_KEY.search(key):
        return REDACTED
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {str(k): redact_value(str(k), v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact_value(key, v) for v in value]
    return value


class RedactionFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover - malformed format args
            message = str(record.msg)
        record.msg = redact_text(message)
        record.args = None
        for key, value in list(vars(record).items()):
            if key not in _RESERVED_ATTRS:
                setattr(record, key, redact_value(key, value))
        return True


class ContextFilter(logging.Filter):
    def __init__(self, service: str, environment: str) -> None:
        super().__init__()
        self.service = service
        self.environment = environment

    def filter(self, record: logging.LogRecord) -> bool:
        record.service = self.service
        record.environment = self.environment
        record.request_id = request_id_var.get()
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key, value in vars(record).items():
            if key not in _RESERVED_ATTRS and not key.startswith("_"):
                payload[key] = value
        if record.exc_info and record.exc_info[0] is not None:
            payload["error_class"] = payload.get("error_class") or record.exc_info[0].__name__
            payload["exception"] = redact_text(self.formatException(record.exc_info))
        return json.dumps(payload, default=str, ensure_ascii=False)


class ConsoleFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        extras = {
            k: v
            for k, v in vars(record).items()
            if k not in _RESERVED_ATTRS and k not in {"service", "environment"}
        }
        timestamp = datetime.fromtimestamp(record.created, UTC).strftime("%H:%M:%S")
        line = f"{timestamp} {record.levelname:<7} {record.name}: {record.getMessage()}"
        if extras:
            line += " " + " ".join(f"{k}={v}" for k, v in extras.items() if v is not None)
        if record.exc_info and record.exc_info[0] is not None:
            line += "\n" + redact_text(self.formatException(record.exc_info))
        return line


def configure_logging(*, level: str, fmt: str, service: str, environment: str) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(ContextFilter(service, environment))
    handler.addFilter(RedactionFilter())
    handler.setFormatter(JsonFormatter() if fmt == "json" else ConsoleFormatter())

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)

    # Route server logs through the same handler; silence noisy client debug logs.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        server_logger = logging.getLogger(name)
        server_logger.handlers.clear()
        server_logger.propagate = True
    # Access logs are replaced by the request middleware's structured log line.
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
