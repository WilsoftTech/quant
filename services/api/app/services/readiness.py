"""Readiness evaluation: mandatory dependencies vs optional providers."""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime

import anyio
from anyio import to_thread

from app.core.config import Settings
from app.database.session import Database
from app.domain.ingestion import CycleOutcome
from app.domain.provider import HealthStatus
from app.schemas.health import CheckStatus, DependencyCheck, ReadinessResponse
from app.services.ingestion.service import IngestionService
from app.services.provider_registry import ProviderRegistry

logger = logging.getLogger("app.readiness")


async def check_database(settings: Settings, db: Database | None) -> DependencyCheck:
    mandatory = settings.database_required
    if db is None:
        return DependencyCheck(
            name="database",
            mandatory=mandatory,
            status=CheckStatus.NOT_CONFIGURED,
            detail="DATABASE_URL is not set.",
        )
    started = time.perf_counter()
    try:
        with anyio.fail_after(settings.database_connect_timeout_seconds + 2):
            await to_thread.run_sync(db.ping, abandon_on_cancel=True)
    except Exception as exc:
        logger.warning("database readiness check failed", extra={"error_class": type(exc).__name__})
        return DependencyCheck(
            name="database",
            mandatory=mandatory,
            status=CheckStatus.FAILED,
            # Generic on purpose: no hostnames or driver messages leave the service.
            detail="Database is unreachable.",
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
    return DependencyCheck(
        name="database",
        mandatory=mandatory,
        status=CheckStatus.OK,
        latency_ms=int((time.perf_counter() - started) * 1000),
    )


def check_active_provider(registry: ProviderRegistry) -> DependencyCheck:
    """Report the last known health of the active provider. Never calls the provider."""

    name = f"provider:{registry.active_id}"
    health = registry.last_known_health(registry.active_id)
    if health is None:
        return DependencyCheck(
            name=name,
            mandatory=False,
            status=CheckStatus.UNKNOWN,
            detail="Not probed yet. See /api/v1/providers/{id}/health.",
        )
    status = {
        HealthStatus.HEALTHY: CheckStatus.OK,
        HealthStatus.DEGRADED: CheckStatus.DEGRADED,
        HealthStatus.UNAVAILABLE: CheckStatus.FAILED,
    }.get(health.status, CheckStatus.UNKNOWN)
    return DependencyCheck(
        name=name,
        mandatory=False,
        status=status,
        detail=health.error_code,
        latency_ms=health.latency_ms,
    )


def check_ingestion(ingestion: IngestionService) -> DependencyCheck:
    """Report the last ingestion cycle. Optional: it never blocks readiness."""

    if not ingestion.config.enabled:
        return DependencyCheck(
            name="ingestion",
            mandatory=False,
            status=CheckStatus.NOT_CONFIGURED,
            detail="INGESTION_ENABLED is false.",
        )
    outcome = ingestion.state.last_cycle_outcome
    if outcome is None:
        return DependencyCheck(
            name="ingestion", mandatory=False, status=CheckStatus.UNKNOWN, detail="No cycle yet."
        )
    status = {
        CycleOutcome.SUCCESS: CheckStatus.OK,
        CycleOutcome.PARTIAL: CheckStatus.DEGRADED,
        CycleOutcome.FAILED: CheckStatus.FAILED,
    }[outcome]
    return DependencyCheck(
        name="ingestion",
        mandatory=False,
        status=status,
        detail=None if status is CheckStatus.OK else f"Last cycle {outcome.value.lower()}.",
    )


async def evaluate_readiness(
    settings: Settings,
    db: Database | None,
    registry: ProviderRegistry,
    ingestion: IngestionService,
) -> ReadinessResponse:
    checks = [
        DependencyCheck(name="configuration", mandatory=True, status=CheckStatus.OK),
        await check_database(settings, db),
        check_active_provider(registry),
        check_ingestion(ingestion),
    ]
    ready = all(c.status is CheckStatus.OK for c in checks if c.mandatory)
    return ReadinessResponse(
        status="ready" if ready else "not_ready",
        checks=checks,
        timestamp=datetime.now(UTC),
    )
