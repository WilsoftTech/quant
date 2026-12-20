"""Pure-ASGI middleware: request correlation, security headers, access logs, rate limiting."""

from __future__ import annotations

import logging
import math
import re
import time
import uuid
from collections import OrderedDict
from typing import Final

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import ErrorCode, error_response
from app.core.logging import request_id_var

access_logger = logging.getLogger("app.access")

REQUEST_ID_HEADER: Final = "X-Request-ID"
_VALID_REQUEST_ID: Final = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
_DOCS_PATHS: Final = ("/docs", "/redoc", "/openapi.json")


def _security_headers(path: str, production: bool) -> dict[str, str]:
    headers = {
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
        "Cross-Origin-Opener-Policy": "same-origin",
        "Cross-Origin-Resource-Policy": "same-site",
        "Cache-Control": "no-store",
    }
    if not path.startswith(_DOCS_PATHS):
        # The JSON API never serves active content. (Swagger UI needs its CDN assets, and is
        # disabled in production by default.)
        headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
    if production:
        headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
    return headers


class RequestContextMiddleware:
    """Assigns a request ID, applies security headers and writes one access log line."""

    def __init__(self, app: ASGIApp, *, production: bool) -> None:
        self.app = app
        self.production = production

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = _header(scope, b"x-request-id")
        request_id = (
            incoming if incoming and _VALID_REQUEST_ID.fullmatch(incoming) else uuid.uuid4().hex
        )
        request_id_var.set(request_id)
        path: str = scope.get("path", "")
        started = time.perf_counter()
        status_holder = {"status": 500}

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                status_holder["status"] = message["status"]
                headers = MutableHeaders(scope=message)
                headers[REQUEST_ID_HEADER] = request_id
                for name, value in _security_headers(path, self.production).items():
                    headers.setdefault(name, value)
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            status_code = status_holder["status"]
            level = logging.WARNING if status_code >= 500 else logging.INFO
            # Path only: query strings are never logged (they may carry identifiers).
            access_logger.log(
                level,
                "request completed",
                extra={
                    "method": scope.get("method"),
                    "path": path,
                    "status_code": status_code,
                    "duration_ms": duration_ms,
                },
            )


class RateLimitMiddleware:
    """Fixed-window, in-memory, per-client-IP rate limit.

    Adequate for a single-process deployment. A multi-instance deployment needs a shared
    store; that is deliberately out of scope for Phase 01.
    """

    EXEMPT_PATHS: Final = frozenset({"/health", "/ready"})
    MAX_TRACKED_CLIENTS: Final = 10_000

    def __init__(self, app: ASGIApp, *, requests_per_minute: int, window_seconds: int = 60):
        self.app = app
        self.limit = requests_per_minute
        self.window = window_seconds
        self._buckets: OrderedDict[str, tuple[float, int]] = OrderedDict()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") in self.EXEMPT_PATHS:
            await self.app(scope, receive, send)
            return
        client = scope.get("client")
        key = client[0] if client else "unknown"
        now = time.monotonic()
        window_start, count = self._buckets.get(key, (now, 0))
        if now - window_start >= self.window:
            window_start, count = now, 0
        count += 1
        self._buckets[key] = (window_start, count)
        self._buckets.move_to_end(key)
        while len(self._buckets) > self.MAX_TRACKED_CLIENTS:
            self._buckets.popitem(last=False)

        if count > self.limit:
            retry_after = max(1, math.ceil(self.window - (now - window_start)))
            response = error_response(
                429,
                ErrorCode.RATE_LIMITED,
                "Too many requests. Retry later.",
                {"retry_after_seconds": retry_after},
                headers={"Retry-After": str(retry_after)},
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", []):
        if key == name:
            try:
                return str(value.decode("latin-1"))
            except UnicodeDecodeError:  # pragma: no cover
                return None
    return None
