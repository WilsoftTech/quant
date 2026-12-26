"""Versioned read-only API (v1).

No endpoint places, cancels or confirms trades, moves funds, releases escrow or changes
advertisements. A test enforces that only GET routes exist.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated
from zoneinfo import ZoneInfo

from anyio import to_thread
from fastapi import APIRouter, Path, Query
from sqlalchemy.exc import SQLAlchemyError

from app.api.deps import Container
from app.core.config import APP_VERSION, CURRENT_PHASE
from app.core.errors import AppError, ErrorCode, ErrorResponse
from app.domain.market import TradeDirection
from app.domain.market_analytics import Bucket, market_analytics, spread_series
from app.domain.notification import DeliveryStatus
from app.domain.profitability import P2PRole, ResolvedCosts
from app.domain.provider import DataFreshness, DataMode, ProviderHealth
from app.domain.strategy import RunKind
from app.schemas.ai import AIOutputView, AIStatusView, AnomalyView
from app.schemas.analytics import AggregateHistory, AnalyticsSummary
from app.schemas.common import ApiResponse, envelope
from app.schemas.costs import CostProfileOverview, CostSimulationView, TariffDetail
from app.schemas.ingestion import (
    AlertState,
    AlertView,
    IngestionStatus,
    LatestSnapshot,
    MarketHistory,
)
from app.schemas.ledger import (
    CycleView,
    EntryListView,
    PortfolioView,
    ReconciliationView,
    TrialBalanceView,
)
from app.schemas.markets import SupportedMarket
from app.schemas.notifications import (
    DeliveryView,
    NotificationStatus,
    delivery_view,
    notification_status,
)
from app.schemas.opportunities import (
    MerchantDetailView,
    MerchantSummaryView,
    OpportunityEngineStatus,
    OpportunityListState,
    OpportunityView,
)
from app.schemas.providers import ProviderSummary
from app.schemas.simulation import (
    CycleListView,
    PaperStatusView,
    RunDetailView,
    RunListKind,
    RunSummaryView,
    StrategyView,
)
from app.schemas.system import IntegrationStatus, SafetyStatus, SystemInfo
from app.services.ai.repository import AIRepository, OutputKind, OutputStatus
from app.services.ai.views import ai_status, anomaly_view, output_view
from app.services.costs.views import cost_profile_overview, cost_simulation, tariff_detail
from app.services.ingestion.repository import HISTORY_MAX_POINTS, IngestionRepository
from app.services.ingestion.views import (
    alert_view,
    history_point_view,
    ingestion_status,
    latest_snapshots,
)
from app.services.ledger.repository import LedgerRepository
from app.services.ledger.views import (
    cycle_view,
    entry_list,
    portfolio_view,
    reconciliation_view,
    trial_balance_view,
)
from app.services.notifications.repository import NotificationRepository
from app.services.opportunities.repository import OpportunityRepository
from app.services.opportunities.views import (
    current_merchants,
    engine_status,
    merchant_detail,
    opportunity_view,
    polled_rails,
)
from app.services.provider_registry import UnknownProviderError, configured_pairs
from app.services.simulation.repository import RunRecord, SimulationRepository
from app.services.simulation.views import paper_status, run_detail, run_summary, strategy_view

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
        ("coingecko", "DEFERRED"),  # optional in Phase 04; deferred by the operator
        ("merchant_automation", "PHASE_09"),
    ]
    intelligence = container.intelligence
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
            IntegrationStatus(
                name="telegram_alerts",
                status="active" if container.alerts.enabled else "disabled",
                planned_phase="PHASE_05",
            ),
            IntegrationStatus(
                name="ai_intelligence",
                status="active"
                if intelligence is not None and intelligence.enabled
                else "disabled",
                planned_phase="PHASE_08",
            ),
            *(
                IntegrationStatus(name=name, status="reserved_inactive", planned_phase=phase)
                for name, phase in reserved
            ),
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


def _bucket_origin(container: Container) -> datetime:
    """Midnight in the operator's time zone: day buckets then start at local midnight."""

    return datetime(2000, 1, 1, tzinfo=ZoneInfo(container.settings.app_timezone))


@router.get(
    "/markets/history/aggregate",
    response_model=ApiResponse[AggregateHistory],
    tags=["markets"],
    summary="Bucketed buy and sell prices of a rail pair with their gross spread, oldest first",
    responses=_STORAGE_ERRORS,
)
async def get_aggregate_history(
    container: Container,
    buy_method: PaymentMethodId,
    sell_method: PaymentMethodId,
    bucket: Bucket = Bucket.HOUR,
    hours: Annotated[int, Query(ge=1, le=Bucket.DAY.max_hours)] = 24,
) -> ApiResponse[AggregateHistory]:
    if hours > bucket.max_hours:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"{bucket.value} buckets cover at most {bucket.max_hours} hours.",
            status_code=422,
        )
    repository = _repository(container)
    pair = configured_pairs(container.settings)[0]
    provider = container.registry.active()
    since = container.ingestion.now() - timedelta(hours=hours)
    rows = await _read(
        lambda: repository.bucketed_history(
            provider_id=provider.provider_id,
            pair=pair,
            payment_method_ids=sorted({buy_method, sell_method}),
            since=since,
            span=bucket.span,
            origin=_bucket_origin(container),
        )
    )
    buckets = spread_series(rows, buy_method=buy_method, sell_method=sell_method)
    history = AggregateHistory(
        pair=pair,
        provider_id=provider.provider_id,
        data_mode=provider.data_mode,
        bucket=bucket,
        hours=hours,
        buy_method=buy_method,
        sell_method=sell_method,
        latest_bucket=buckets[-1].start if buckets else None,
        buckets=buckets,
    )
    return envelope(history, data_mode=provider.data_mode)


@router.get(
    "/analytics/summary",
    response_model=ApiResponse[AnalyticsSummary],
    tags=["analytics"],
    summary="Gross spread statistics, best hours, rail comparison and uptime over N days",
    responses=_STORAGE_ERRORS,
)
async def get_analytics_summary(
    container: Container, days: Annotated[int, Query(ge=1, le=30)] = 7
) -> ApiResponse[AnalyticsSummary]:
    repository = _repository(container)
    pair = configured_pairs(container.settings)[0]
    provider = container.registry.active()
    methods = container.ingestion.config.payment_method_ids
    now = container.ingestion.now()
    since = now - timedelta(days=days)

    hourly, alerts, observed = await _read(
        lambda: (
            repository.bucketed_history(
                provider_id=provider.provider_id,
                pair=pair,
                payment_method_ids=methods,
                since=since,
                span=Bucket.HOUR.span,
                origin=_bucket_origin(container),
            ),
            repository.alerts_opened_since(provider.provider_id, since),
            repository.latest_observation(
                provider_id=provider.provider_id, pair=pair, payment_method_ids=methods
            ),
        )
    )
    # Report time says when this was computed; freshness says how old the data behind it is.
    if observed is None:
        freshness = DataFreshness.unavailable()
    elif provider.data_mode is DataMode.MOCK:
        freshness = DataFreshness.mock(observed)
    else:
        stale_after = container.ingestion.config.stale_after_seconds
        freshness = DataFreshness.live(observed, stale_after).evaluated_at(now)
    timezone = container.settings.app_timezone
    stats = market_analytics(hourly, methods=methods, alerts_opened=alerts, timezone=timezone)
    summary = AnalyticsSummary(
        pair=pair,
        provider_id=provider.provider_id,
        data_mode=provider.data_mode,
        days=days,
        timezone=timezone,
        generated_at=now,
        freshness=freshness,
        rails=list(stats.rails),
        pairs=list(stats.pairs),
        uptime=list(stats.uptime),
    )
    return envelope(summary, data_mode=provider.data_mode)


@router.get(
    "/notifications/status",
    response_model=ApiResponse[NotificationStatus],
    tags=["alerts"],
    summary="Alert delivery: rules in effect, limits and delivery counters (no secrets)",
)
async def get_notification_status(container: Container) -> ApiResponse[NotificationStatus]:
    settings = container.settings
    configured = settings.telegram_bot_token is not None and bool(settings.telegram_chat_id)
    return envelope(notification_status(container.alerts, credentials_configured=configured))


@router.get(
    "/notifications/deliveries",
    response_model=ApiResponse[list[DeliveryView]],
    tags=["alerts"],
    summary="Alert decisions (sent, suppressed, failed), newest first",
    responses=_STORAGE_ERRORS,
)
async def list_deliveries(
    container: Container,
    status: DeliveryStatus | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> ApiResponse[list[DeliveryView]]:
    db = container.db
    if db is None:
        # Without a database, this process's own recent decisions.
        records = container.alerts.recent(limit=limit, status=status)
    else:
        repository = NotificationRepository(db)
        stored = await _read(lambda: repository.recent(limit=limit, status=status))
        # Decisions not yet written (flush schedule) are merged in, never forced to storage.
        unwritten = [
            r for r in container.alerts.unwritten() if status is None or r.status is status
        ]
        merged = {r.dedup_key: r for r in [*stored, *unwritten]}
        records = sorted(merged.values(), key=lambda r: r.decided_at, reverse=True)[:limit]
    return envelope([delivery_view(r) for r in records])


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
        stored = await _read(lambda: repository.list_recent(open_only=False, limit=limit))
        items = [engine.present(item) for item in stored]
    views = [opportunity_view(i, now=now, stale_after_seconds=stale_after) for i in items]
    return envelope(views, data_mode=container.ingestion.data_mode)


@router.get(
    "/opportunities/engine",
    response_model=ApiResponse[OpportunityEngineStatus],
    tags=["opportunities"],
    summary="Opportunity engine state, thresholds and cost readiness",
)
async def get_opportunity_engine(container: Container) -> ApiResponse[OpportunityEngineStatus]:
    status = engine_status(container.opportunities)
    return envelope(status, data_mode=status.data_mode)


@router.get(
    "/opportunities/{opportunity_id}",
    response_model=ApiResponse[OpportunityView],
    tags=["opportunities"],
    summary="One opportunity with its profitability gate and cost breakdown",
    responses=_STORAGE_LOOKUP_ERRORS,
)
async def get_opportunity(
    opportunity_id: OpportunityId, container: Container
) -> ApiResponse[OpportunityView]:
    item = container.opportunities.find(opportunity_id)
    if item is None and container.opportunity_repository is not None:
        repository = container.opportunity_repository
        stored = await _read(lambda: repository.get(opportunity_id))
        item = container.opportunities.present(stored) if stored is not None else None
    if item is None:
        raise AppError(ErrorCode.NOT_FOUND, "Unknown opportunity.", status_code=404)
    view = opportunity_view(
        item,
        now=container.ingestion.now(),
        stale_after_seconds=container.ingestion.config.stale_after_seconds,
    )
    return envelope(view, data_mode=view.data_mode)


# --- Phase 03A: verified cost profiles ----------------------------------------------------

TariffKey = Annotated[str, Path(pattern=r"^[a-z0-9][a-z0-9-]{2,79}$")]
SimulatedAmount = Annotated[Decimal, Query(gt=0, le=1_000_000_000, max_digits=20)]


async def _costs(container: Container) -> ResolvedCosts:
    """Current costs, reloaded so a review recorded by the CLI is visible at once."""

    try:
        await container.costs.refresh()
    except (SQLAlchemyError, ValueError) as exc:  # ValueError: a stored row fails its hash
        logger.warning("tariff read failed", extra={"error_class": type(exc).__name__})
        raise AppError(
            ErrorCode.SERVICE_UNAVAILABLE, "Tariff storage is unavailable.", status_code=503
        ) from exc
    return container.costs.current()


@router.get(
    "/cost-profiles",
    response_model=ApiResponse[CostProfileOverview],
    tags=["cost profiles"],
    summary="Tariffs with evidence and review status, the settlement profile, and what is missing",
    responses=_STORAGE_ERRORS,
)
async def get_cost_profiles(container: Container) -> ApiResponse[CostProfileOverview]:
    return envelope(
        cost_profile_overview(
            await _costs(container),
            pair=configured_pairs(container.settings)[0],
            rails=polled_rails(container.opportunities),
            storage_configured=container.db is not None,
        )
    )


@router.get(
    "/cost-profiles/simulation",
    response_model=ApiResponse[CostSimulationView],
    tags=["cost profiles"],
    summary="What each step would cost at hypothetical prices (costs only, never a net figure)",
    responses=_STORAGE_ERRORS,
)
async def get_cost_simulation(
    container: Container,
    buy_rail: PaymentMethodId,
    sell_rail: PaymentMethodId,
    quantity: SimulatedAmount,
    buy_price: SimulatedAmount,
    sell_price: SimulatedAmount,
    buy_role: P2PRole = P2PRole.TAKER,
    sell_role: P2PRole = P2PRole.TAKER,
) -> ApiResponse[CostSimulationView]:
    return envelope(
        cost_simulation(
            await _costs(container),
            pair=configured_pairs(container.settings)[0],
            buy_rail=buy_rail,
            sell_rail=sell_rail,
            quantity=quantity,
            buy_price=buy_price,
            sell_price=sell_price,
            roles=(buy_role, sell_role),
        )
    )


@router.get(
    "/cost-profiles/tariffs/{tariff_key}",
    response_model=ApiResponse[TariffDetail],
    tags=["cost profiles"],
    summary="Every version of one tariff with its brackets, source and reviews",
    responses=_STORAGE_LOOKUP_ERRORS,
)
async def get_tariff(tariff_key: TariffKey, container: Container) -> ApiResponse[TariffDetail]:
    costs = await _costs(container)
    versions = costs.book.tariffs.get(tariff_key) if costs.book else None
    if not versions:
        raise AppError(ErrorCode.NOT_FOUND, "Unknown tariff.", status_code=404)
    return envelope(tariff_detail(costs, versions))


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
    ingestion = container.ingestion
    history = await _read(
        lambda: repository.merchant_history(
            advertiser_key, provider_id=ingestion.provider_id, data_mode=ingestion.data_mode
        )
    )
    if history is None:
        raise AppError(
            ErrorCode.NOT_FOUND, "No stored observations for this advertiser.", status_code=404
        )
    view = merchant_detail(history, window_days=container.settings.advertisement_retention_days)
    return envelope(view, data_mode=container.ingestion.data_mode)


# --- Phase 06: paper trading and backtesting (every result PAPER) --------------------------

RunId = OpportunityId


def _simulation_repository(container: Container) -> SimulationRepository:
    if container.simulation_repository is None:
        raise AppError(
            ErrorCode.SERVICE_UNAVAILABLE,
            "Simulation storage is not configured (DATABASE_URL is not set).",
            status_code=503,
        )
    return container.simulation_repository


@router.get(
    "/simulation/paper",
    response_model=ApiResponse[PaperStatusView],
    tags=["simulation"],
    summary="The forward paper-trading runner: strategy, open cycles and results so far (PAPER)",
)
async def get_paper_status(container: Container) -> ApiResponse[PaperStatusView]:
    view = paper_status(container.paper)
    return envelope(view, data_mode=view.source_data_mode)


@router.get(
    "/simulation/strategies",
    response_model=ApiResponse[list[StrategyView]],
    tags=["simulation"],
    summary="Stored strategy versions (imported with the operator CLI)",
    responses=_STORAGE_ERRORS,
)
async def list_strategies(container: Container) -> ApiResponse[list[StrategyView]]:
    repository = _simulation_repository(container)
    stored = await _read(repository.strategies)
    return envelope([strategy_view(s) for s in stored])


@router.get(
    "/simulation/runs",
    response_model=ApiResponse[list[RunSummaryView]],
    tags=["simulation"],
    summary="Backtests and paper-trading runs, newest first (PAPER)",
    responses=_STORAGE_ERRORS,
)
async def list_runs(
    container: Container,
    kind: RunListKind = "all",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> ApiResponse[list[RunSummaryView]]:
    repository = _simulation_repository(container)
    wanted = None if kind == "all" else RunKind(kind)
    runs = await _read(lambda: repository.list_runs(kind=wanted, limit=limit))
    return envelope([run_summary(r) for r in runs])


async def _run(container: Container, run_id: str) -> RunRecord:
    repository = _simulation_repository(container)
    run = await _read(lambda: repository.get_run(run_id))
    if run is None:
        raise AppError(ErrorCode.NOT_FOUND, "Unknown run.", status_code=404)
    return run


@router.get(
    "/simulation/runs/{run_id}",
    response_model=ApiResponse[RunDetailView],
    tags=["simulation"],
    summary="One run: assumptions, metrics, sensitivity, equity curve and limitations (PAPER)",
    responses=_STORAGE_LOOKUP_ERRORS,
)
async def get_run(run_id: RunId, container: Container) -> ApiResponse[RunDetailView]:
    run = await _run(container, run_id)
    repository = _simulation_repository(container)
    trades = await _read(lambda: repository.run_trades(run_id))
    trades += container.paper.unwritten(run_id)
    view = run_detail(run, trades, now=container.ingestion.now())
    return envelope(view, data_mode=run.source_data_mode)


@router.get(
    "/simulation/runs/{run_id}/cycles",
    response_model=ApiResponse[CycleListView],
    tags=["simulation"],
    summary="The simulated cycles of one run, in order (PAPER)",
    responses=_STORAGE_LOOKUP_ERRORS,
)
async def get_run_cycles(
    run_id: RunId,
    container: Container,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
) -> ApiResponse[CycleListView]:
    run = await _run(container, run_id)
    repository = _simulation_repository(container)
    trades = await _read(lambda: repository.run_trades(run_id))
    trades += container.paper.unwritten(run_id)
    view = CycleListView(run_id=run_id, total=len(trades), cycles=trades[-limit:])
    return envelope(view, data_mode=run.source_data_mode)


# --- Phase 07: ledger, reconciliation and portfolio (the operator's real books) ------------

AccountCode = Annotated[
    str | None,
    Query(max_length=200, pattern=r"^[a-z][a-z0-9_-]{0,31}(:[a-z0-9][a-z0-9_-]{0,31}){1,5}$"),
]


def _ledger(container: Container) -> LedgerRepository:
    if container.ledger_repository is None:
        raise AppError(
            ErrorCode.SERVICE_UNAVAILABLE,
            "Ledger storage is not configured (DATABASE_URL is not set).",
            status_code=503,
        )
    return container.ledger_repository


@router.get(
    "/ledger/trial-balance",
    response_model=ApiResponse[TrialBalanceView],
    tags=["ledger"],
    summary="Every account with its balance, and the sum of postings per currency (always 0)",
    responses=_STORAGE_ERRORS,
)
async def get_trial_balance(container: Container) -> ApiResponse[TrialBalanceView]:
    ledger = _ledger(container)
    totals = await _read(ledger.trial_balance)
    balances = await _read(ledger.balances)
    return envelope(trial_balance_view(totals, balances))


@router.get(
    "/ledger/entries",
    response_model=ApiResponse[EntryListView],
    tags=["ledger"],
    summary="Journal entries with their postings, newest first",
    responses=_STORAGE_ERRORS,
)
async def list_entries(
    container: Container,
    account: AccountCode = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> ApiResponse[EntryListView]:
    ledger = _ledger(container)
    entries = await _read(lambda: ledger.entries(limit=limit, account=account))
    total = await _read(ledger.entry_count)
    return envelope(entry_list(entries, total))


@router.get(
    "/ledger/cycles",
    response_model=ApiResponse[list[CycleView]],
    tags=["ledger"],
    summary="Trade cycles and their realised result (closed cycles only)",
    responses=_STORAGE_ERRORS,
)
async def list_cycles(container: Container) -> ApiResponse[list[CycleView]]:
    ledger = _ledger(container)
    cycles = await _read(ledger.cycles)
    return envelope([cycle_view(*c) for c in cycles])


@router.get(
    "/reconciliation",
    response_model=ApiResponse[ReconciliationView],
    tags=["ledger"],
    summary="Binance orders against statement lines: matches, open exceptions, explanations",
    responses=_STORAGE_ERRORS,
)
async def get_reconciliation(container: Container) -> ApiResponse[ReconciliationView]:
    ledger = _ledger(container)
    rules = container.reconciliation_rules
    report = await _read(lambda: ledger.report(rules))
    return envelope(reconciliation_view(report, rules))


@router.get(
    "/portfolio",
    response_model=ApiResponse[PortfolioView],
    tags=["ledger"],
    summary="Balances, capital allocation and realised results; USDT at the conservative bid",
    responses=_STORAGE_ERRORS,
)
async def get_portfolio(container: Container) -> ApiResponse[PortfolioView]:
    ledger = _ledger(container)
    balances = await _read(ledger.balances)
    cycles = await _read(ledger.cycles)
    ingestion = container.ingestion
    snapshots = (
        [s.last_ok for s in ingestion.latest() if s.last_ok is not None]
        if ingestion.config.enabled
        else []
    )
    view = portfolio_view(
        balances=balances,
        cycles=[c[3] for c in cycles],
        snapshots=snapshots,
        fiat=container.settings.default_fiat,
        now=ingestion.now(),
        stale_after_seconds=container.settings.ingestion_stale_after,
    )
    return envelope(view, data_mode=view.valuation_data_mode)


# ----------------------------------------------------------------------------------------
# AI market intelligence (Phase 08). Read only: questions are asked through the operator CLI.
# ----------------------------------------------------------------------------------------

OutputId = OpportunityId


def _ai_repository(container: Container) -> AIRepository:
    if container.ai_repository is None:
        raise AppError(
            ErrorCode.SERVICE_UNAVAILABLE,
            "AI storage is not configured (DATABASE_URL is not set).",
            status_code=503,
        )
    return container.ai_repository


@router.get(
    "/ai/status",
    response_model=ApiResponse[AIStatusView],
    tags=["ai"],
    summary="Whether AI is on, where prompts go, daily caps and usage, anomaly detection",
    responses=_STORAGE_ERRORS,
)
async def get_ai_status(container: Container) -> ApiResponse[AIStatusView]:
    intelligence = container.intelligence
    usage = None
    if intelligence is not None and intelligence.enabled:
        usage = await _read_async(intelligence.usage_today)
    status = ai_status(
        container.settings,
        intelligence,
        container.anomalies,
        usage,
        storage_configured=container.ai_repository is not None,
    )
    return envelope(status)


async def _read_async[T](call: Callable[[], Awaitable[T]]) -> T:
    try:
        return await call()
    except SQLAlchemyError as exc:
        logger.warning("storage read failed", extra={"error_class": type(exc).__name__})
        raise AppError(
            ErrorCode.SERVICE_UNAVAILABLE, "AI storage is unavailable.", status_code=503
        ) from exc


@router.get(
    "/ai/outputs",
    response_model=ApiResponse[list[AIOutputView]],
    tags=["ai"],
    summary="Stored AI commentary and answers, newest first (rejected text is never returned)",
    responses=_STORAGE_ERRORS,
)
async def list_ai_outputs(
    container: Container,
    kind: OutputKind | None = None,
    include_rejected: bool = False,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> ApiResponse[list[AIOutputView]]:
    repository = _ai_repository(container)
    statuses = None if include_rejected else [OutputStatus.VERIFIED, OutputStatus.NOT_IN_DATA]
    items = await _read(lambda: repository.list_outputs(limit=limit, kind=kind, statuses=statuses))
    return envelope([output_view(item) for item in items])


@router.get(
    "/ai/outputs/{output_id}",
    response_model=ApiResponse[AIOutputView],
    tags=["ai"],
    summary="One AI output with its whole fact sheet and verification result",
    responses=_STORAGE_LOOKUP_ERRORS,
)
async def get_ai_output(output_id: OutputId, container: Container) -> ApiResponse[AIOutputView]:
    repository = _ai_repository(container)
    item = await _read(lambda: repository.get_output(output_id))
    if item is None:
        raise AppError(ErrorCode.NOT_FOUND, "Unknown AI output.", status_code=404)
    return envelope(output_view(item, all_facts=True), data_mode=item.sheet.data_mode)


@router.get(
    "/ai/anomalies",
    response_model=ApiResponse[list[AnomalyView]],
    tags=["ai"],
    summary="Statistically unusual hours (no model involved), newest first",
    responses=_STORAGE_ERRORS,
)
async def list_anomalies(
    container: Container,
    hours: Annotated[int, Query(ge=1, le=24 * 30)] = 72,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> ApiResponse[list[AnomalyView]]:
    repository = _ai_repository(container)
    provider = container.registry.active()
    since = container.ingestion.now() - timedelta(hours=hours)
    items = await _read(
        lambda: repository.list_anomalies(
            since=since, limit=limit, provider_id=provider.provider_id
        )
    )
    return envelope([anomaly_view(item) for item in items], data_mode=provider.data_mode)
