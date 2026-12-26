"""Application service container, created once per process in the FastAPI lifespan."""

from __future__ import annotations

from dataclasses import dataclass, field

import httpx

from app.core.config import Settings
from app.database.session import Database
from app.domain.reconciliation import ReconciliationRules
from app.services.ai.factory import build_ai_client, build_ai_services
from app.services.ai.repository import AIRepository
from app.services.ai.service import AnomalyService, IntelligenceService
from app.services.costs.repository import CostRepository
from app.services.costs.service import CostService
from app.services.health_records import make_health_recorder
from app.services.ingestion.repository import IngestionRepository
from app.services.ingestion.service import IngestionService, build_ingestion_service
from app.services.ledger.files import LedgerFileError, load_ledger_config
from app.services.ledger.repository import LedgerRepository
from app.services.markets import MarketService
from app.services.notifications.channel import TelegramChannel
from app.services.notifications.repository import NotificationRepository
from app.services.notifications.service import AlertService, build_alert_service
from app.services.opportunities.repository import OpportunityRepository
from app.services.opportunities.service import OpportunityService, build_opportunity_service
from app.services.provider_registry import ProviderRegistry, build_registry, configured_pairs
from app.services.simulation.paper import PaperTradingService, build_paper_service
from app.services.simulation.repository import SimulationRepository


@dataclass(slots=True)
class AppContainer:
    settings: Settings
    db: Database | None
    registry: ProviderRegistry
    markets: MarketService
    repository: IngestionRepository | None
    ingestion: IngestionService
    opportunity_repository: OpportunityRepository | None
    costs: CostService
    opportunities: OpportunityService
    alerts: AlertService
    simulation_repository: SimulationRepository | None
    #: Forward paper trading (Phase 06): simulated only, never an order.
    paper: PaperTradingService
    #: The operator's real books (Phase 07). Read only here: the API holds no encryption key and
    #: no exchange key; writes come from the operator CLI.
    ledger_repository: LedgerRepository | None = None
    reconciliation_rules: ReconciliationRules = field(default_factory=ReconciliationRules)
    #: Outbound client for the alert channel (separate from the market-data providers).
    alert_client: httpx.AsyncClient | None = None
    #: AI market intelligence (Phase 08). Nothing else depends on it: AI_ENABLED=false (the
    #: kill switch) leaves every other feature unchanged.
    intelligence: IntelligenceService | None = None
    anomalies: AnomalyService | None = None
    ai_repository: AIRepository | None = None
    #: Outbound client for model calls only (separate from market data and alerts).
    ai_client: httpx.AsyncClient | None = None

    async def start(self) -> None:
        await self.alerts.start()
        await self.opportunities.start()
        await self.paper.start()
        await self.ingestion.start()

    async def aclose(self) -> None:
        await self.ingestion.stop()
        if self.intelligence is not None:
            await self.intelligence.stop()
        await self.opportunities.stop()
        await self.paper.stop()
        await self.alerts.stop()
        if self.alert_client is not None:
            await self.alert_client.aclose()
        if self.ai_client is not None:
            await self.ai_client.aclose()
        await self.registry.aclose()
        if self.db is not None:
            self.db.dispose()


def build_container(
    settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None
) -> AppContainer:
    db: Database | None = None
    if settings.database_url is not None:
        db = Database(
            settings.database_url.get_secret_value(),
            connect_timeout_seconds=settings.database_connect_timeout_seconds,
            pool_size=settings.database_pool_size,
            max_overflow=settings.database_max_overflow,
        )
    registry = build_registry(
        settings,
        transport=transport,
        recorder=make_health_recorder(db) if db is not None else None,
    )
    markets = MarketService(registry, cache_seconds=settings.market_data_max_age_seconds)
    repository = IngestionRepository(db) if db is not None else None
    ingestion = build_ingestion_service(settings, registry, repository)
    # Costs come from the database only. Without one there are none, and no net figure.
    costs = CostService(
        CostRepository(db) if db is not None else None,
        timezone=settings.app_timezone,
        refresh_seconds=settings.ingestion_flush_interval_seconds,
    )
    opportunity_repository = OpportunityRepository(db) if db is not None else None
    opportunities = build_opportunity_service(settings, ingestion, opportunity_repository, costs)
    alert_client: httpx.AsyncClient | None = None
    channel: TelegramChannel | None = None
    token = settings.telegram_bot_token
    if settings.telegram_alerts_enabled and token is not None and settings.telegram_chat_id:
        alert_client = httpx.AsyncClient(transport=transport, follow_redirects=False)
        channel = TelegramChannel(
            token=token,
            chat_id=settings.telegram_chat_id,
            client=alert_client,
            timeout_seconds=settings.telegram_request_timeout_seconds,
        )
    alerts = build_alert_service(
        settings,
        channel=channel,
        repository=NotificationRepository(db) if db is not None else None,
        ingestion=ingestion,
        opportunities=opportunities,
    )
    simulation_repository = SimulationRepository(db) if db is not None else None
    paper = build_paper_service(settings, ingestion, costs, simulation_repository)
    active = registry.active()
    ai_client = build_ai_client(settings, transport)
    ai_repository, intelligence, anomalies = build_ai_services(
        settings,
        db=db,
        client=ai_client,
        provider_id=active.provider_id,
        data_mode=active.data_mode,
        pair=configured_pairs(settings)[0],
    )
    # Registered after the engine, alerts and paper trading: AI reads what they stored.
    if anomalies.enabled or intelligence.enabled:
        ingestion.add_cycle_listener(anomalies.on_cycle)
    if intelligence.enabled and settings.ai_commentary_interval_hours:
        ingestion.add_cycle_listener(intelligence.on_cycle)
    return AppContainer(
        ledger_repository=LedgerRepository(db) if db is not None else None,
        reconciliation_rules=reconciliation_rules(settings),
        settings=settings,
        db=db,
        registry=registry,
        markets=markets,
        repository=repository,
        ingestion=ingestion,
        opportunity_repository=opportunity_repository,
        costs=costs,
        opportunities=opportunities,
        alerts=alerts,
        simulation_repository=simulation_repository,
        paper=paper,
        alert_client=alert_client,
        intelligence=intelligence,
        anomalies=anomalies,
        ai_repository=ai_repository,
        ai_client=ai_client,
    )


def reconciliation_rules(settings: Settings) -> ReconciliationRules:
    """The [reconciliation] rules of LEDGER_CONFIG_FILE; the defaults without one.

    Fails closed: a configured file that cannot be read stops startup instead of silently
    reporting open items under other rules.
    """

    if settings.ledger_config_file is None:
        return ReconciliationRules(timezone=settings.app_timezone)
    try:
        return load_ledger_config(settings.ledger_config_file).reconciliation
    except LedgerFileError as exc:
        raise ValueError(f"LEDGER_CONFIG_FILE: {exc}") from exc
