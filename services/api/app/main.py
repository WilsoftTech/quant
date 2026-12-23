"""FastAPI application factory.

Run with ``python -m app`` (reads APP_HOST/APP_PORT) or
``uvicorn app.main:create_app --factory``.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

from app.api.health import router as health_router
from app.api.v1.routes import router as v1_router
from app.core.config import APP_VERSION, Settings, get_settings
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging
from app.core.middleware import RateLimitMiddleware, RequestContextMiddleware
from app.services.container import build_container

logger = logging.getLogger("app")


def create_app(
    settings: Settings | None = None,
    *,
    provider_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(
        level=settings.log_level,
        fmt=settings.log_format,
        service="wilsoft-quant-api",
        environment=settings.app_env.value,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        container = build_container(settings, transport=provider_transport)
        app.state.container = container
        await container.start()
        logger.info(
            "application started",
            extra={
                "version": APP_VERSION,
                "active_provider": container.registry.active_id,
                "database_configured": container.db is not None,
                "ingestion_enabled": settings.ingestion_enabled,
            },
        )
        try:
            yield
        finally:
            await container.aclose()
            logger.info("application stopped")

    app = FastAPI(
        title=f"{settings.app_name} API",
        version=APP_VERSION,
        description=(
            "Read-only P2P market intelligence API (Phase 02: live market-data ingestion). "
            "No endpoint places trades, moves funds or releases escrow."
        ),
        debug=settings.app_debug,
        lifespan=lifespan,
        docs_url="/docs" if settings.docs_enabled else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.docs_enabled else None,
    )

    register_exception_handlers(app)

    # Middleware: last added runs first. Order (outer -> inner):
    # RequestContext -> CORS -> RateLimit -> GZip -> routes, so 429s still carry request IDs and
    # CORS. GZip: aggregated history is ~0.5 MB of repetitive JSON per poll (Phase 04). Responses
    # hold no secrets or credentials, so compression leaks nothing (no BREACH-style exposure).
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    if settings.rate_limit_enabled:
        app.add_middleware(
            RateLimitMiddleware, requests_per_minute=settings.rate_limit_requests_per_minute
        )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_allowed_origins,
        allow_credentials=False,
        allow_methods=["GET"],
        allow_headers=["Accept", "Content-Type", "X-Request-ID"],
        expose_headers=["X-Request-ID", "Retry-After"],
        max_age=600,
    )
    app.add_middleware(RequestContextMiddleware, production=settings.is_production)

    app.include_router(health_router)
    app.include_router(v1_router, prefix=settings.api_prefix)
    return app
