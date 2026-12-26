"""Builds the configured text model and the AI services from settings."""

from __future__ import annotations

import httpx

from app.core.config import AIProviderName, Settings
from app.database.session import Database
from app.domain.market import TradingPair
from app.domain.provider import DataMode
from app.providers.ai.base import TextModel
from app.providers.ai.ollama import OllamaModel
from app.providers.ai.openai import OpenAIModel
from app.services.ai.facts import FactSource
from app.services.ai.repository import AIRepository
from app.services.ai.service import (
    AIConfig,
    AnomalyConfig,
    AnomalyDetector,
    AnomalyService,
    IntelligenceService,
)
from app.services.ingestion.repository import IngestionRepository


def build_text_model(settings: Settings, client: httpx.AsyncClient) -> TextModel | None:
    """The configured model, or None when AI is off. Never a cloud model unless chosen."""

    if not settings.ai_enabled or settings.ai_model is None:
        return None
    timeout = settings.ai_request_timeout_seconds
    if settings.ai_provider is AIProviderName.OPENAI:
        key = settings.openai_api_key
        if key is None:
            return None
        return OpenAIModel(
            api_key=key, model=settings.ai_model, client=client, timeout_seconds=timeout
        )
    return OllamaModel(
        base_url=settings.ollama_base_url,
        model=settings.ai_model,
        client=client,
        timeout_seconds=timeout,
    )


def build_ai_client(
    settings: Settings, transport: httpx.AsyncBaseTransport | None = None
) -> httpx.AsyncClient | None:
    """A client for model calls only: separate from market data, no redirects followed."""

    if not settings.ai_enabled:
        return None
    return httpx.AsyncClient(transport=transport, follow_redirects=False)


def build_ai_services(
    settings: Settings,
    *,
    db: Database | None,
    client: httpx.AsyncClient | None,
    provider_id: str,
    data_mode: DataMode,
    pair: TradingPair,
) -> tuple[AIRepository | None, IntelligenceService, AnomalyService]:
    repository = AIRepository(db) if db is not None else None
    methods = tuple(settings.ingestion_payment_methods)
    facts: FactSource | None = None
    detector: AnomalyDetector | None = None
    anomaly_config = AnomalyConfig.from_settings(settings)
    if db is not None and repository is not None:
        ingestion = IngestionRepository(db)
        facts = FactSource(
            ingestion=ingestion,
            ai=repository,
            provider_id=provider_id,
            data_mode=data_mode,
            pair=pair,
            methods=methods,
            timezone=settings.app_timezone,
        )
        detector = AnomalyDetector(
            ingestion=ingestion,
            ai=repository,
            provider_id=provider_id,
            data_mode=data_mode,
            pair=pair,
            methods=methods,
            config=anomaly_config.detector,
            timezone=settings.app_timezone,
        )
    model = build_text_model(settings, client) if client is not None else None
    intelligence = IntelligenceService(
        AIConfig.from_settings(settings), model=model, store=repository, facts=facts
    )
    anomalies = AnomalyService(anomaly_config, detector=detector, repository=repository)
    return repository, intelligence, anomalies
