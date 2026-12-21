"""Application service container, created once per process in the FastAPI lifespan."""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from app.core.config import Settings
from app.database.session import Database
from app.services.costs.repository import CostRepository
from app.services.costs.service import CostService
from app.services.health_records import make_health_recorder
from app.services.ingestion.repository import IngestionRepository
from app.services.ingestion.service import IngestionService, build_ingestion_service
from app.services.markets import MarketService
from app.services.opportunities.repository import OpportunityRepository
from app.services.opportunities.service import OpportunityService, build_opportunity_service
from app.services.provider_registry import ProviderRegistry, build_registry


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

    async def start(self) -> None:
        await self.opportunities.start()
        await self.ingestion.start()

    async def aclose(self) -> None:
        await self.ingestion.stop()
        await self.opportunities.stop()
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
    return AppContainer(
        settings=settings,
        db=db,
        registry=registry,
        markets=markets,
        repository=repository,
        ingestion=ingestion,
        opportunity_repository=opportunity_repository,
        costs=costs,
        opportunities=build_opportunity_service(settings, ingestion, opportunity_repository, costs),
    )
