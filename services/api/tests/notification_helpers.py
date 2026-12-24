"""Shared builders for Phase 05 alert tests. Every figure is fictitious."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

from app.domain.ingestion import AlertCondition, AlertSeverity, AlertType
from app.domain.notification import AlertRules, DeliveryLimits
from app.domain.opportunity import Evaluation, evaluate_cycle
from app.domain.opportunity_lifecycle import EndReason, OpportunityState, TrackedOpportunity
from app.domain.provider import DataMode, FreshnessState
from app.services.notifications.channel import DeliveryError, SendResult
from app.services.notifications.service import AlertService, NotificationConfig
from tests.cost_helpers import MTN, T0, no_costs, verified_costs
from tests.opportunity_helpers import PAIR, ad, buy_leg, sell_leg

BUY_KEY = "b" * 8 + "1" * 24
SELL_KEY = "c" * 8 + "2" * 24


def evaluation(
    *, verified: bool = True, data_mode: DataMode = DataMode.LIVE, sell_rail: str = MTN
) -> Evaluation:
    """Net profit 7,800 UGX on 740,000 paid (test_opportunity_domain's hand calculation)."""

    result = evaluate_cycle(
        buy_leg(ad("b1", price="3700", max_limit="200", key=BUY_KEY), MTN),
        sell_leg(ad("s1", price="3760", available="800", max_limit="300", key=SELL_KEY), sell_rail),
        pair=PAIR,
        provider_id="binance" if data_mode is DataMode.LIVE else "mock",
        data_mode=data_mode,
        freshness=FreshnessState.LIVE if data_mode is DataMode.LIVE else FreshnessState.MOCK,
        costs=verified_costs() if verified else no_costs(),
    )
    assert result is not None
    return result


def tracked(
    public_id: str = "00000000-0000-4000-8000-000000000001",
    *,
    state: OpportunityState = OpportunityState.ACTIVE,
    at: datetime = T0,
    **kwargs: Any,
) -> TrackedOpportunity:
    item = TrackedOpportunity(
        id=public_id,
        state=OpportunityState.DETECTED,
        evaluation=evaluation(**kwargs),
        detected_at=at,
        last_evaluated_at=at,
    )
    if state is OpportunityState.ACTIVE:
        item = item.model_copy(update={"state": state, "activated_at": at, "evaluations": 2})
    elif not state.is_open:
        item = item.model_copy(
            update={
                "state": state,
                "ended_at": at + timedelta(minutes=4),
                "end_reason": EndReason.AD_GONE
                if state is OpportunityState.EXPIRED
                else EndReason.NO_LONGER_QUALIFIES,
            }
        )
    return item


def ended(item: TrackedOpportunity, minutes: int = 4) -> TrackedOpportunity:
    return item.model_copy(
        update={
            "state": OpportunityState.EXPIRED,
            "ended_at": item.detected_at + timedelta(minutes=minutes),
            "end_reason": EndReason.AD_GONE,
        }
    )


def condition(severity: AlertSeverity = AlertSeverity.CRITICAL) -> AlertCondition:
    alert_type = (
        AlertType.PROVIDER_UNAVAILABLE
        if severity is AlertSeverity.CRITICAL
        else AlertType.PROVIDER_RATE_LIMITED
    )
    return AlertCondition(alert_type=alert_type, severity=severity, message="Provider failing.")


class Clock:
    """A clock that only moves when told to (or when the service sleeps)."""

    def __init__(self, start: datetime = T0) -> None:
        self.now = start
        self.slept: list[float] = []

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.advance(seconds)


class FakeChannel:
    """Records messages; ``errors`` are raised one per call, in order, before succeeding."""

    channel_id = "telegram"

    def __init__(
        self,
        errors: list[DeliveryError] | None = None,
        *,
        always: DeliveryError | None = None,
        on_send: Callable[[], Awaitable[None]] | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.errors = list(errors or [])
        self.always = always
        self.on_send = on_send
        self.clock = clock
        self.sent: list[tuple[str, bool]] = []
        self.sent_at: list[datetime] = []
        self.calls = 0

    async def send(self, text: str, *, silent: bool = False) -> SendResult:
        self.calls += 1
        if self.on_send is not None:
            await self.on_send()
        if self.always is not None:
            raise self.always
        if self.errors:
            raise self.errors.pop(0)
        self.sent.append((text, silent))
        if self.clock is not None:
            self.sent_at.append(self.clock())
        return SendResult(message_id=self.calls)


def config(**overrides: Any) -> NotificationConfig:
    values: dict[str, Any] = {
        "enabled": True,
        "rules": AlertRules(),
        "limits": DeliveryLimits(),
        "timezone": "Africa/Kampala",
        "stale_after_seconds": 180,
        "digest_enabled": False,
        "digest_hour": 8,
        "retention_days": 90,
        "flush_interval_seconds": 0,
        "is_production": False,
    }
    values.update(overrides)
    return NotificationConfig(**values)


def service(
    channel: FakeChannel | None = None, clock: Clock | None = None, **overrides: Any
) -> tuple[AlertService, FakeChannel, Clock]:
    clock = clock or Clock()
    channel = channel or FakeChannel(clock=clock)
    if channel.clock is None:
        channel.clock = clock
    alerts = AlertService(
        config=config(**overrides), channel=channel, repository=None, clock=clock, sleep=clock.sleep
    )
    return alerts, channel, clock
