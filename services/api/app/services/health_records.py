"""Persistence of provider health probes (best effort, off the event loop)."""

from __future__ import annotations

from anyio import to_thread

from app.database.models import ProviderHealthCheck
from app.database.session import Database
from app.domain.provider import ProviderHealth
from app.services.provider_registry import HealthRecorder


def _insert(db: Database, health: ProviderHealth) -> None:
    if health.checked_at is None:
        return
    with db.transaction() as session:
        session.add(
            ProviderHealthCheck(
                provider_id=health.provider_id,
                status=health.status.value,
                data_mode=health.data_mode.value,
                checked_at=health.checked_at,
                latency_ms=health.latency_ms,
                error_code=health.error_code,
            )
        )


def make_health_recorder(db: Database) -> HealthRecorder:
    async def record(health: ProviderHealth) -> None:
        await to_thread.run_sync(_insert, db, health)

    return record
