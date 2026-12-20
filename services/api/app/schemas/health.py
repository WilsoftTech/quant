from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict


class HealthResponse(BaseModel):
    """Liveness: the process is up. Checks no dependencies."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"]
    service: str
    version: str
    timestamp: AwareDatetime


class CheckStatus(StrEnum):
    OK = "ok"
    FAILED = "failed"
    NOT_CONFIGURED = "not_configured"
    DEGRADED = "degraded"
    UNKNOWN = "unknown"


class DependencyCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    mandatory: bool
    status: CheckStatus
    detail: str | None = None
    latency_ms: int | None = None


class ReadinessResponse(BaseModel):
    """Readiness: ``ready`` only when every *mandatory* dependency is ``ok``.

    Optional dependencies (market-data providers) are reported but never block readiness.
    """

    model_config = ConfigDict(extra="forbid")

    status: Literal["ready", "not_ready"]
    checks: list[DependencyCheck]
    timestamp: AwareDatetime
