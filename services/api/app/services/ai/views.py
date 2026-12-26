"""Response views of AI outputs and anomalies. Rejected model text is never returned."""

from __future__ import annotations

from app.core.config import AIProviderName, Settings
from app.domain.intelligence import NOT_IN_DATA_TEXT, Fact
from app.providers.ai.openai import OPENAI_HOST
from app.schemas.ai import (
    AIOutputView,
    AIStatusView,
    AnomalyView,
    FactView,
    SourceRef,
    VerificationView,
)
from app.services.ai.prompts import ANSWER_PROMPT_VERSION, COMMENTARY_PROMPT_VERSION
from app.services.ai.repository import OutputStatus, StoredAnomaly, StoredOutput, Usage
from app.services.ai.service import AnomalyService, IntelligenceService


def _source(ref: str) -> SourceRef:
    kind, _, ident = ref.partition(":")
    return SourceRef(ref=ref, kind=kind, id=ident)


def fact_view(fact: Fact) -> FactView:
    return FactView(
        id=fact.id,
        topic=fact.topic,
        label=fact.label,
        value=fact.value,
        unit=fact.unit,
        sources=[_source(s) for s in fact.sources],
    )


def output_view(item: StoredOutput, *, all_facts: bool = False) -> AIOutputView:
    text: str | None = None
    if item.status is OutputStatus.VERIFIED:
        text = item.output
    elif item.status is OutputStatus.NOT_IN_DATA:
        text = NOT_IN_DATA_TEXT
    v = item.verification
    cited = list(v.cited_fact_ids) if v is not None and item.status is OutputStatus.VERIFIED else []
    facts = item.sheet.facts if all_facts else [f for f in item.sheet.facts if f.id in cited]
    return AIOutputView(
        id=item.id,
        kind=item.kind,
        status=item.status,
        created_at=item.created_at,
        provider=item.provider,
        model=item.model,
        local=item.local,
        prompt_version=item.prompt_version,
        question=item.question,
        text=text,
        data_mode=item.sheet.data_mode,
        window_start=item.sheet.window_start,
        window_end=item.sheet.window_end,
        facts=[fact_view(f) for f in facts],
        cited_fact_ids=cited,
        verification=(
            VerificationView(
                status=v.status.value,
                reasons=list(v.reasons),
                invented_numbers=list(v.invented_numbers),
                miscited_numbers=list(v.miscited_numbers),
                unknown_citations=list(v.unknown_citations),
            )
            if v is not None
            else None
        ),
        error_code=item.error_code,
        input_tokens=item.input_tokens,
        output_tokens=item.output_tokens,
        latency_ms=item.latency_ms,
        model_called=item.model_called,
        fact_sheet_sha256=item.sheet_sha256,
    )


def anomaly_view(item: StoredAnomaly) -> AnomalyView:
    a = item.anomaly
    return AnomalyView(
        id=item.id,
        kind=a.kind,
        severity=a.severity,
        series=a.series,
        payment_method_id=a.payment_method_id,
        direction=a.direction,
        buy_method=a.buy_method,
        sell_method=a.sell_method,
        bucket_start=a.bucket_start,
        value=a.value,
        baseline_median=a.baseline_median,
        baseline_mad=a.baseline_mad,
        score=a.score,
        threshold=item.threshold,
        baseline_points=a.baseline_points,
        provider_id=item.provider_id,
        data_mode=item.data_mode,
        pair=item.pair,
        detected_at=item.detected_at,
    )


def ai_status(
    settings: Settings,
    intelligence: IntelligenceService | None,
    anomalies: AnomalyService | None,
    usage: Usage | None,
    *,
    storage_configured: bool,
) -> AIStatusView:
    openai = settings.ai_provider is AIProviderName.OPENAI
    destination = OPENAI_HOST if openai else settings.ollama_base_url.split("://", 1)[-1]
    if openai:
        sharing = (
            "Cloud: when enabled, aggregated market facts (no personal data, no advertiser "
            "identities, no balances) are sent to OpenAI with store=false."
        )
    else:
        sharing = "Local: prompts go to an Ollama server on this host or network only."
    return AIStatusView(
        enabled=intelligence is not None and intelligence.enabled,
        storage_configured=storage_configured,
        provider=settings.ai_provider.value,
        model=settings.ai_model,
        local=not openai,
        destination=destination,
        data_sharing=sharing,
        requests_today=usage.requests if usage else None,
        tokens_today=usage.tokens if usage else None,
        max_requests_per_day=settings.ai_max_requests_per_day,
        max_tokens_per_day=settings.ai_max_tokens_per_day,
        max_output_tokens=settings.ai_max_output_tokens,
        timeout_seconds=settings.ai_request_timeout_seconds,
        window_hours=settings.ai_window_hours,
        commentary_interval_hours=settings.ai_commentary_interval_hours,
        last_error=intelligence.state.last_error if intelligence else None,
        anomaly_detection_enabled=anomalies is not None and anomalies.enabled,
        anomaly_threshold=settings.anomaly_threshold,
        anomaly_baseline_days=settings.anomaly_baseline_days,
        last_detected_hour=anomalies.state.last_target if anomalies else None,
        prompt_versions=[COMMENTARY_PROMPT_VERSION, ANSWER_PROMPT_VERSION],
    )
