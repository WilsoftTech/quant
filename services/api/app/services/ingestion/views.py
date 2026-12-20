"""Read models: ingestion state and stored data rendered as API schemas."""

from __future__ import annotations

from app.domain.ingestion import AdvertisementRecord
from app.schemas.ingestion import (
    AdvertisementView,
    AlertView,
    HistoryPointView,
    IngestionStatus,
    LatestSnapshot,
    RetentionRun,
    RetentionView,
)
from app.services.ingestion.repository import HistoryPoint, StoredAlert
from app.services.ingestion.service import IngestionService, freshness_state_counts


def advertisement_view(ad: AdvertisementRecord) -> AdvertisementView:
    return AdvertisementView(
        rank=ad.rank,
        advertisement_id=ad.advertisement_id,
        price=ad.price,
        available_quantity=ad.available_quantity,
        min_limit=ad.min_limit,
        max_limit=ad.max_limit,
        limit_unit=ad.limit_unit,
        limit_unit_verified=ad.limit_unit_verified,
        payment_method_ids=list(ad.payment_method_ids),
        payment_window_minutes=ad.payment_window_minutes,
        advertiser_key=ad.advertiser_key,
        is_merchant=ad.is_merchant,
        month_order_count=ad.month_order_count,
        month_completion_ratio=ad.month_completion_ratio,
        positive_feedback_ratio=ad.positive_feedback_ratio,
    )


def latest_snapshots(service: IngestionService) -> list[LatestSnapshot]:
    """Newest result per market slice. A failure never replaces the last good data, but the
    failure is reported alongside it and freshness decays to STALE on its own."""

    views: list[LatestSnapshot] = []
    for state in service.latest():
        ok, attempt = state.last_ok, state.last_attempt
        source = ok or attempt
        query = state.query
        views.append(
            LatestSnapshot(
                key=query.key,
                pair=query.pair,
                direction=query.direction,
                payment_method_id=query.payment_method_id,
                provider_id=source.provider_id if source else service.provider_id,
                data_mode=source.data_mode if source else service.data_mode,
                freshness=service.freshness(ok),
                truncated_by_provider=ok.truncated_by_provider if ok else False,
                summary=ok.summary if ok else None,
                advertisements=[advertisement_view(ad) for ad in ok.advertisements] if ok else [],
                last_attempt_at=attempt.observed_at if attempt else None,
                last_attempt_status=attempt.status if attempt else None,
                last_error_code=attempt.error_code if attempt else None,
            )
        )
    return views


def ingestion_status(service: IngestionService, *, storage_configured: bool) -> IngestionStatus:
    config, state = service.config, service.state
    pair = service.queries[0].pair
    retention = state.last_retention
    return IngestionStatus(
        enabled=config.enabled,
        running=state.running,
        provider_id=service.provider_id,
        data_mode=service.data_mode,
        pair=pair,
        payment_method_ids=list(config.payment_method_ids),
        queries=len(service.queries),
        interval_seconds=config.interval_seconds,
        request_spacing_seconds=config.request_spacing_seconds,
        ads_per_query=config.ads_per_query,
        flush_interval_seconds=config.flush_interval_seconds,
        stale_after_seconds=config.stale_after_seconds,
        storage_configured=storage_configured,
        running_since=state.running_since,
        cycles_completed=state.cycles_completed,
        last_cycle_started_at=state.last_cycle_started_at,
        last_cycle_finished_at=state.last_cycle_finished_at,
        last_cycle_outcome=state.last_cycle_outcome,
        last_cycle_rate_limited=state.last_cycle_rate_limited,
        consecutive_failed_cycles=state.consecutive_failed_cycles,
        backoff_level=state.backoff_level,
        next_cycle_at=state.next_cycle_at,
        buffered_snapshots=service.buffered_snapshots,
        dropped_snapshots=state.dropped_snapshots,
        last_flush_at=state.last_flush_at,
        last_flush_failed=state.last_flush_failed,
        retention=RetentionView(
            advertisement_days=config.retention.advertisement_days,
            market_summary_days=config.retention.market_summary_days,
            health_check_days=config.retention.health_check_days,
            alert_days=config.retention.alert_days,
        ),
        last_retention=(
            RetentionRun(
                ran_at=state.last_retention_at,
                advertisements=retention.advertisements,
                market_snapshots=retention.market_snapshots,
                health_checks=retention.health_checks,
                alerts=retention.alerts,
            )
            if retention is not None and state.last_retention_at is not None
            else None
        ),
        freshness_counts={k.value: v for k, v in freshness_state_counts(service).items()},
        active_alerts=[
            AlertView(
                alert_type=alert_type,
                severity=active.condition.severity,
                message=active.condition.message,
                opened_at=active.opened_at,
                provider_id=service.provider_id,
            )
            for alert_type, active in state.active_alerts.items()
        ],
    )


def alert_view(alert: StoredAlert) -> AlertView:
    return AlertView(
        alert_type=alert.alert_type,
        severity=alert.severity,
        message=alert.message,
        opened_at=alert.opened_at,
        resolved_at=alert.resolved_at,
        provider_id=alert.provider_id,
    )


def history_point_view(point: HistoryPoint) -> HistoryPointView:
    return HistoryPointView(
        observed_at=point.observed_at,
        status=point.status,
        error_code=point.error_code,
        ad_count=point.ad_count,
        best_price=point.best_price,
        worst_price=point.worst_price,
        total_available_quantity=point.total_available_quantity,
        merchant_ad_count=point.merchant_ad_count,
    )
