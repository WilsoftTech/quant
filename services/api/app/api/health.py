"""Infrastructure probes (unversioned, unauthenticated, no sensitive data)."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Response, status

from app.api.deps import Container
from app.core.config import APP_VERSION
from app.schemas.health import HealthResponse, ReadinessResponse
from app.services.readiness import evaluate_readiness

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse, summary="Liveness probe")
async def health(container: Container) -> HealthResponse:
    return HealthResponse(
        status="ok",
        service=container.settings.app_name,
        version=APP_VERSION,
        timestamp=datetime.now(UTC),
    )


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    summary="Readiness probe",
    responses={503: {"model": ReadinessResponse, "description": "A mandatory dependency failed"}},
)
async def ready(container: Container, response: Response) -> ReadinessResponse:
    report = await evaluate_readiness(
        container.settings, container.db, container.registry, container.ingestion
    )
    if report.status != "ready":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return report
