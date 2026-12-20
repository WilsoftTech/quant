"""Entry point: ``python -m app``."""

from __future__ import annotations

import sys

import uvicorn
from pydantic import ValidationError

from app.core.config import get_settings


def main() -> int:
    try:
        settings = get_settings()
    except ValidationError as exc:
        sys.stderr.write(f"Configuration error - refusing to start.\n{exc}\n")
        return 2
    uvicorn.run(
        "app.main:create_app",
        factory=True,
        host=settings.app_host,
        port=settings.app_port,
        log_config=None,
        proxy_headers=False,
        server_header=False,
        timeout_graceful_shutdown=10,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
