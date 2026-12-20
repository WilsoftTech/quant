"""Versioned read-only API (v1).

Phase 01 exposes no endpoint that places, cancels or confirms trades, moves funds, releases
escrow or changes advertisements. A test enforces that only GET routes exist.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Path

from app.api.deps import Container
from app.core.config import APP_VERSION, CURRENT_PHASE
from app.core.errors import AppError, ErrorCode, ErrorResponse
from app.domain.provider import ProviderHealth
from app.schemas.common import ApiResponse, envelope
from app.schemas.markets import SupportedMarket
from app.schemas.providers import ProviderSummary
from app.schemas.system import IntegrationStatus, SafetyStatus, SystemInfo
from app.services.provider_registry import UnknownProviderError, configured_pairs

router = APIRouter()

_ERRORS: dict[int | str, dict[str, object]] = {
    404: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
    429: {"model": ErrorResponse},
}

ProviderId = Annotated[str, Path(min_length=1, max_length=32, pattern=r"^[a-z][a-z0-9_-]*$")]


@router.get(
    "/system/info",
    response_model=ApiResponse[SystemInfo],
    tags=["system"],
    summary="Application, environment, data mode and safety posture",
)
async def system_info(container: Container) -> ApiResponse[SystemInfo]:
    settings = container.settings
    active = container.registry.active()
    reserved = [
        ("telegram_alerts", "PHASE_05"),
        ("coingecko", "PHASE_02"),
        ("ai_intelligence", "PHASE_08"),
        ("merchant_automation", "PHASE_09"),
    ]
    info = SystemInfo(
        name=settings.app_name,
        version=APP_VERSION,
        phase=CURRENT_PHASE,
        environment=settings.app_env.value,
        data_mode=active.data_mode,
        active_provider=active.provider_id,
        timezone=settings.app_timezone,
        default_pair=configured_pairs(settings)[0],
        docs_enabled=settings.docs_enabled,
        safety=SafetyStatus(),
        integrations=[
            IntegrationStatus(name=name, status="reserved_inactive", planned_phase=phase)
            for name, phase in reserved
        ],
    )
    return envelope(info)


@router.get(
    "/providers",
    response_model=ApiResponse[list[ProviderSummary]],
    tags=["providers"],
    summary="Registered market-data providers and their verified capabilities",
)
async def list_providers(container: Container) -> ApiResponse[list[ProviderSummary]]:
    summaries = [
        ProviderSummary(
            id=d.provider_id,
            display_name=d.display_name,
            data_mode=d.data_mode,
            enabled=d.enabled,
            active=d.active,
            capabilities=list(d.capabilities),
        )
        for d in container.registry.describe()
    ]
    return envelope(summaries)


@router.get(
    "/providers/{provider_id}/health",
    response_model=ApiResponse[ProviderHealth],
    tags=["providers"],
    summary="Provider health (probed at most once per cache window)",
    responses=_ERRORS,
)
async def provider_health(
    provider_id: ProviderId, container: Container
) -> ApiResponse[ProviderHealth]:
    try:
        health = await container.registry.health(provider_id)
    except UnknownProviderError as exc:
        raise AppError(
            ErrorCode.NOT_FOUND, f"Unknown provider '{provider_id}'.", status_code=404
        ) from exc
    return envelope(health, data_mode=health.data_mode)


@router.get(
    "/markets/supported",
    response_model=ApiResponse[list[SupportedMarket]],
    tags=["markets"],
    summary="Configured markets and their availability at the active provider",
)
async def supported_markets(container: Container) -> ApiResponse[list[SupportedMarket]]:
    markets = await container.markets.supported_markets()
    return envelope(markets, data_mode=container.registry.active().data_mode)
