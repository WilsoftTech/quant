"""Alert delivery service (Phase 05, docs/decisions/0015).

Listens to two sources, both in-process:

* **Opportunity lifecycle changes** (after every evaluation). An opportunity becomes a candidate
  when it reaches the trigger state (ACTIVE by default: confirmed by a second evaluation). The
  rules (domain/notification.py) decide once per opportunity; only a net-profitable one whose
  costs passed the gate can be announced. An "ended" message follows only an announced one.
* **Provider-alert transitions** (opened, resolved) from ingestion.

Messages go to a bounded in-memory queue. A single worker task sends them: it applies the
hourly cap and Telegram's per-chat limits, and retries retryable errors with backoff, a bounded
number of times. The hooks never wait for Telegram, so an outage cannot block ingestion or the
opportunity engine: messages fail, expire or are dropped (and recorded) instead.

Every decision (sent, suppressed and why, failed and why) is kept in memory and written to the
audit log on the ingestion flush schedule. Nothing here can act on a market: alerts inform.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Final

from anyio import to_thread

from app.core.config import Settings
from app.domain.ingestion import AlertCondition, AlertSeverity
from app.domain.notification import (
    AlertRules,
    DeliveryLimits,
    DeliveryRecord,
    DeliveryStatus,
    DigestFigures,
    NotificationKind,
    SuppressionReason,
    dedup_key,
    digest_due,
    digest_message,
    exempt_from_cap,
    hourly_cap_reached,
    in_quiet_hours,
    local_date,
    opportunity_ended_message,
    opportunity_new_message,
    opportunity_rule_failures,
    opportunity_title,
    payload_sha256,
    provider_alert_message,
    retry_delay_seconds,
    seconds_until_allowed,
)
from app.domain.opportunity_lifecycle import TrackedOpportunity
from app.domain.provider import DataMode
from app.services.ingestion.service import IngestionService
from app.services.notifications.channel import DeliveryError, NotificationChannel
from app.services.notifications.repository import NotificationRepository
from app.services.opportunities.service import OpportunityService

logger = logging.getLogger("app.notifications")

#: Decisions kept in memory (newest first in the API when there is no database).
RECENT_DECISIONS: Final = 200
#: Decision keys remembered for deduplication; the oldest are forgotten beyond this.
MAX_REMEMBERED_KEYS: Final = 10_000
#: Unwritten audit rows kept while the database is unreachable.
MAX_PENDING_RECORDS: Final = 2000
RETENTION_INTERVAL_SECONDS: Final = 3600

Clock = Callable[[], datetime]
Sleep = Callable[[float], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class NotificationConfig:
    enabled: bool
    rules: AlertRules
    limits: DeliveryLimits
    timezone: str
    stale_after_seconds: int
    digest_enabled: bool
    digest_hour: int
    retention_days: int
    flush_interval_seconds: int
    is_production: bool
    max_attempts: int = 3
    max_queue: int = 100
    #: An opportunity message not sent within this many seconds is dropped: it is out of date.
    opportunity_max_age_seconds: int = 300

    @classmethod
    def from_settings(cls, settings: Settings) -> NotificationConfig:
        return cls(
            enabled=settings.telegram_alerts_enabled,
            rules=AlertRules(
                opportunity_alerts=settings.alert_opportunity_alerts_enabled,
                provider_alerts=settings.alert_provider_alerts_enabled,
                require_confirmation=settings.alert_require_confirmation,
                min_net_return_ratio=settings.alert_min_net_return_ratio,
                min_net_profit=settings.alert_min_net_profit,
                min_size=settings.alert_min_size,
                min_merchant_score=settings.alert_min_merchant_score,
                rails=tuple(settings.alert_rails),
                quiet_hours_start=settings.alert_quiet_hours_start,
                quiet_hours_end=settings.alert_quiet_hours_end,
            ),
            limits=DeliveryLimits(max_per_hour=settings.telegram_max_messages_per_hour),
            timezone=settings.app_timezone,
            stale_after_seconds=settings.ingestion_stale_after,
            digest_enabled=settings.alert_daily_digest_enabled,
            digest_hour=settings.alert_daily_digest_hour,
            retention_days=settings.notification_retention_days,
            flush_interval_seconds=settings.ingestion_flush_interval_seconds,
            is_production=settings.is_production,
        )


@dataclass(frozen=True, slots=True)
class Outgoing:
    dedup_key: str
    kind: NotificationKind
    subject: str
    title: str
    text: str
    data_mode: DataMode | None
    silent: bool
    severity: AlertSeverity | None
    enqueued_at: datetime
    expires_at: datetime | None = None


@dataclass(slots=True)
class NotificationState:
    sent_total: int = 0
    suppressed_total: int = 0
    failed_total: int = 0
    last_sent_at: datetime | None = None
    last_failure_code: str | None = None
    last_failure_at: datetime | None = None
    last_flush_at: datetime | None = None
    last_flush_failed: bool = False
    dropped_records: int = 0
    last_retention_at: datetime | None = None
    last_digest_date: str | None = None
    recent: deque[DeliveryRecord] = field(default_factory=lambda: deque(maxlen=RECENT_DECISIONS))


class AlertService:
    def __init__(
        self,
        *,
        config: NotificationConfig,
        channel: NotificationChannel | None,
        repository: NotificationRepository | None,
        clock: Clock | None = None,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        if config.enabled and channel is None:
            raise ValueError("enabled alerts need a channel")
        self.config = config
        self._channel = channel
        self._repository = repository
        self._clock = clock or (lambda: datetime.now(UTC))
        self._sleep = sleep
        self._queue: asyncio.Queue[Outgoing] = asyncio.Queue(maxsize=config.max_queue)
        self._decided: OrderedDict[str, None] = OrderedDict()
        #: Opportunities whose "new" message was queued, and those for which it was sent.
        self._announced: set[str] = set()
        self._sent_new: set[str] = set()
        #: Request times in the last hour (every attempt counts towards Telegram's limits).
        self._attempts_at: deque[datetime] = deque()
        #: Times of messages sent in the last hour (the hourly cap).
        self._sent_at: deque[datetime] = deque()
        self._pending: list[DeliveryRecord] = []
        self._task: asyncio.Task[None] | None = None
        self.state = NotificationState()

    # --- read model --------------------------------------------------------------------
    @property
    def enabled(self) -> bool:
        return self.config.enabled

    @property
    def channel_id(self) -> str:
        return self._channel.channel_id if self._channel is not None else "telegram"

    @property
    def queue_depth(self) -> int:
        return self._queue.qsize()

    @property
    def pending_writes(self) -> int:
        return len(self._pending)

    def now(self) -> datetime:
        return self._clock()

    def quiet_now(self) -> bool:
        return in_quiet_hours(self.config.rules, self._clock(), self.config.timezone)

    def sent_last_hour(self) -> int:
        hour_ago = self._clock() - timedelta(hours=1)
        return sum(1 for t in self._sent_at if t > hour_ago)

    def unwritten(self) -> list[DeliveryRecord]:
        """Decisions waiting for the next flush."""

        return list(self._pending)

    def recent(self, *, limit: int, status: DeliveryStatus | None = None) -> list[DeliveryRecord]:
        items = [r for r in self.state.recent if status is None or r.status is status]
        return items[:limit]

    # --- lifecycle ---------------------------------------------------------------------
    async def start(self) -> None:
        if not self.config.enabled or self._task is not None:
            return
        self._task = asyncio.create_task(self._run(), name="alert-delivery")
        logger.info(
            "alert delivery started",
            extra={
                "channel": self.channel_id,
                "opportunity_alerts": self.config.rules.opportunity_alerts,
                "provider_alerts": self.config.rules.provider_alerts,
                "max_per_hour": self.config.limits.max_per_hour,
            },
        )

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        unsent = self._queue.qsize()
        while not self._queue.empty():
            item = self._queue.get_nowait()
            self._decide(item, DeliveryStatus.FAILED, reason="SHUTDOWN_UNSENT")
        if self._pending:
            await self.flush(force=True)
        if task is not None:
            logger.info("alert delivery stopped", extra={"unsent": unsent})

    async def _run(self) -> None:
        while True:
            item = await self._queue.get()
            try:
                await self._deliver(item)
            except asyncio.CancelledError:
                raise
            except Exception:  # the worker must survive any single-message bug
                logger.exception("alert delivery crashed", extra={"kind": item.kind.value})
            await self.flush()

    async def deliver_pending(self) -> int:
        """Send everything queued, in order (used by tests and the manual script)."""

        count = 0
        while not self._queue.empty():
            await self._deliver(self._queue.get_nowait())
            count += 1
        await self.flush()
        return count

    # --- inputs (never wait for the channel) -------------------------------------------
    async def on_opportunity_changes(self, items: Sequence[TrackedOpportunity]) -> None:
        if not self.config.enabled:
            return
        for item in items:
            if item.state.is_open:
                self._consider_new(item)
            elif item.id in self._announced:
                self._consider_ended(item)
        await self.flush()

    def _consider_new(self, item: TrackedOpportunity) -> None:
        rules = self.config.rules
        if item.state is not rules.trigger_state:
            return
        key = dedup_key(NotificationKind.OPPORTUNITY_NEW, item.id)
        if key in self._decided:
            return
        e = item.evaluation
        now = self._clock()
        outgoing = Outgoing(
            dedup_key=key,
            kind=NotificationKind.OPPORTUNITY_NEW,
            subject=item.id,
            title=opportunity_title(e),
            text=opportunity_new_message(
                item,
                timezone=self.config.timezone,
                stale_after_seconds=self.config.stale_after_seconds,
            ),
            data_mode=e.data_mode,
            silent=False,
            severity=None,
            enqueued_at=now,
            expires_at=now + timedelta(seconds=self.config.opportunity_max_age_seconds),
        )
        failures = opportunity_rule_failures(e, rules)
        if self._refuse_mock(e.data_mode):
            self._decide(outgoing, DeliveryStatus.SUPPRESSED, SuppressionReason.MOCK_IN_PRODUCTION)
        elif failures:
            self._decide(outgoing, DeliveryStatus.SUPPRESSED, failures[0])
        elif self.quiet_now():
            # Opportunities are time-critical: one held until morning would be worthless.
            self._decide(outgoing, DeliveryStatus.SUPPRESSED, SuppressionReason.QUIET_HOURS)
        elif self._enqueue(outgoing):
            self._announced.add(item.id)

    def _consider_ended(self, item: TrackedOpportunity) -> None:
        key = dedup_key(NotificationKind.OPPORTUNITY_ENDED, item.id)
        if key in self._decided:
            return
        outgoing = Outgoing(
            dedup_key=key,
            kind=NotificationKind.OPPORTUNITY_ENDED,
            subject=item.id,
            title=opportunity_title(item.evaluation),
            text=opportunity_ended_message(item, timezone=self.config.timezone),
            data_mode=item.evaluation.data_mode,
            silent=True,
            severity=None,
            enqueued_at=self._clock(),
        )
        if self.quiet_now():
            self._decide(outgoing, DeliveryStatus.SUPPRESSED, SuppressionReason.QUIET_HOURS)
        else:
            self._enqueue(outgoing)

    async def on_provider_alert(
        self,
        condition: AlertCondition,
        *,
        provider_id: str,
        data_mode: DataMode,
        at: datetime,
        opened: bool,
    ) -> None:
        if not self.config.enabled:
            return
        kind = (
            NotificationKind.PROVIDER_ALERT_OPENED
            if opened
            else NotificationKind.PROVIDER_ALERT_RESOLVED
        )
        subject = f"{provider_id}:{condition.alert_type.value}"[:64]
        critical = condition.severity is AlertSeverity.CRITICAL
        outgoing = Outgoing(
            dedup_key=dedup_key(kind, subject, at.isoformat()),
            kind=kind,
            subject=subject,
            title=f"{condition.alert_type.value} {'opened' if opened else 'resolved'}",
            text=provider_alert_message(
                condition,
                provider_id=provider_id,
                opened=opened,
                at=at,
                timezone=self.config.timezone,
                data_mode=data_mode,
            ),
            data_mode=data_mode,
            # In quiet hours only an outage (CRITICAL, opened) makes a sound.
            silent=self.quiet_now() and not (critical and opened),
            severity=condition.severity,
            enqueued_at=self._clock(),
        )
        if outgoing.dedup_key in self._decided:
            return
        if not self.config.rules.provider_alerts:
            self._decide(outgoing, DeliveryStatus.SUPPRESSED, SuppressionReason.PROVIDER_ALERTS_OFF)
        elif self._refuse_mock(data_mode):
            self._decide(outgoing, DeliveryStatus.SUPPRESSED, SuppressionReason.MOCK_IN_PRODUCTION)
        else:
            self._enqueue(outgoing)
        await self.flush()

    async def on_cycle(self) -> None:
        """Ingestion cycle listener: daily digest when due, then write and purge if due."""

        if not self.config.enabled:
            return
        await self._digest_if_due()
        await self.flush()

    def _refuse_mock(self, data_mode: DataMode | None) -> bool:
        return self.config.is_production and data_mode is DataMode.MOCK

    # --- digest ------------------------------------------------------------------------
    async def _digest_if_due(self) -> None:
        if not self.config.digest_enabled:
            return
        now = self._clock()
        tz = self.config.timezone
        if not digest_due(
            now,
            hour=self.config.digest_hour,
            timezone=tz,
            last_digest_date=self.state.last_digest_date,
        ):
            return
        today = local_date(now, tz)
        key = dedup_key(NotificationKind.DAILY_DIGEST, today)
        since = now - timedelta(hours=24)
        repository = self._repository
        figures: DigestFigures
        if repository is not None:
            try:
                if await to_thread.run_sync(repository.exists, key):
                    self.state.last_digest_date = today  # sent before a restart
                    return
                await self.flush(force=True)
                figures = await to_thread.run_sync(repository.figures_since, since)
            except Exception as exc:
                logger.error("digest figures failed", extra={"error_class": type(exc).__name__})
                return
        else:
            figures = _figures_from(self.state.recent, since)
        self.state.last_digest_date = today
        self._enqueue(
            Outgoing(
                dedup_key=key,
                kind=NotificationKind.DAILY_DIGEST,
                subject=today,
                title=f"Daily digest {today}",
                text=digest_message(figures, now=now, timezone=tz, data_mode=None),
                data_mode=None,
                silent=True,
                severity=None,
                enqueued_at=now,
            )
        )

    # --- queue and delivery ------------------------------------------------------------
    def _enqueue(self, item: Outgoing) -> bool:
        try:
            self._queue.put_nowait(item)
        except asyncio.QueueFull:
            self._decide(item, DeliveryStatus.SUPPRESSED, SuppressionReason.QUEUE_FULL)
            return False
        self._remember(item.dedup_key)
        return True

    async def _deliver(self, item: Outgoing) -> None:
        now = self._clock()
        if item.expires_at is not None and now > item.expires_at:
            self._decide(item, DeliveryStatus.SUPPRESSED, SuppressionReason.EXPIRED_IN_QUEUE)
            return
        if item.kind is NotificationKind.OPPORTUNITY_ENDED and item.subject not in self._sent_new:
            self._decide(item, DeliveryStatus.SUPPRESSED, SuppressionReason.NOT_ANNOUNCED)
            return
        self._forget_older_than(now - timedelta(hours=1))
        if not exempt_from_cap(item.kind, item.severity) and hourly_cap_reached(
            self._sent_at, now, self.config.limits
        ):
            self._decide(item, DeliveryStatus.SUPPRESSED, SuppressionReason.HOURLY_CAP)
            return
        channel = self._channel
        assert channel is not None  # enabled implies a channel (checked in __init__)
        attempt = 0
        while True:
            attempt += 1
            wait = seconds_until_allowed(list(self._attempts_at), self._clock(), self.config.limits)
            if wait > 0:
                await self._sleep(wait)
            self._attempts_at.append(self._clock())
            try:
                await channel.send(item.text, silent=item.silent)
            except DeliveryError as exc:
                if exc.retryable and attempt < self.config.max_attempts:
                    await self._sleep(retry_delay_seconds(attempt, exc.retry_after))
                    continue
                self._decide(
                    item,
                    DeliveryStatus.FAILED,
                    exc.code,
                    attempts=attempt,
                    http_status=exc.http_status,
                )
                return
            sent_at = self._clock()
            self._sent_at.append(sent_at)
            if item.kind is NotificationKind.OPPORTUNITY_NEW:
                self._sent_new.add(item.subject)
            self._decide(item, DeliveryStatus.SENT, attempts=attempt, sent_at=sent_at)
            return

    def _forget_older_than(self, cutoff: datetime) -> None:
        for times in (self._sent_at, self._attempts_at):
            while times and times[0] <= cutoff:
                times.popleft()

    def _remember(self, key: str) -> None:
        self._decided[key] = None
        while len(self._decided) > MAX_REMEMBERED_KEYS:
            self._decided.popitem(last=False)

    def _decide(
        self,
        item: Outgoing,
        status: DeliveryStatus,
        reason: str | None = None,
        *,
        attempts: int = 0,
        http_status: int | None = None,
        sent_at: datetime | None = None,
    ) -> None:
        self._remember(item.dedup_key)
        record = DeliveryRecord(
            dedup_key=item.dedup_key,
            channel=self.channel_id,
            kind=item.kind,
            status=status,
            reason=str(reason) if reason is not None else None,
            subject=item.subject,
            title=item.title[:200],
            data_mode=item.data_mode,
            payload_sha256=payload_sha256(item.text),
            attempts=attempts,
            http_status=http_status,
            decided_at=self._clock(),
            sent_at=sent_at,
        )
        state = self.state
        state.recent.appendleft(record)
        if status is DeliveryStatus.SENT:
            state.sent_total += 1
            state.last_sent_at = sent_at
        elif status is DeliveryStatus.FAILED:
            state.failed_total += 1
            state.last_failure_code = record.reason
            state.last_failure_at = record.decided_at
        else:
            state.suppressed_total += 1
        self._pending.append(record)
        overflow = len(self._pending) - MAX_PENDING_RECORDS
        if overflow > 0:
            del self._pending[:overflow]
            state.dropped_records += overflow
            logger.error(
                "alert audit buffer full; oldest rows dropped", extra={"dropped": overflow}
            )
        log = logger.warning if status is DeliveryStatus.FAILED else logger.info
        log(
            "alert decision",
            extra={
                "kind": item.kind.value,
                "status": status.value,
                "reason": record.reason,
                "subject": item.subject,
                "attempts": attempts,
                "http_status": http_status,
            },
        )

    # --- storage -----------------------------------------------------------------------
    def _flush_due(self, now: datetime) -> bool:
        if self.config.flush_interval_seconds == 0 or self.state.last_flush_at is None:
            return True
        elapsed = (now - self.state.last_flush_at).total_seconds()
        return elapsed >= self.config.flush_interval_seconds

    async def flush(self, *, force: bool = False) -> int:
        repository = self._repository
        now = self._clock()
        if repository is None or not self._pending or not (force or self._flush_due(now)):
            return 0
        batch = list(self._pending)
        written = 0
        try:
            for record in batch:
                if await to_thread.run_sync(repository.record, record):
                    written += 1
                self._pending.remove(record)
        except Exception as exc:
            self.state.last_flush_failed = True
            logger.error(
                "alert audit flush failed; keeping rows buffered",
                extra={"pending": len(self._pending), "error_class": type(exc).__name__},
            )
            return written
        self.state.last_flush_at = now
        self.state.last_flush_failed = False
        await self._purge_if_due(now)
        return written

    async def _purge_if_due(self, now: datetime) -> None:
        repository = self._repository
        last = self.state.last_retention_at
        if repository is None or (
            last is not None and (now - last).total_seconds() < RETENTION_INTERVAL_SECONDS
        ):
            return
        cutoff = now - timedelta(days=self.config.retention_days)
        try:
            await to_thread.run_sync(repository.purge, cutoff)
        except Exception as exc:
            logger.error("alert audit retention failed", extra={"error_class": type(exc).__name__})
            return
        self.state.last_retention_at = now


def _figures_from(
    records: Sequence[DeliveryRecord] | deque[DeliveryRecord], since: datetime
) -> DigestFigures:
    sent = failed = announced = opened = 0
    suppressed: dict[str, int] = {}
    for record in records:
        if record.decided_at < since or record.kind is NotificationKind.DAILY_DIGEST:
            continue
        if record.status is DeliveryStatus.SENT:
            sent += 1
            announced += record.kind is NotificationKind.OPPORTUNITY_NEW
            opened += record.kind is NotificationKind.PROVIDER_ALERT_OPENED
        elif record.status is DeliveryStatus.FAILED:
            failed += 1
        else:
            key = record.reason or "UNKNOWN"
            suppressed[key] = suppressed.get(key, 0) + 1
    return DigestFigures(
        since=since,
        sent=sent,
        failed=failed,
        suppressed=suppressed,
        opportunities_announced=announced,
        provider_alerts_opened=opened,
    )


def build_alert_service(
    settings: Settings,
    *,
    channel: NotificationChannel | None,
    repository: NotificationRepository | None,
    ingestion: IngestionService,
    opportunities: OpportunityService,
    clock: Clock | None = None,
    sleep: Sleep = asyncio.sleep,
) -> AlertService:
    service = AlertService(
        config=NotificationConfig.from_settings(settings),
        channel=channel,
        repository=repository,
        clock=clock,
        sleep=sleep,
    )
    if service.enabled:

        async def provider_alert(
            condition: AlertCondition, provider_id: str, mode: DataMode, at: datetime, opened: bool
        ) -> None:
            await service.on_provider_alert(
                condition, provider_id=provider_id, data_mode=mode, at=at, opened=opened
            )

        ingestion.add_alert_listener(provider_alert)
        opportunities.add_change_listener(service.on_opportunity_changes)
        ingestion.add_cycle_listener(service.on_cycle)
    return service
