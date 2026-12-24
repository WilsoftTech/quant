"""Forward paper trading (Phase 06): one stored strategy, run on snapshots as they arrive.

Opt-in (``PAPER_TRADING_ENABLED``). After every ingestion cycle the runner adds the newest
successful snapshots to its timeline and advances the same simulator a backtest uses, so a paper
run and a backtest of the same snapshots agree. It never calls a provider and never places an
order: every trade it records is simulated and labelled PAPER.

* Trades are written on the ingestion flush schedule, so a serverless database is not woken more
  often. A write that fails is retried; beyond :data:`MAX_PENDING_TRADES` the oldest are dropped
  and counted.
* A process start begins a new run; runs a previous process left RUNNING are closed as STOPPED
  (``ENGINE_RESTARTED``). A clean stop records open cycles as ABANDONED and the run's results.
  Cycles open at a crash are lost, as alerts queued at a crash are (Phase 05).
* Finished runs are purged after ``SIMULATION_RETENTION_DAYS``, at most hourly.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Final

from anyio import to_thread

from app.core.config import Settings
from app.domain.currency import get_fiat_currency
from app.domain.performance import compute_metrics
from app.domain.provider import DataMode
from app.domain.simulation import (
    InputDigest,
    MarketTimeline,
    SimulatedTrade,
    Simulator,
    lookback,
    results_sha256,
)
from app.domain.strategy import ExecutionAssumptions, RunKind, StrategyVersion
from app.services.costs.service import CostService
from app.services.ingestion.service import IngestionService
from app.services.simulation.files import load_assumptions
from app.services.simulation.repository import (
    NewRun,
    RunResults,
    RunStatus,
    SimulationRepository,
)

logger = logging.getLogger("app.simulation")

MAX_PENDING_TRADES: Final = 5000
RETENTION_INTERVAL_SECONDS: Final = 3600
RESTART_REASON: Final = "ENGINE_RESTARTED"
STOP_REASON: Final = "STOPPED"

Clock = Callable[[], datetime]


@dataclass(frozen=True, slots=True)
class PaperConfig:
    enabled: bool
    strategy_key: str | None
    strategy_version: int | None
    seed: int
    assumptions_file: str | None
    stale_after_seconds: int
    flush_interval_seconds: int
    retention_days: int

    @classmethod
    def from_settings(cls, settings: Settings) -> PaperConfig:
        return cls(
            enabled=settings.paper_trading_enabled,
            strategy_key=settings.paper_strategy_key,
            strategy_version=settings.paper_strategy_version,
            seed=settings.paper_seed,
            assumptions_file=settings.paper_assumptions_file,
            stale_after_seconds=settings.ingestion_stale_after,
            flush_interval_seconds=settings.ingestion_flush_interval_seconds,
            retention_days=settings.simulation_retention_days,
        )


@dataclass(slots=True)
class PaperState:
    run_id: str | None = None
    strategy: StrategyVersion | None = None
    assumptions: ExecutionAssumptions | None = None
    started_at: datetime | None = None
    #: Why the runner is not running although enabled (no strategy, a provider mismatch...).
    problem: str | None = None
    trades_total: int = 0
    net_total: Decimal = Decimal(0)
    last_flush_at: datetime | None = None
    last_flush_failed: bool = False
    dropped_trades: int = 0
    last_retention_at: datetime | None = None


class PaperTradingService:
    def __init__(
        self,
        *,
        config: PaperConfig,
        ingestion: IngestionService,
        costs: CostService,
        repository: SimulationRepository | None,
        clock: Clock | None = None,
    ) -> None:
        self.config = config
        self._ingestion = ingestion
        self._costs = costs
        self._repository = repository
        self._clock = clock or (lambda: datetime.now(UTC))
        self._simulator: Simulator | None = None
        self._digest = InputDigest()
        self._pending: list[SimulatedTrade] = []
        self.state = PaperState()

    @property
    def active(self) -> bool:
        return self._simulator is not None

    @property
    def simulator(self) -> Simulator | None:
        return self._simulator

    @property
    def pending_writes(self) -> int:
        return len(self._pending)

    @property
    def source_data_mode(self) -> DataMode:
        return self._ingestion.data_mode

    def unwritten(self, run_id: str) -> list[SimulatedTrade]:
        """Trades of the current run not stored yet (flush schedule), for readers."""

        return list(self._pending) if run_id == self.state.run_id else []

    # --- lifecycle ----------------------------------------------------------------------
    async def start(self) -> None:
        config, repository = self.config, self._repository
        if not config.enabled or repository is None or config.strategy_key is None:
            return
        now = self._clock()
        try:
            closed = await to_thread.run_sync(
                repository.stop_running, RunKind.PAPER, now, RESTART_REASON
            )
            stored = await to_thread.run_sync(
                repository.strategy, config.strategy_key, config.strategy_version
            )
            assumptions = load_assumptions(config.assumptions_file)
        except Exception as exc:
            self.state.problem = "START_FAILED"
            logger.error("paper trading did not start", extra={"error_class": type(exc).__name__})
            return
        if stored is None:
            self.state.problem = "STRATEGY_NOT_FOUND"
            logger.error("paper trading strategy not found", extra={"key": config.strategy_key})
            return
        strategy = stored.version.content
        if strategy.provider_id != self._ingestion.provider_id:
            self.state.problem = "PROVIDER_MISMATCH"
            logger.error(
                "paper trading strategy is for another provider",
                extra={"strategy_provider": strategy.provider_id},
            )
            return
        run = NewRun(
            kind=RunKind.PAPER,
            strategy_id=stored.id,
            provider_id=strategy.provider_id,
            source_data_mode=self._ingestion.data_mode,
            seed=config.seed,
            assumptions=assumptions,
            stale_after_seconds=config.stale_after_seconds,
            window_start=now,
            created_by="paper-trading runner",
            started_at=now,
        )
        try:
            await to_thread.run_sync(repository.create_run, run)
        except Exception as exc:
            self.state.problem = "START_FAILED"
            logger.error("paper run not created", extra={"error_class": type(exc).__name__})
            return
        timeline = MarketTimeline(
            stale_after_seconds=config.stale_after_seconds,
            data_mode=self._ingestion.data_mode,
            strategy=strategy,
        )
        self._simulator = Simulator(
            strategy=strategy,
            assumptions=assumptions,
            seed=config.seed,
            costs_at=lambda _moment: self._costs.current(),
            timeline=timeline,
        )
        self.state = PaperState(
            run_id=run.public_id,
            strategy=stored.version,
            assumptions=assumptions,
            started_at=now,
        )
        logger.info(
            "paper trading started",
            extra={"strategy": stored.version.label, "closed_from_previous_run": closed},
        )

    async def on_cycle(self) -> None:
        """Ingestion cycle listener: add the newest snapshots, advance, persist when due."""

        simulator = self._simulator
        if simulator is None:
            return
        now = self._clock()
        for query in self._ingestion.latest():
            record = query.last_ok
            if record is not None and simulator.timeline.add(record):
                self._digest.add(record)
        await self._costs.refresh_if_due()
        trades = simulator.advance(now)
        simulator.timeline.prune(
            now - lookback(simulator.assumptions, self.config.stale_after_seconds)
        )
        self._record(trades)
        await self.flush()

    def _record(self, trades: list[SimulatedTrade]) -> None:
        for trade in trades:
            self.state.trades_total += 1
            if trade.net_profit is not None:
                self.state.net_total += trade.net_profit
        self._pending.extend(trades)
        overflow = len(self._pending) - MAX_PENDING_TRADES
        if overflow > 0:
            del self._pending[:overflow]
            self.state.dropped_trades += overflow
            logger.error("paper trade buffer full; oldest dropped", extra={"dropped": overflow})

    async def stop(self) -> None:
        simulator, repository, run_id = self._simulator, self._repository, self.state.run_id
        if simulator is None or repository is None or run_id is None:
            return
        now = max(self._clock(), simulator.state.last_tick_at or self._clock())
        self._record(simulator.finish(now))
        self._simulator = None
        await self.flush(force=True)
        try:
            trades = await to_thread.run_sync(repository.run_trades, run_id)
            strategy = simulator.strategy
            started = self.state.started_at or now
            metrics = compute_metrics(
                trades,
                capital_limit=strategy.capital_limit,
                window_start=started,
                window_end=now,
                fiat_minor_units=get_fiat_currency(strategy.fiat).minor_units,
            )
            await to_thread.run_sync(
                repository.finish_run,
                run_id,
                RunResults(
                    status=RunStatus.STOPPED,
                    end_reason=STOP_REASON,
                    finished_at=now,
                    window_end=now,
                    snapshots=self._digest.count,
                    ticks=simulator.state.ticks,
                    inputs_sha256=self._digest.hexdigest(),
                    results_sha256=results_sha256(trades),
                    cost_fingerprints=tuple(sorted(simulator.state.cost_fingerprints)),
                    metrics=metrics,
                ),
            )
        except Exception as exc:
            logger.error("paper run not finished", extra={"error_class": type(exc).__name__})

    # --- storage ------------------------------------------------------------------------
    def _flush_due(self, now: datetime) -> bool:
        last = self.state.last_flush_at
        if self.config.flush_interval_seconds == 0 or last is None:
            return True
        return (now - last).total_seconds() >= self.config.flush_interval_seconds

    async def flush(self, *, force: bool = False) -> int:
        repository, run_id = self._repository, self.state.run_id
        now = self._clock()
        if repository is None or run_id is None or not (force or self._flush_due(now)):
            return 0
        batch = list(self._pending)
        if batch:
            try:
                await to_thread.run_sync(repository.add_trades, run_id, batch)
            except Exception as exc:
                self.state.last_flush_failed = True
                logger.error(
                    "paper trade flush failed; keeping trades buffered",
                    extra={"pending": len(batch), "error_class": type(exc).__name__},
                )
                return 0
            written = {id(t) for t in batch}
            self._pending = [t for t in self._pending if id(t) not in written]
        self.state.last_flush_at = now
        self.state.last_flush_failed = False
        await self._purge_if_due(repository, now)
        return len(batch)

    async def _purge_if_due(self, repository: SimulationRepository, now: datetime) -> None:
        last = self.state.last_retention_at
        if last is not None and (now - last).total_seconds() < RETENTION_INTERVAL_SECONDS:
            return
        cutoff = now - timedelta(days=self.config.retention_days)
        try:
            await to_thread.run_sync(repository.purge, cutoff)
        except Exception as exc:
            logger.error("simulation retention failed", extra={"error_class": type(exc).__name__})
            return
        self.state.last_retention_at = now


def build_paper_service(
    settings: Settings,
    ingestion: IngestionService,
    costs: CostService,
    repository: SimulationRepository | None,
) -> PaperTradingService:
    service = PaperTradingService(
        config=PaperConfig.from_settings(settings),
        ingestion=ingestion,
        costs=costs,
        repository=repository,
    )
    if service.config.enabled:
        ingestion.add_cycle_listener(service.on_cycle)
    return service
