"""Versioned read-only API (v1).

No endpoint places, cancels or confirms trades, moves funds, releases escrow or changes
advertisements. A test enforces that only GET routes exist.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import timedelta
from typing import Annotated

from anyio import to_thread
from fastapi import APIRouter, Path, Query
from sqlalchemy.exc import SQLAlchemyError

from app.api.deps import Container
from app.core.config import APP_VERSION, CURRENT_PHASE
from app.core.errors import AppError, ErrorCode, ErrorResponse
from app.domain.market import TradeDirection
from app.domain.provider import ProviderHealth
from app.schemas.common import ApiResponse, envelope
from app.schemas.ingestion import (
    AlertState,
    AlertView,
    IngestionStatus,
    LatestSnapshot,
    MarketHistory,
)
from app.schemas.markets import SupportedMarket
from app.schemas.opportunities import (
    CostProfileStatus,
    MerchantDetailView,
    MerchantSummaryView,
    OpportunityEngineStatus,
    OpportunityListState,
    OpportunityView,
)
from app.schemas.providers import ProviderSummary
from app.schemas.system import IntegrationStatus, SafetyStatus, SystemInfo
from app.services.ingestion.repository import HISTORY_MAX_POINTS, IngestionRepository
from app.services.ingestion.views import (
    alert_view,
    history_point_view,
    ingestion_status,
    latest_snapshots,
)
from app.services.opportunities.repository import OpportunityRepository
from app.services.opportunities.views import (
    cost_profile_status,
    current_merchants,
    engine_status,
    merchant_detail,
    opportunity_view,
)
from app.services.provider_registry import UnknownProviderError, configured_pairs

logger = logging.getLogger("app.api")

router = APIRouter()

_ERRORS: dict[int | str, dict[str, object]] = {
    404: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
    429: {"model": ErrorResponse},
}

_STORAGE_ERRORS: dict[int | str, dict[str, object]] = {
    422: {"model": ErrorResponse},
    429: {"model": ErrorResponse},
    503: {"model": ErrorResponse},
}

ProviderId = Annotated[str, Path(min_length=1, max_length=32, pattern=r"^[a-z][a-z0-9_-]*$")]
PaymentMethodId = Annotated[str, Query(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]
OpportunityId = Annotated[
    str,
    Path(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"),
]
AdvertiserKey = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]

_STORAGE_LOOKUP_ERRORS: dict[int | str, dict[str, object]] = {
    404: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
    429: {"model": ErrorResponse},
    503: {"model": ErrorResponse},
}


def _repository(container: Container) -> IngestionRepository:
    if container.repository is None:
        raise AppError(
            ErrorCode.SERVICE_UNAVAILABLE,
            "Snapshot storage is not configured (DATABASE_URL is not set).",
            status_code=503,
        )
    return container.repository


async def _read[T](call: Callable[[], T]) -> T:
    """Run a blocking storage read off the event loop; storage faults become a generic 503."""

    try:
        return await to_thread.run_sync(call)
    except SQLAlchemyError as exc:
        logger.warning("storage read failed", extra={"error_class": type(exc).__name__})
        raise AppError(
            ErrorCode.SERVICE_UNAVAILABLE, "Snapshot storage is unavailable.", status_code=503
        ) from exc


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
        ("coingecko", "PHASE_04"),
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
        ingestion_enabled=settings.ingestion_enabled,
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


@router.get(
    "/ingestion/status",
    response_model=ApiResponse[IngestionStatus],
    tags=["ingestion"],
    summary="Market-data ingestion scheduler state, freshness and active alerts",
)
async def get_ingestion_status(container: Container) -> ApiResponse[IngestionStatus]:
    status = ingestion_status(container.ingestion, storage_configured=container.db is not None)
    return envelope(status, data_mode=status.data_mode)


@router.get(
    "/markets/snapshots/latest",
    response_model=ApiResponse[list[LatestSnapshot]],
    tags=["markets"],
    summary="Newest ingested snapshot per market slice (served from memory)",
)
async def get_latest_snapshots(container: Container) -> ApiResponse[list[LatestSnapshot]]:
    snapshots = latest_snapshots(container.ingestion) if container.ingestion.config.enabled else []
    return envelope(snapshots, data_mode=container.ingestion.data_mode)


@router.get(
    "/markets/history",
    response_model=ApiResponse[MarketHistory],
    tags=["markets"],
    summary="Stored market summaries for one slice of the active provider, oldest first",
    responses=_STORAGE_ERRORS,
)
async def get_market_history(
    container: Container,
    direction: TradeDirection,
    payment_method: PaymentMethodId,
    hours: Annotated[int, Query(ge=1, le=72)] = 24,
) -> ApiResponse[MarketHistory]:
    repository = _repository(container)
    pair = configured_pairs(container.settings)[0]
    provider = container.registry.active()
    since = container.ingestion.now() - timedelta(hours=hours)
    points = await _read(
        lambda: repository.price_history(
            provider_id=provider.provider_id,
            pair=pair,
            direction=direction,
            payment_method_id=payment_method,
            since=since,
        )
    )
    history = MarketHistory(
        pair=pair,
        direction=direction,
        payment_method_id=payment_method,
        provider_id=provider.provider_id,
        data_mode=provider.data_mode,
        hours=hours,
        truncated=len(points) >= HISTORY_MAX_POINTS,
        points=[history_point_view(p) for p in points],
    )
    return envelope(history, data_mode=provider.data_mode)


@router.get(
    "/alerts",
    response_model=ApiResponse[list[AlertView]],
    tags=["alerts"],
    summary="Provider and data-quality alerts, newest first",
    responses=_STORAGE_ERRORS,
)
async def list_alerts(
    container: Container,
    state: AlertState = "active",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> ApiResponse[list[AlertView]]:
    repository = _repository(container)
    alerts = await _read(lambda: repository.list_alerts(active_only=state == "active", limit=limit))
    return envelope([alert_view(a) for a in alerts])


# --- Phase 03: arbitrage and profitability engine ----------------------------------------


def _opportunity_repository(container: Container) -> OpportunityRepository:
    if container.opportunity_repository is None:
        raise AppError(
            ErrorCode.SERVICE_UNAVAILABLE,
            "Opportunity storage is not configured (DATABASE_URL is not set).",
            status_code=503,
        )
    return container.opportunity_repository


@router.get(
    "/opportunities",
    response_model=ApiResponse[list[OpportunityView]],
    tags=["opportunities"],
    summary="Arbitrage opportunities: active ones from memory, or recent history from storage",
    responses=_STORAGE_ERRORS,
)
async def list_opportunities(
    container: Container,
    state: OpportunityListState = "active",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> ApiResponse[list[OpportunityView]]:
    engine = container.opportunities
    now = container.ingestion.now()
    stale_after = container.ingestion.config.stale_after_seconds
    if state == "active":
        items = engine.active()[:limit]
    else:
        repository = _opportunity_repository(container)
        items = await _read(lambda: repository.list_recent(open_only=False, limit=limit))
    views = [opportunity_view(i, now=now, stale_after_seconds=stale_after) for i in items]
    return envelope(views, data_mode=container.ingestion.data_mode)


@router.get(
    "/opportunities/engine",
    response_model=ApiResponse[OpportunityEngineStatus],
    tags=["opportunities"],
    summary="Opportunity engine state, thresholds and cost-profile summary",
)
async def get_opportunity_engine(container: Container) -> ApiResponse[OpportunityEngineStatus]:
    status = engine_status(container.opportunities)
    return envelope(status, data_mode=status.data_mode)


@router.get(
    "/opportunities/{opportunity_id}",
    response_model=ApiResponse[OpportunityView],
    tags=["opportunities"],
    summary="One opportunity with its full cost breakdown",
    responses=_STORAGE_LOOKUP_ERRORS,
)
async def get_opportunity(
    opportunity_id: OpportunityId, container: Container
) -> ApiResponse[OpportunityView]:
    item = container.opportunities.find(opportunity_id)
    if item is None and container.opportunity_repository is not None:
        repository = container.opportunity_repository
        item = await _read(lambda: repository.get(opportunity_id))
    if item is None:
        raise AppError(ErrorCode.NOT_FOUND, "Unknown opportunity.", status_code=404)
    view = opportunity_view(
        item,
        now=container.ingestion.now(),
        stale_after_seconds=container.ingestion.config.stale_after_seconds,
    )
    return envelope(view, data_mode=view.data_mode)


@router.get(
    "/cost-profile",
    response_model=ApiResponse[CostProfileStatus],
    tags=["opportunities"],
    summary="The operator's active cost profile and the costs that are still unknown",
)
async def get_cost_profile(container: Container) -> ApiResponse[CostProfileStatus]:
    return envelope(cost_profile_status(container.opportunities))


@router.get(
    "/merchants",
    response_model=ApiResponse[list[MerchantSummaryView]],
    tags=["merchants"],
    summary="Advertisers in the newest snapshots with their reliability score (pseudonymous)",
)
async def list_merchants(container: Container) -> ApiResponse[list[MerchantSummaryView]]:
    merchants = (
        current_merchants(container.opportunities) if container.ingestion.config.enabled else []
    )
    return envelope(merchants, data_mode=container.ingestion.data_mode)


@router.get(
    "/merchants/{advertiser_key}",
    response_model=ApiResponse[MerchantDetailView],
    tags=["merchants"],
    summary="Stored history and reliability score of one pseudonymous advertiser",
    responses=_STORAGE_LOOKUP_ERRORS,
)
async def get_merchant(
    advertiser_key: AdvertiserKey, container: Container
) -> ApiResponse[MerchantDetailView]:
    repository = _opportunity_repository(container)
    history = await _read(lambda: repository.merchant_history(advertiser_key))
    if history is None:
        raise AppError(
            ErrorCode.NOT_FOUND, "No stored observations for this advertiser.", status_code=404
        )
    view = merchant_detail(history, window_days=container.settings.advertisement_retention_days)
    return envelope(view, data_mode=container.ingestion.data_mode)
