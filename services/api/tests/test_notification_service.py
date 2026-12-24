"""Phase 05 alert delivery: dedup, limits, retries, outages, quiet hours, digest.

The channel is a fake and the clock only moves when the service sleeps or a test advances it.
"""

from __future__ import annotations

import asyncio
from datetime import time, timedelta

import pytest

from app.domain.ingestion import AlertSeverity
from app.domain.notification import (
    SIMULATION_PREFIX,
    AlertRules,
    DeliveryLimits,
    DeliveryStatus,
    NotificationKind,
    SuppressionReason,
)
from app.domain.opportunity_lifecycle import OpportunityState
from app.domain.provider import DataMode
from app.services.ingestion.service import IngestionService
from app.services.notifications.channel import DeliveryError
from app.services.notifications.service import AlertService
from tests.notification_helpers import Clock, FakeChannel, condition, ended, service, tracked
from tests.opportunity_helpers import ScriptedProvider
from tests.test_ingestion_service import FakeClock

pytestmark = pytest.mark.anyio

RETRYABLE = DeliveryError("TELEGRAM_UNAVAILABLE", retryable=True, http_status=502)
REJECTED = DeliveryError("TELEGRAM_REJECTED", retryable=False, http_status=400)


def _id(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


def _reasons(alerts_records: list[object]) -> list[str | None]:
    return [getattr(r, "reason", None) for r in alerts_records]


async def test_one_qualifying_opportunity_gives_one_new_and_one_ended_message() -> None:
    alerts, channel, _ = service()
    detected = tracked(state=OpportunityState.DETECTED)
    active = tracked(state=OpportunityState.ACTIVE)

    await alerts.on_opportunity_changes([detected])  # not yet confirmed: no message
    await alerts.on_opportunity_changes([active])
    await alerts.on_opportunity_changes([active])  # a later material change: no new message
    await alerts.deliver_pending()
    await alerts.on_opportunity_changes([ended(active)])
    await alerts.on_opportunity_changes([ended(active)])
    await alerts.deliver_pending()

    assert [text.splitlines()[0] for text, _ in channel.sent] == [
        "Opportunity: USDT/UGX MTNMobileMoney → MTNMobileMoney",
        "Opportunity ended: USDT/UGX MTNMobileMoney → MTNMobileMoney",
    ]
    assert [silent for _, silent in channel.sent] == [False, True]
    kinds = [(r.kind, r.status) for r in alerts.recent(limit=10)]
    assert kinds == [
        (NotificationKind.OPPORTUNITY_ENDED, DeliveryStatus.SENT),
        (NotificationKind.OPPORTUNITY_NEW, DeliveryStatus.SENT),
    ]


async def test_without_confirmation_a_detected_opportunity_is_announced() -> None:
    alerts, channel, _ = service(rules=AlertRules(require_confirmation=False))
    await alerts.on_opportunity_changes([tracked(state=OpportunityState.DETECTED)])
    await alerts.deliver_pending()
    assert len(channel.sent) == 1


async def test_a_suppressed_opportunity_produces_no_message_and_one_audit_row() -> None:
    alerts, channel, _ = service()
    gross = tracked(verified=False)  # costs not verified: the gate blocks a net figure
    await alerts.on_opportunity_changes([gross])
    await alerts.on_opportunity_changes([gross])
    await alerts.on_opportunity_changes([ended(gross)])
    await alerts.deliver_pending()
    assert channel.sent == []
    records = alerts.recent(limit=10)
    assert [(r.status, r.reason) for r in records] == [
        (DeliveryStatus.SUPPRESSED, SuppressionReason.NOT_NET_PROFITABLE.value)
    ]
    assert records[0].payload_sha256 is not None
    assert len(records[0].payload_sha256) == 64


async def test_burst_respects_the_hourly_cap_and_per_chat_spacing() -> None:
    clock = Clock()
    alerts, channel, _ = service(
        clock=clock, limits=DeliveryLimits(min_interval_seconds=3, max_per_hour=5), max_queue=100
    )
    await alerts.on_opportunity_changes([tracked(_id(n)) for n in range(30)])
    await alerts.deliver_pending()

    assert len(channel.sent) == 5
    gaps = [
        (b - a).total_seconds() for a, b in zip(channel.sent_at, channel.sent_at[1:], strict=False)
    ]
    assert all(gap >= 3 for gap in gaps)
    capped = [r for r in alerts.recent(limit=100) if r.reason == SuppressionReason.HOURLY_CAP]
    assert len(capped) == 25

    # An hour later the cap has room again.
    clock.advance(3600)
    await alerts.on_opportunity_changes([tracked(_id(99))])
    await alerts.deliver_pending()
    assert len(channel.sent) == 6


async def test_per_minute_limit_holds_under_a_burst() -> None:
    clock = Clock()
    alerts, channel, _ = service(
        clock=clock,
        limits=DeliveryLimits(min_interval_seconds=1, max_per_minute=20, max_per_hour=100),
    )
    await alerts.on_opportunity_changes([tracked(_id(n)) for n in range(45)])
    await alerts.deliver_pending()
    sent = channel.sent_at
    assert len(sent) == 45
    for i, start in enumerate(sent):
        in_window = [t for t in sent[i:] if t < start + timedelta(minutes=1)]
        assert len(in_window) <= 20


async def test_critical_provider_alerts_are_exempt_from_the_cap() -> None:
    alerts, channel, clock = service(limits=DeliveryLimits(max_per_hour=1))
    await alerts.on_opportunity_changes([tracked(_id(1))])
    await alerts.deliver_pending()
    await alerts.on_provider_alert(
        condition(AlertSeverity.WARNING),
        provider_id="binance",
        data_mode=DataMode.LIVE,
        at=clock(),
        opened=True,
    )
    await alerts.on_provider_alert(
        condition(AlertSeverity.CRITICAL),
        provider_id="binance",
        data_mode=DataMode.LIVE,
        at=clock(),
        opened=True,
    )
    await alerts.deliver_pending()
    heads = [text.splitlines()[0] for text, _ in channel.sent]
    assert heads[1] == "Alert (CRITICAL): PROVIDER_UNAVAILABLE on binance"
    assert len(heads) == 2
    assert SuppressionReason.HOURLY_CAP.value in _reasons(list(alerts.recent(limit=5)))


async def test_retryable_errors_are_retried_with_backoff_then_sent() -> None:
    clock = Clock()
    rate_limited = DeliveryError("TELEGRAM_RATE_LIMITED", retryable=True, retry_after=7)
    channel = FakeChannel([RETRYABLE, rate_limited], clock=clock)
    alerts, _, _ = service(channel, clock)
    await alerts.on_opportunity_changes([tracked()])
    await alerts.deliver_pending()
    assert channel.calls == 3
    assert len(channel.sent) == 1
    assert 2.0 in clock.slept
    assert 7.0 in clock.slept
    assert alerts.recent(limit=1)[0].attempts == 3


async def test_retries_are_bounded_and_the_failure_is_recorded() -> None:
    alerts, _, _ = service(FakeChannel(always=RETRYABLE))
    await alerts.on_opportunity_changes([tracked()])
    await alerts.deliver_pending()
    record = alerts.recent(limit=1)[0]
    assert (record.status, record.reason, record.attempts, record.http_status) == (
        DeliveryStatus.FAILED,
        "TELEGRAM_UNAVAILABLE",
        3,
        502,
    )
    assert alerts.state.last_failure_code == "TELEGRAM_UNAVAILABLE"


async def test_non_retryable_errors_are_not_retried() -> None:
    alerts, channel, _ = service(FakeChannel([REJECTED]))
    await alerts.on_opportunity_changes([tracked()])
    await alerts.deliver_pending()
    assert channel.calls == 1
    assert alerts.recent(limit=1)[0].reason == "TELEGRAM_REJECTED"


async def test_an_end_is_not_sent_when_its_start_never_was() -> None:
    alerts, channel, _ = service(FakeChannel([REJECTED]))
    item = tracked()
    await alerts.on_opportunity_changes([item])
    await alerts.on_opportunity_changes([ended(item)])
    await alerts.deliver_pending()
    assert channel.sent == []
    assert alerts.recent(limit=1)[0].reason == SuppressionReason.NOT_ANNOUNCED.value


async def test_an_outage_never_blocks_the_hooks() -> None:
    """Telegram hangs: the engine's hooks still return at once, and the queue absorbs (then
    refuses) messages instead of waiting."""

    hang = asyncio.Event()

    async def never() -> None:
        await hang.wait()

    channel = FakeChannel(on_send=never)
    alerts, _, clock = service(channel, max_queue=3)
    await alerts.start()
    try:
        async with asyncio.timeout(1):
            for n in range(10):
                await alerts.on_opportunity_changes([tracked(_id(n))])
                await alerts.on_provider_alert(
                    condition(),
                    provider_id="binance",
                    data_mode=DataMode.LIVE,
                    at=clock() + timedelta(seconds=n),
                    opened=True,
                )
                await asyncio.sleep(0)
        full = [r for r in alerts.recent(limit=100) if r.reason == SuppressionReason.QUEUE_FULL]
        assert len(full) >= 10
    finally:
        await alerts.stop()
    assert channel.sent == []
    assert any(r.reason == "SHUTDOWN_UNSENT" for r in alerts.recent(limit=100))


async def test_opportunity_messages_expire_in_the_queue() -> None:
    alerts, channel, clock = service()
    await alerts.on_opportunity_changes([tracked()])
    clock.advance(301)
    await alerts.deliver_pending()
    assert channel.sent == []
    assert alerts.recent(limit=1)[0].reason == SuppressionReason.EXPIRED_IN_QUEUE.value


async def test_quiet_hours_suppress_opportunities_and_silence_warnings() -> None:
    # T0 is 15:00 in Kampala.
    rules = AlertRules(quiet_hours_start=time(14, 0), quiet_hours_end=time(16, 0))
    alerts, channel, clock = service(rules=rules)
    assert alerts.quiet_now()
    await alerts.on_opportunity_changes([tracked()])
    for severity in (AlertSeverity.WARNING, AlertSeverity.CRITICAL):
        await alerts.on_provider_alert(
            condition(severity),
            provider_id="binance",
            data_mode=DataMode.LIVE,
            at=clock(),
            opened=True,
        )
    await alerts.on_provider_alert(
        condition(AlertSeverity.CRITICAL),
        provider_id="binance",
        data_mode=DataMode.LIVE,
        at=clock() + timedelta(minutes=5),
        opened=False,
    )
    await alerts.deliver_pending()
    assert [(text.splitlines()[0], silent) for text, silent in channel.sent] == [
        ("Alert (WARNING): PROVIDER_RATE_LIMITED on binance", True),
        ("Alert (CRITICAL): PROVIDER_UNAVAILABLE on binance", False),  # an outage still rings
        ("Resolved: PROVIDER_UNAVAILABLE on binance", True),
    ]
    assert SuppressionReason.QUIET_HOURS.value in _reasons(list(alerts.recent(limit=10)))


async def test_provider_transitions_are_deduplicated() -> None:
    alerts, channel, clock = service()
    for _ in range(3):
        await alerts.on_provider_alert(
            condition(), provider_id="binance", data_mode=DataMode.LIVE, at=clock(), opened=True
        )
    await alerts.deliver_pending()
    assert len(channel.sent) == 1


async def test_mock_alerts_are_labelled_and_refused_in_production() -> None:
    alerts, channel, clock = service()
    await alerts.on_provider_alert(
        condition(), provider_id="mock", data_mode=DataMode.MOCK, at=clock(), opened=True
    )
    await alerts.deliver_pending()
    assert channel.sent[0][0].startswith(SIMULATION_PREFIX)

    production, channel, clock = service(is_production=True)
    await production.on_provider_alert(
        condition(), provider_id="mock", data_mode=DataMode.MOCK, at=clock(), opened=True
    )
    await production.on_opportunity_changes([tracked(verified=False, data_mode=DataMode.MOCK)])
    await production.deliver_pending()
    assert channel.sent == []
    assert {r.reason for r in production.recent(limit=5)} == {
        SuppressionReason.MOCK_IN_PRODUCTION.value
    }


async def test_switches_turn_kinds_off() -> None:
    alerts, channel, clock = service(
        rules=AlertRules(provider_alerts=False, opportunity_alerts=False)
    )
    await alerts.on_provider_alert(
        condition(), provider_id="binance", data_mode=DataMode.LIVE, at=clock(), opened=True
    )
    await alerts.on_opportunity_changes([tracked()])
    await alerts.deliver_pending()
    assert channel.sent == []
    assert {r.reason for r in alerts.recent(limit=5)} == {
        SuppressionReason.PROVIDER_ALERTS_OFF.value,
        SuppressionReason.OPPORTUNITY_ALERTS_OFF.value,
    }


async def test_disabled_alerts_do_nothing() -> None:
    alerts, channel, clock = service(enabled=False)
    await alerts.start()
    await alerts.on_opportunity_changes([tracked()])
    await alerts.on_provider_alert(
        condition(), provider_id="binance", data_mode=DataMode.LIVE, at=clock(), opened=True
    )
    await alerts.on_cycle()
    await alerts.stop()
    assert channel.calls == 0
    assert alerts.recent(limit=5) == []


async def test_daily_digest_goes_out_once_a_day() -> None:
    clock = Clock()  # 15:00 local, after the 08:00 digest hour
    alerts, channel, _ = service(clock=clock, digest_enabled=True, digest_hour=8)
    await alerts.on_opportunity_changes([tracked(verified=False)])
    await alerts.on_cycle()
    await alerts.on_cycle()
    await alerts.deliver_pending()
    assert len(channel.sent) == 1
    text, silent = channel.sent[0]
    assert text.startswith("Daily digest")
    assert silent
    assert "Suppressed: NOT_NET_PROFITABLE 1" in text

    clock.advance(24 * 3600)
    await alerts.on_cycle()
    await alerts.deliver_pending()
    assert len(channel.sent) == 2


# --- the real pipeline: ingestion -> opportunity engine -> alerts (production wiring) -------


def _pipeline(
    *, verified: bool
) -> tuple[ScriptedProvider, IngestionService, AlertService, FakeClock, FakeChannel]:
    from app.services.notifications.service import build_alert_service
    from tests.conftest import make_settings
    from tests.cost_helpers import verified_book
    from tests.test_opportunity_service import build, profitable_market

    provider, ingestion, engine, _, clock = build(cost=verified_book() if verified else None)
    profitable_market(provider)
    channel = FakeChannel()
    settings = make_settings(
        telegram_alerts_enabled=True,
        telegram_bot_token="123456789:AAFakeTokenForTestsOnly_abcdefghijklmnop",
        telegram_chat_id="-100123",
    )
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:  # the engine's fake clock moves, no real wait
        sleeps.append(seconds)
        clock.advance(seconds)

    alerts = build_alert_service(
        settings,
        channel=channel,
        repository=None,
        ingestion=ingestion,
        opportunities=engine,
        clock=clock,
        sleep=sleep,
    )
    return provider, ingestion, alerts, clock, channel


async def test_pipeline_announces_a_verified_opportunity_once_and_its_end() -> None:
    provider, ingestion, alerts, clock, channel = _pipeline(verified=True)
    await ingestion.run_cycle()  # DETECTED
    await alerts.deliver_pending()
    assert channel.sent == []
    clock.advance(60)
    await ingestion.run_cycle()  # ACTIVE: confirmed
    clock.advance(60)
    await ingestion.run_cycle()  # still ACTIVE: nothing new
    await alerts.deliver_pending()
    assert len(channel.sent) == 1
    text = channel.sent[0][0]
    assert "net profit" in text
    assert "nick-" not in text

    provider.script = {}  # both ads disappear
    clock.advance(60)
    await ingestion.run_cycle()
    await alerts.deliver_pending()
    assert len(channel.sent) == 2
    assert channel.sent[1][0].startswith("Opportunity ended")


async def test_pipeline_suppresses_gross_only_opportunities() -> None:
    _, ingestion, alerts, clock, channel = _pipeline(verified=False)
    for _ in range(3):
        await ingestion.run_cycle()
        clock.advance(60)
    await alerts.deliver_pending()
    assert channel.sent == []
    assert [r.reason for r in alerts.recent(limit=10)] == [
        SuppressionReason.NOT_NET_PROFITABLE.value
    ]


async def test_pipeline_delivers_provider_alerts_and_their_recovery() -> None:
    provider, ingestion, alerts, clock, channel = _pipeline(verified=False)
    provider.down = True
    for _ in range(3):  # the failure threshold
        await ingestion.run_cycle()
        clock.advance(60)
    provider.down = False
    await ingestion.run_cycle()
    await alerts.deliver_pending()
    heads = [text.splitlines()[0] for text, _ in channel.sent]
    assert "Alert (CRITICAL): PROVIDER_UNAVAILABLE on binance" in heads
    assert "Resolved: PROVIDER_UNAVAILABLE on binance" in heads


async def test_a_failing_alert_service_never_breaks_ingestion() -> None:
    provider, ingestion, alerts, clock, _ = _pipeline(verified=True)

    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("alert bug")

    # Inside the registered listeners, so both hooks raise on every call.
    alerts._consider_new = broken  # type: ignore[method-assign]
    alerts._enqueue = broken  # type: ignore[method-assign, assignment]
    alerts._decide = broken  # type: ignore[method-assign]
    provider.down = True
    for _ in range(4):
        report = await ingestion.run_cycle()
        clock.advance(60)
    assert report.attempted >= 1
    provider.down = False
    for _ in range(2):
        await ingestion.run_cycle()
        clock.advance(60)
    assert ingestion.state.cycles_completed == 6
    assert ingestion.state.active_alerts == {}  # opened and resolved despite the broken hook
