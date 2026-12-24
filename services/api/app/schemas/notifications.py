"""API schemas for alert delivery (Phase 05).

Read only. The bot token and the chat id are never exposed: the API says whether they are
configured, nothing more. Decimals serialize as strings.
"""

from __future__ import annotations

from datetime import time
from decimal import Decimal

from pydantic import AwareDatetime, BaseModel, ConfigDict

from app.domain.notification import DeliveryRecord, DeliveryStatus, NotificationKind
from app.domain.opportunity_lifecycle import OpportunityState
from app.domain.provider import DataMode
from app.services.notifications.service import AlertService


class _Schema(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AlertRulesView(_Schema):
    opportunity_alerts: bool
    provider_alerts: bool
    #: The state at which an opportunity is announced (ACTIVE: confirmed by a second evaluation).
    trigger_state: OpportunityState
    #: Only NET_PROFITABLE opportunities, whose costs passed the gate, can be announced.
    requires_verified_net_profit: bool = True
    min_net_return_ratio: Decimal
    min_net_profit: Decimal
    min_size: Decimal
    min_merchant_score: Decimal
    #: Empty: every rail.
    rails: list[str]
    quiet_hours_start: time | None
    quiet_hours_end: time | None
    timezone: str


class DeliveryLimitsView(_Schema):
    min_interval_seconds: float
    max_per_minute: int
    max_per_hour: int
    max_attempts: int
    opportunity_max_age_seconds: int


class NotificationStatus(_Schema):
    enabled: bool
    channel: str
    #: Whether a bot token and a chat id are set. Their values are never returned.
    credentials_configured: bool
    rules: AlertRulesView
    limits: DeliveryLimitsView
    digest_enabled: bool
    digest_hour: int
    quiet_now: bool
    queue_depth: int
    sent_last_hour: int
    sent_total: int
    suppressed_total: int
    failed_total: int
    last_sent_at: AwareDatetime | None
    last_failure_code: str | None
    last_failure_at: AwareDatetime | None
    pending_writes: int
    last_flush_failed: bool
    retention_days: int
    generated_at: AwareDatetime


class DeliveryView(_Schema):
    kind: NotificationKind
    status: DeliveryStatus
    reason: str | None
    subject: str
    title: str
    channel: str
    data_mode: DataMode | None
    attempts: int
    http_status: int | None
    decided_at: AwareDatetime
    sent_at: AwareDatetime | None


def delivery_view(record: DeliveryRecord) -> DeliveryView:
    return DeliveryView(
        kind=record.kind,
        status=record.status,
        reason=record.reason,
        subject=record.subject,
        title=record.title,
        channel=record.channel,
        data_mode=record.data_mode,
        attempts=record.attempts,
        http_status=record.http_status,
        decided_at=record.decided_at,
        sent_at=record.sent_at,
    )


def notification_status(
    service: AlertService, *, credentials_configured: bool
) -> NotificationStatus:
    config = service.config
    rules = config.rules
    state = service.state
    return NotificationStatus(
        enabled=service.enabled,
        channel=service.channel_id,
        credentials_configured=credentials_configured,
        rules=AlertRulesView(
            opportunity_alerts=rules.opportunity_alerts,
            provider_alerts=rules.provider_alerts,
            trigger_state=rules.trigger_state,
            min_net_return_ratio=rules.min_net_return_ratio,
            min_net_profit=rules.min_net_profit,
            min_size=rules.min_size,
            min_merchant_score=rules.min_merchant_score,
            rails=list(rules.rails),
            quiet_hours_start=rules.quiet_hours_start,
            quiet_hours_end=rules.quiet_hours_end,
            timezone=config.timezone,
        ),
        limits=DeliveryLimitsView(
            min_interval_seconds=config.limits.min_interval_seconds,
            max_per_minute=config.limits.max_per_minute,
            max_per_hour=config.limits.max_per_hour,
            max_attempts=config.max_attempts,
            opportunity_max_age_seconds=config.opportunity_max_age_seconds,
        ),
        digest_enabled=config.digest_enabled,
        digest_hour=config.digest_hour,
        quiet_now=service.quiet_now(),
        queue_depth=service.queue_depth,
        sent_last_hour=service.sent_last_hour(),
        sent_total=state.sent_total,
        suppressed_total=state.suppressed_total,
        failed_total=state.failed_total,
        last_sent_at=state.last_sent_at,
        last_failure_code=state.last_failure_code,
        last_failure_at=state.last_failure_at,
        pending_writes=service.pending_writes,
        last_flush_failed=state.last_flush_failed,
        retention_days=config.retention_days,
        generated_at=service.now(),
    )
