"""Opportunity engine service (Phase 03, docs/decisions/0010).

Runs after every ingestion cycle, on the newest snapshots ingestion keeps in memory. It never
calls a provider: evaluation uses data that is already collected and freshness-checked.

* Only **fresh** slices (LIVE, or MOCK in simulation) feed the engine; stale data cannot create
  or sustain an opportunity.
* Net figures come only from the profitability gate (domain/profitability.py). The gate is
  applied when a cycle is evaluated and again whenever a result is read.
* Every qualifying cycle is tracked through its lifecycle (domain/opportunity_lifecycle.py).
* Changes are persisted in batches on the ingestion flush schedule, so the engine adds no extra
  database wake-ups. Opportunities left open by a previous process are closed at start-up.
* Ended opportunities are purged after ``OPPORTUNITY_RETENTION_DAYS``, at most hourly, on the
  flush schedule whether or not anything changed.

The service is read-only towards every provider and has no way to place an order.
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Final

from anyio import to_thread

from app.core.config import Settings
from app.domain.ingestion import SnapshotStatus
from app.domain.market import TradeDirection, TradingPair
from app.domain.opportunity import (
    Leg,
    Thresholds,
    find_opportunities,
    make_leg,
    rank,
)
from app.domain.opportunity_lifecycle import (
    EndReason,
    LifecycleResult,
    MarketView,
    OpportunityState,
    TrackedOpportunity,
    advance,
)
from app.domain.profitability import ResolvedCosts, recheck
from app.domain.provider import DataFreshness, DataMode, FreshnessState
from app.services.costs.service import CostService
from app.services.ingestion.service import IngestionService
from app.services.opportunities.repository import OpportunityRepository

logger = logging.getLogger("app.opportunities")

#: Retention runs at most this often (seconds), on the flush schedule.
RETENTION_INTERVAL_SECONDS: Final = 3600
#: Pending writes kept while the database is unreachable; beyond this the oldest are dropped.
MAX_PENDING_WRITES: Final = 2000
#: States whose data may support an opportunity or a merchant listing.
FRESH_STATES: Final = frozenset({FreshnessState.LIVE, FreshnessState.MOCK})

Clock = Callable[[], datetime]
#: Called with the opportunities an evaluation created or changed, as they may be shown now.
ChangeListener = Callable[[Sequence[TrackedOpportunity]], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class OpportunityConfig:
    enabled: bool
    thresholds: Thresholds
    max_per_rail_pair: int
    retention_days: int
    flush_interval_seconds: int

    @classmethod
    def from_settings(cls, settings: Settings) -> OpportunityConfig:
        return cls(
            enabled=settings.ingestion_enabled,
            thresholds=Thresholds(
                min_net_profit=settings.opportunity_min_net_profit,
                min_net_return_ratio=settings.opportunity_min_net_return_ratio,
                min_counterparty_score=settings.opportunity_min_counterparty_score,
            ),
            max_per_rail_pair=settings.opportunity_max_per_rail_pair,
            retention_days=settings.opportunity_retention_days,
            flush_interval_seconds=settings.ingestion_flush_interval_seconds,
        )


@dataclass(slots=True)
class OpportunityEngineState:
    evaluations: int = 0
    last_evaluated_at: datetime | None = None
    fresh_slices: int = 0
    total_slices: int = 0
    detected_total: int = 0
    ended_total: int = 0
    last_flush_at: datetime | None = None
    last_flush_failed: bool = False
    dropped_writes: int = 0
    last_retention_at: datetime | None = None
    last_purged: int = 0
    restarted_closed: int = 0
    open: dict[str, TrackedOpportunity] = field(default_factory=dict)


class OpportunityService:
    def __init__(
        self,
        *,
        config: OpportunityConfig,
        ingestion: IngestionService,
        repository: OpportunityRepository | None,
        costs: CostService,
        clock: Clock | None = None,
        new_id: Callable[[], str] | None = None,
    ) -> None:
        self.config = config
        self.costs = costs
        #: Verified costs behind unrecorded evaluations, by fingerprint, and those already stored.
        self._unrecorded_costs: dict[str, ResolvedCosts] = {}
        self._recorded_costs: set[str] = set()
        #: Set while rows of a previous process may still be open (its start time is their end).
        self._close_previous_at: datetime | None = None
        self._ingestion = ingestion
        self._repository = repository
        self._clock = clock or (lambda: datetime.now(UTC))
        self._new_id = new_id or (lambda: str(uuid.uuid4()))
        #: Latest unwritten version of each changed opportunity, by public id.
        self._pending: dict[str, TrackedOpportunity] = {}
        self._change_listeners: list[ChangeListener] = []
        self.state = OpportunityEngineState()

    def add_change_listener(self, listener: ChangeListener) -> None:
        """Run ``listener`` after every evaluation that changed something (Phase 05 alerts).
        A failing listener never stops the engine."""

        self._change_listeners.append(listener)

    # --- lifecycle ---------------------------------------------------------------------
    async def start(self) -> None:
        """Close opportunities a previous process left open and load the verified costs."""

        if not self.config.enabled:
            return
        repository = self._repository
        if repository is None:
            return
        self._close_previous_at = self._clock()
        await self._close_previous_run(repository)
        await self.costs.refresh_if_due()
        profile = self.costs.current().profile_version
        logger.info(
            "opportunity engine started",
            extra={
                "settlement_profile_version": profile.version if profile else None,
                "closed_from_previous_run": self.state.restarted_closed,
            },
        )

    async def _close_previous_run(self, repository: OpportunityRepository) -> bool:
        """End what a previous process left open. Retried until it succeeds, and always before
        this process stores its first row, so it can never end one of its own."""

        if self._close_previous_at is None:
            return True
        try:
            self.state.restarted_closed = await to_thread.run_sync(
                repository.close_open, self._close_previous_at, EndReason.ENGINE_RESTARTED
            )
        except Exception as exc:
            logger.error(
                "closing the previous run's opportunities failed; will retry",
                extra={"error_class": type(exc).__name__},
            )
            return False
        self._close_previous_at = None
        return True

    async def stop(self) -> None:
        if self._pending:
            await self.flush(force=True)

    async def on_cycle(self) -> None:
        """Ingestion cycle listener: evaluate, then persist if due."""

        await self.costs.refresh_if_due()
        result = self.evaluate()
        await self.flush()
        if result.changed and self._change_listeners:
            # Net figures pass the read-time gate again, exactly as any reader would see them.
            shown = [self.present(item) for item in result.changed]
            for listener in self._change_listeners:
                try:
                    await listener(shown)
                except Exception:
                    logger.exception("opportunity change listener failed")

    # --- evaluation --------------------------------------------------------------------
    def _market(
        self,
    ) -> tuple[dict[TradingPair, dict[TradeDirection, dict[str, list[Leg]]]], MarketView, int]:
        slices: dict[TradingPair, dict[TradeDirection, dict[str, list[Leg]]]] = defaultdict(
            lambda: defaultdict(dict)
        )
        fresh_slices: set[tuple[TradeDirection, str]] = set()
        listed: set[tuple[TradeDirection, str, str]] = set()
        fresh_count = 0
        for query_state in self._ingestion.latest():
            record = query_state.last_ok
            if record is None or record.status is not SnapshotStatus.OK:
                continue
            if self._ingestion.freshness(record).state not in FRESH_STATES:
                continue
            fresh_count += 1
            query = record.query
            fresh_slices.add((query.direction, query.payment_method_id))
            legs = []
            for ad in record.advertisements:
                listed.add((query.direction, query.payment_method_id, ad.advertisement_id))
                legs.append(
                    make_leg(query.direction, query.payment_method_id, record.observed_at, ad)
                )
            slices[query.pair][query.direction][query.payment_method_id] = legs
        view = MarketView(fresh_slices=frozenset(fresh_slices), listed_ads=frozenset(listed))
        return slices, view, fresh_count

    def evaluate(self) -> LifecycleResult:
        """One evaluation round on the newest fresh snapshots."""

        now = self._clock()
        slices, view, fresh_count = self._market()
        provider_id = self._ingestion.provider_id
        data_mode = self._ingestion.data_mode
        costs = self.costs.current()
        qualifying = {}
        for pair, by_direction in slices.items():
            qualifying.update(
                find_opportunities(
                    by_direction.get(TradeDirection.USER_BUYS_ASSET, {}),
                    by_direction.get(TradeDirection.USER_SELLS_ASSET, {}),
                    pair=pair,
                    provider_id=provider_id,
                    data_mode=data_mode,
                    # Only fresh slices reach this point (see _market).
                    freshness=FreshnessState.MOCK
                    if data_mode is DataMode.MOCK
                    else FreshnessState.LIVE,
                    costs=costs,
                    thresholds=self.config.thresholds,
                )
            )
        result = advance(
            self.state.open,
            qualifying,
            view,
            now=now,
            max_per_rail_pair=self.config.max_per_rail_pair,
            new_id=self._new_id,
        )
        state = self.state
        state.open = result.open
        state.evaluations += 1
        state.last_evaluated_at = now
        state.fresh_slices = fresh_count
        state.total_slices = len(self._ingestion.queries)
        detected = sum(1 for t in result.changed if t.state is OpportunityState.DETECTED)
        ended = sum(1 for t in result.changed if not t.state.is_open)
        state.detected_total += detected
        state.ended_total += ended
        for item in result.changed:
            self._pending[item.id] = item
        fingerprint = costs.fingerprint
        if result.changed and fingerprint is not None and fingerprint not in self._recorded_costs:
            self._unrecorded_costs[fingerprint] = costs
        self._trim_pending()
        if detected or ended:
            logger.info(
                "opportunities updated",
                extra={
                    "detected": detected,
                    "ended": ended,
                    "open": len(result.open),
                    "qualifying": len(qualifying),
                    "fresh_slices": fresh_count,
                },
            )
        return result

    def _trim_pending(self) -> None:
        overflow = len(self._pending) - MAX_PENDING_WRITES
        if overflow > 0:
            for key in list(self._pending)[:overflow]:
                del self._pending[key]
            self.state.dropped_writes += overflow
            logger.error(
                "opportunity write buffer full; oldest changes dropped", extra={"dropped": overflow}
            )

    # --- read model --------------------------------------------------------------------
    @property
    def ingestion(self) -> IngestionService:
        return self._ingestion

    def is_fresh(self, item: TrackedOpportunity) -> bool:
        """Re-check, at read time, that both legs still come from fresh slices."""

        return self._leg_freshness(item) in FRESH_STATES

    def _leg_freshness(self, item: TrackedOpportunity) -> FreshnessState:
        """The worst freshness among the newest data of both slices and the observations the
        evaluation itself used. Newer slices do not refresh a result computed from older ones."""

        legs = (item.evaluation.buy, item.evaluation.sell)
        current = {
            (q.query.direction, q.query.payment_method_id): q.last_ok
            for q in self._ingestion.latest()
        }
        state = FreshnessState.UNAVAILABLE
        for leg in legs:
            state = self._ingestion.freshness(
                current.get((leg.direction, leg.payment_method_id))
            ).state
            if state in FRESH_STATES and item.evaluation.data_mode is not DataMode.MOCK:
                state = (
                    DataFreshness.live(leg.observed_at, self._ingestion.config.stale_after_seconds)
                    .evaluated_at(self._clock())
                    .state
                )
            if state not in FRESH_STATES:
                return state
        return state

    def _newest(self, public_id: str) -> TrackedOpportunity | None:
        """This process's newest version of an opportunity: open, or ended but not yet stored."""

        found = next((t for t in self.state.open.values() if t.id == public_id), None)
        return found if found is not None else self._pending.get(public_id)

    def present(self, item: TrackedOpportunity) -> TrackedOpportunity:
        """The item as it may be shown now: its net figure is withheld unless the gate still
        passes. Every read path must use this, including rows loaded from storage, which may be
        older than what the engine already knows."""

        item = self._newest(item.id) or item
        e = item.evaluation
        gate = recheck(
            e.gate,
            self.costs.current(),
            data_mode=e.data_mode,
            freshness=self._leg_freshness(item),
            is_open=item.state.is_open and item.id in {t.id for t in self.state.open.values()},
            fingerprint=e.cost_profile_sha256,
        )
        if gate is e.gate:
            return item
        return item.model_copy(update={"evaluation": e.withheld(gate)})

    def active(self) -> list[TrackedOpportunity]:
        """Open opportunities whose data is still fresh, best first."""

        fresh = [self.present(t) for t in self.state.open.values() if self.is_fresh(t)]
        order = {e.key: i for i, e in enumerate(rank(t.evaluation for t in fresh))}
        return sorted(fresh, key=lambda t: order[t.key])

    def find(self, public_id: str) -> TrackedOpportunity | None:
        found = self._newest(public_id)
        return self.present(found) if found is not None else None

    @property
    def pending_writes(self) -> int:
        return len(self._pending)

    # --- storage -----------------------------------------------------------------------
    def _flush_due(self, now: datetime) -> bool:
        if self.config.flush_interval_seconds == 0 or self.state.last_flush_at is None:
            return True
        elapsed = (now - self.state.last_flush_at).total_seconds()
        return elapsed >= self.config.flush_interval_seconds

    async def flush(self, *, force: bool = False) -> int:
        repository = self._repository
        now = self._clock()
        if repository is None or not (force or self._flush_due(now)):
            return 0
        if not await self._close_previous_run(repository):
            self.state.last_flush_failed = True
            return 0
        written = 0
        if self._pending:
            batch = dict(self._pending)
            try:
                written = await to_thread.run_sync(repository.upsert, list(batch.values()))
            except Exception as exc:
                self.state.last_flush_failed = True
                logger.error(
                    "opportunity flush failed; keeping changes buffered",
                    extra={"pending": len(self._pending), "error_class": type(exc).__name__},
                )
                return 0
            for key, item in batch.items():
                if self._pending.get(key) is item:
                    del self._pending[key]
            self.state.last_flush_at = now
        self.state.last_flush_failed = False
        await self._record_costs(repository, now)
        await self._purge_if_due(now)
        return written

    async def _record_costs(self, repository: OpportunityRepository, now: datetime) -> None:
        """Store which verified costs were in use, so stored results can be recomputed."""

        for fingerprint, costs in list(self._unrecorded_costs.items()):
            try:
                await to_thread.run_sync(repository.record_cost_profile, costs, now)
            except Exception as exc:
                logger.error("cost record failed", extra={"error_class": type(exc).__name__})
                return
            del self._unrecorded_costs[fingerprint]
            self._recorded_costs.add(fingerprint)

    async def _purge_if_due(self, now: datetime) -> None:
        repository = self._repository
        last = self.state.last_retention_at
        if repository is None or (
            last is not None and (now - last).total_seconds() < RETENTION_INTERVAL_SECONDS
        ):
            return
        cutoff = now - timedelta(days=self.config.retention_days)
        try:
            purged = await to_thread.run_sync(repository.purge, cutoff)
        except Exception as exc:
            logger.error("opportunity retention failed", extra={"error_class": type(exc).__name__})
            return
        self.state.last_retention_at = now
        self.state.last_purged = purged


def build_opportunity_service(
    settings: Settings,
    ingestion: IngestionService,
    repository: OpportunityRepository | None,
    costs: CostService,
) -> OpportunityService:
    service = OpportunityService(
        config=OpportunityConfig.from_settings(settings),
        ingestion=ingestion,
        repository=repository,
        costs=costs,
    )
    if service.config.enabled:
        ingestion.add_cycle_listener(service.on_cycle)
    return service
