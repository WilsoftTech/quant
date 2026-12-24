"""In-process market-data ingestion (Phase 02, docs/decisions/0007).

One asyncio task inside the API process polls the active provider for every planned
(pair, payment method, direction) query:

* **Request budget.** Queries run one at a time, ``INGESTION_REQUEST_SPACING_SECONDS`` apart.
  Each query runs at most once per ``INGESTION_INTERVAL_SECONDS`` (>= 30 s).
* **Fail fast.** A retryable provider error (rate limit, block, timeout, 5xx) ends the cycle
  at once: the remaining queries are not sent. Non-retryable errors (an invalid payload for
  one query) are recorded and the cycle continues.
* **Backoff.** A fully failed or rate-limited cycle raises the backoff level: the next cycle
  waits ``interval * 2**level`` (capped, jittered). Any successful, unthrottled cycle resets it.
* **No substitution.** A failure is stored as a FAILED snapshot with its error code. Mock data
  is never used in place of a live provider.
* **Storage.** Snapshots are buffered and written every cycle, or in batches every
  ``INGESTION_FLUSH_INTERVAL_SECONDS`` so a serverless database can scale to zero. The newest
  result per query is always served from memory. Retention runs hourly, after a flush.
* **Alerts.** Open/resolve transitions (unavailable, rate limited, stale) are persisted at
  once, logged and passed to alert listeners (Phase 05 delivers them to Telegram).

The service is single-instance by design: run the API with one worker while ingestion is on.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Final

from anyio import to_thread

from app.core.config import Settings
from app.domain.ingestion import (
    AlertCondition,
    AlertSeverity,
    AlertType,
    CycleOutcome,
    IngestionQuery,
    SnapshotRecord,
    SnapshotStatus,
    cycle_outcome,
    evaluate_alerts,
    failed_snapshot,
    is_stale,
    next_delay_seconds,
    plan_queries,
    successful_snapshot,
)
from app.domain.provider import DataFreshness, DataMode, FreshnessState
from app.providers.errors import ProviderError, ProviderRateLimitedError
from app.services.ingestion.repository import (
    IngestionRepository,
    PurgeResult,
    RetentionPolicy,
)
from app.services.provider_registry import ProviderRegistry, configured_pairs

logger = logging.getLogger("app.ingestion")

#: Snapshots kept in memory while the database is unreachable; the oldest are dropped beyond.
MAX_BUFFERED_SNAPSHOTS: Final = 5000
#: Retention runs at most this often (seconds), right after a successful flush.
RETENTION_INTERVAL_SECONDS: Final = 3600
#: Time allowed for the final flush when the service stops.
STOP_FLUSH_TIMEOUT_SECONDS: Final = 15

Clock = Callable[[], datetime]
Sleep = Callable[[float], Awaitable[None]]
#: Called after every cycle (successful or not), e.g. by the opportunity engine (Phase 03).
CycleListener = Callable[[], Awaitable[None]]
#: Called on every alert transition: (condition, provider id, data mode, time, opened).
AlertListener = Callable[[AlertCondition, str, DataMode, datetime, bool], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class IngestionConfig:
    enabled: bool
    interval_seconds: int
    payment_method_ids: tuple[str, ...]
    ads_per_query: int
    request_spacing_seconds: float
    max_backoff_seconds: int
    flush_interval_seconds: int
    stale_after_seconds: int
    failure_threshold: int
    retention: RetentionPolicy

    @classmethod
    def from_settings(cls, settings: Settings) -> IngestionConfig:
        return cls(
            enabled=settings.ingestion_enabled,
            interval_seconds=settings.ingestion_interval_seconds,
            payment_method_ids=tuple(settings.ingestion_payment_methods),
            ads_per_query=settings.ingestion_ads_per_query,
            request_spacing_seconds=settings.ingestion_request_spacing_seconds,
            max_backoff_seconds=settings.ingestion_max_backoff_seconds,
            flush_interval_seconds=settings.ingestion_flush_interval_seconds,
            stale_after_seconds=settings.ingestion_stale_after,
            failure_threshold=settings.ingestion_alert_failure_threshold,
            retention=RetentionPolicy(
                advertisement_days=settings.advertisement_retention_days,
                market_summary_days=settings.market_summary_retention_days,
                health_check_days=settings.health_check_retention_days,
                alert_days=settings.alert_retention_days,
            ),
        )


@dataclass(slots=True)
class QueryState:
    """Newest results for one query, kept in memory."""

    query: IngestionQuery
    last_ok: SnapshotRecord | None = None
    last_attempt: SnapshotRecord | None = None


@dataclass(frozen=True, slots=True)
class ActiveAlert:
    condition: AlertCondition
    opened_at: datetime


@dataclass(slots=True)
class IngestionState:
    running: bool = False
    running_since: datetime | None = None
    cycles_completed: int = 0
    last_cycle_started_at: datetime | None = None
    last_cycle_finished_at: datetime | None = None
    last_cycle_outcome: CycleOutcome | None = None
    last_cycle_rate_limited: bool = False
    consecutive_failed_cycles: int = 0
    backoff_level: int = 0
    next_cycle_at: datetime | None = None
    last_flush_at: datetime | None = None
    last_flush_failed: bool = False
    dropped_snapshots: int = 0
    last_retention_at: datetime | None = None
    last_retention: PurgeResult | None = None
    active_alerts: dict[AlertType, ActiveAlert] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class CycleReport:
    outcome: CycleOutcome
    attempted: int
    succeeded: int
    rate_limited: bool
    error_codes: tuple[str, ...]


def _system_random() -> float:
    return secrets.SystemRandom().random()


class IngestionService:
    def __init__(
        self,
        *,
        config: IngestionConfig,
        registry: ProviderRegistry,
        repository: IngestionRepository | None,
        queries: tuple[IngestionQuery, ...],
        pseudonym_key: bytes,
        clock: Clock | None = None,
        sleep: Sleep = asyncio.sleep,
        random: Callable[[], float] = _system_random,
    ) -> None:
        if config.enabled and (repository is None or not pseudonym_key):
            raise ValueError("enabled ingestion needs a repository and a pseudonymization key")
        self.config = config
        self._registry = registry
        self._repository = repository
        self._queries = queries
        self._key = pseudonym_key
        self._clock = clock or (lambda: datetime.now(UTC))
        self._sleep = sleep
        self._random = random
        self._latest: dict[str, QueryState] = {q.key: QueryState(q) for q in queries}
        self._buffer: list[SnapshotRecord] = []
        self._task: asyncio.Task[None] | None = None
        self._cycle_lock = asyncio.Lock()
        self._listeners: list[CycleListener] = []
        self._alert_listeners: list[AlertListener] = []
        self.state = IngestionState()

    def add_cycle_listener(self, listener: CycleListener) -> None:
        """Run ``listener`` after every cycle. A failing listener never stops ingestion."""

        self._listeners.append(listener)

    def add_alert_listener(self, listener: AlertListener) -> None:
        """Run ``listener`` on every alert open/resolve transition (Phase 05 delivery). A failing
        listener never stops ingestion or the alert's storage."""

        self._alert_listeners.append(listener)

    # --- read model --------------------------------------------------------------------
    @property
    def queries(self) -> tuple[IngestionQuery, ...]:
        return self._queries

    @property
    def provider_id(self) -> str:
        return self._registry.active_id

    @property
    def data_mode(self) -> DataMode:
        return self._registry.active().data_mode

    def now(self) -> datetime:
        return self._clock()

    @property
    def buffered_snapshots(self) -> int:
        return len(self._buffer)

    def latest(self) -> list[QueryState]:
        return [self._latest[q.key] for q in self._queries]

    def freshness(self, record: SnapshotRecord | None) -> DataFreshness:
        """Freshness of a stored result, evaluated now. MOCK data is never LIVE or STALE."""

        if record is None:
            return DataFreshness.unavailable()
        if record.data_mode is DataMode.MOCK:
            return DataFreshness.mock(record.observed_at)
        return DataFreshness.live(record.observed_at, self.config.stale_after_seconds).evaluated_at(
            self._clock()
        )

    # --- lifecycle ---------------------------------------------------------------------
    async def start(self) -> None:
        if not self.config.enabled or self._task is not None:
            return
        now = self._clock()
        self.state.running = True
        self.state.running_since = now
        await self._restore_open_alerts()
        self._task = asyncio.create_task(self._run(), name="market-data-ingestion")
        logger.info(
            "ingestion started",
            extra={
                "provider": self.provider_id,
                "queries": len(self._queries),
                "interval_seconds": self.config.interval_seconds,
                "flush_interval_seconds": self.config.flush_interval_seconds,
            },
        )

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if self.state.running:
            self.state.running = False
            self.state.next_cycle_at = None
            if self._buffer:
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(STOP_FLUSH_TIMEOUT_SECONDS):
                        await self.flush(force=True)
            logger.info(
                "ingestion stopped",
                extra={"provider": self.provider_id, "unflushed": len(self._buffer)},
            )

    async def _run(self) -> None:
        while True:
            try:
                await self.run_cycle()
            except asyncio.CancelledError:
                raise
            except Exception:  # the loop must survive any single-cycle bug
                logger.exception("ingestion cycle crashed", extra={"provider": self.provider_id})
                self.state.consecutive_failed_cycles += 1
                self.state.backoff_level += 1
            delay = next_delay_seconds(
                interval=self.config.interval_seconds,
                backoff_level=self.state.backoff_level,
                max_backoff=self.config.max_backoff_seconds,
                jitter=self._random(),
            )
            self.state.next_cycle_at = self._clock() + timedelta(seconds=delay)
            await self._sleep(delay)

    # --- one cycle ---------------------------------------------------------------------
    async def run_cycle(self) -> CycleReport:
        """Poll every planned query once, then store, flush, alert and purge as due."""

        async with self._cycle_lock:
            started = self._clock()
            if self.state.running_since is None:
                self.state.running_since = started
            self.state.last_cycle_started_at = started
            provider = self._registry.active()
            records: list[SnapshotRecord] = []
            rate_limited = False

            for index, query in enumerate(self._queries):
                if index:
                    await self._sleep(self.config.request_spacing_seconds)
                begun = time.perf_counter()
                try:
                    page = await provider.get_advertisements(
                        query.to_advertisement_query(self.config.ads_per_query)
                    )
                except ProviderError as exc:
                    records.append(
                        failed_snapshot(
                            query,
                            provider_id=provider.provider_id,
                            data_mode=provider.data_mode,
                            observed_at=self._clock(),
                            latency_ms=_elapsed_ms(begun),
                            error_code=exc.code,
                        )
                    )
                    rate_limited = rate_limited or isinstance(exc, ProviderRateLimitedError)
                    if exc.retryable:
                        logger.warning(
                            "ingestion cycle aborted after a retryable provider error",
                            extra={"provider": provider.provider_id, "error_class": exc.code},
                        )
                        break
                    continue
                records.append(
                    successful_snapshot(
                        query,
                        page,
                        provider_id=provider.provider_id,
                        data_mode=provider.data_mode,
                        observed_at=page.freshness.observed_at or self._clock(),
                        latency_ms=_elapsed_ms(begun),
                        pseudonym_key=self._key,
                    )
                )

            report = self._complete_cycle(records, rate_limited)
            await self._store(records)
            await self._update_alerts()
            await self._notify_listeners()
            # Counted last: a reader that sees the cycle as completed also sees it stored.
            self.state.last_cycle_finished_at = self._clock()
            self.state.cycles_completed += 1
        return report

    async def _notify_listeners(self) -> None:
        for listener in self._listeners:
            try:
                await listener()
            except Exception:
                logger.exception("ingestion cycle listener failed")

    def _complete_cycle(self, records: list[SnapshotRecord], rate_limited: bool) -> CycleReport:
        for record in records:
            query_state = self._latest[record.query.key]
            query_state.last_attempt = record
            if record.status is SnapshotStatus.OK:
                query_state.last_ok = record
        succeeded = sum(1 for r in records if r.status is SnapshotStatus.OK)
        outcome = cycle_outcome(succeeded, len(self._queries))
        state = self.state
        state.last_cycle_outcome = outcome
        state.last_cycle_rate_limited = rate_limited
        failed = outcome is CycleOutcome.FAILED
        state.consecutive_failed_cycles = state.consecutive_failed_cycles + 1 if failed else 0
        state.backoff_level = state.backoff_level + 1 if failed or rate_limited else 0
        error_codes = tuple(sorted({r.error_code for r in records if r.error_code}))
        log = logger.info if outcome is CycleOutcome.SUCCESS else logger.warning
        log(
            "ingestion cycle finished",
            extra={
                "provider": self.provider_id,
                "outcome": outcome.value,
                "attempted": len(records),
                "succeeded": succeeded,
                "planned": len(self._queries),
                "rate_limited": rate_limited,
                "error_codes": list(error_codes),
                "backoff_level": state.backoff_level,
            },
        )
        return CycleReport(
            outcome=outcome,
            attempted=len(records),
            succeeded=succeeded,
            rate_limited=rate_limited,
            error_codes=error_codes,
        )

    # --- storage -----------------------------------------------------------------------
    async def _store(self, records: list[SnapshotRecord]) -> None:
        self._buffer.extend(records)
        overflow = len(self._buffer) - MAX_BUFFERED_SNAPSHOTS
        if overflow > 0:
            del self._buffer[:overflow]
            self.state.dropped_snapshots += overflow
            logger.error(
                "snapshot buffer full; oldest snapshots dropped", extra={"dropped": overflow}
            )
        await self.flush()

    def _flush_due(self, now: datetime) -> bool:
        if self.config.flush_interval_seconds == 0 or self.state.last_flush_at is None:
            return True
        elapsed = (now - self.state.last_flush_at).total_seconds()
        return elapsed >= self.config.flush_interval_seconds

    async def flush(self, *, force: bool = False) -> int:
        """Write buffered snapshots if due (or forced). Retention follows a successful flush."""

        repository = self._repository
        now = self._clock()
        if repository is None or not self._buffer or not (force or self._flush_due(now)):
            return 0
        batch = list(self._buffer)
        try:
            written = await to_thread.run_sync(repository.insert_snapshots, batch)
        except Exception as exc:
            self.state.last_flush_failed = True
            logger.error(
                "snapshot flush failed; keeping snapshots buffered",
                extra={"buffered": len(self._buffer), "error_class": type(exc).__name__},
            )
            return 0
        del self._buffer[: len(batch)]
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
        try:
            result = await to_thread.run_sync(repository.purge, now, self.config.retention)
        except Exception as exc:
            logger.error("retention purge failed", extra={"error_class": type(exc).__name__})
            return
        self.state.last_retention_at = now
        self.state.last_retention = result
        logger.info(
            "retention purge finished",
            extra={
                "advertisements": result.advertisements,
                "market_snapshots": result.market_snapshots,
                "health_checks": result.health_checks,
                "alerts": result.alerts,
            },
        )

    # --- alerts ------------------------------------------------------------------------
    async def _restore_open_alerts(self) -> None:
        """Adopt alerts left open by a previous process so they can be resolved."""

        if self._repository is None:
            return
        try:
            stored = await to_thread.run_sync(self._repository.open_alerts, self.provider_id)
        except Exception as exc:
            logger.error("could not load open alerts", extra={"error_class": type(exc).__name__})
            return
        for alert in stored:
            self.state.active_alerts[alert.alert_type] = ActiveAlert(
                condition=AlertCondition(
                    alert_type=alert.alert_type, severity=alert.severity, message=alert.message
                ),
                opened_at=alert.opened_at,
            )

    async def _update_alerts(self) -> None:
        now = self._clock()
        running_since = self.state.running_since or now
        stale = sum(
            1
            for query_state in self._latest.values()
            if is_stale(
                query_state.last_ok.observed_at if query_state.last_ok else None,
                now=now,
                running_since=running_since,
                stale_after=self.config.stale_after_seconds,
            )
        )
        desired = evaluate_alerts(
            consecutive_failed_cycles=self.state.consecutive_failed_cycles,
            failure_threshold=self.config.failure_threshold,
            rate_limited=self.state.last_cycle_rate_limited,
            stale_queries=stale,
            total_queries=len(self._queries),
            stale_after_seconds=self.config.stale_after_seconds,
        )
        active = self.state.active_alerts
        for alert_type, condition in desired.items():
            if alert_type not in active:
                active[alert_type] = ActiveAlert(condition=condition, opened_at=now)
                await self._persist_alert(condition, now, opened=True)
        for alert_type in [t for t in active if t not in desired]:
            condition = active.pop(alert_type).condition
            await self._persist_alert(condition, now, opened=False)

    async def _persist_alert(
        self, condition: AlertCondition, at: datetime, *, opened: bool
    ) -> None:
        extra = {
            "provider": self.provider_id,
            "alert_type": condition.alert_type.value,
            "severity": condition.severity.value,
            "alert_message": condition.message,
        }
        if opened:
            log = logger.error if condition.severity is AlertSeverity.CRITICAL else logger.warning
            log("alert opened", extra=extra)
        else:
            logger.info("alert resolved", extra=extra)
        for listener in self._alert_listeners:
            try:
                await listener(condition, self.provider_id, self.data_mode, at, opened)
            except Exception:
                logger.exception("alert listener failed", extra=extra)
        repository = self._repository
        if repository is None:
            return
        try:
            if opened:
                await to_thread.run_sync(repository.open_alert, self.provider_id, condition, at)
            else:
                await to_thread.run_sync(
                    repository.resolve_alert, self.provider_id, condition.alert_type, at
                )
        except Exception as exc:
            logger.error(
                "could not persist alert", extra={**extra, "error_class": type(exc).__name__}
            )


def _elapsed_ms(started: float) -> int:
    return max(0, int((time.perf_counter() - started) * 1000))


def build_ingestion_service(
    settings: Settings,
    registry: ProviderRegistry,
    repository: IngestionRepository | None,
) -> IngestionService:
    key = settings.advertiser_pseudonym_key
    return IngestionService(
        config=IngestionConfig.from_settings(settings),
        registry=registry,
        repository=repository,
        queries=plan_queries(configured_pairs(settings), tuple(settings.ingestion_payment_methods)),
        pseudonym_key=key.get_secret_value().encode() if key is not None else b"",
    )


def freshness_state_counts(service: IngestionService) -> dict[FreshnessState, int]:
    counts: dict[FreshnessState, int] = dict.fromkeys(FreshnessState, 0)
    for query_state in service.latest():
        counts[service.freshness(query_state.last_ok).state] += 1
    return counts
