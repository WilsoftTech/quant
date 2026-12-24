"""Storage for Phase 06: strategies, runs, paper trades and the snapshots a replay reads.

Synchronous; the API runs reads in a worker thread (docs/decisions/0005). Writes come from the
operator CLI (backtests) and from the paper-trading runner (forward tests), never from the API.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Final

from sqlalchemy import CursorResult, delete, func, select, text, update
from sqlalchemy.orm import Session, selectinload

from app.database.models import (
    MarketSnapshot,
    PaperTrade,
    SimulationRun,
    StrategyRecord,
)
from app.database.session import Database
from app.domain.costs import content_hash
from app.domain.ingestion import (
    AdvertisementRecord,
    IngestionQuery,
    SnapshotRecord,
    SnapshotStatus,
    SnapshotSummary,
)
from app.domain.market import LimitUnit, TradeDirection, TradingPair
from app.domain.performance import Metrics, ScenarioResult
from app.domain.provider import DataMode
from app.domain.simulation import SimulatedTrade
from app.domain.strategy import ExecutionAssumptions, RunKind, Strategy, StrategyVersion

#: Serializes strategy imports, so two imports of one key cannot claim the same version.
_STRATEGY_LOCK: Final = 0x57515330  # "WQS0"
#: Snapshots read per query when a replay streams its window.
SNAPSHOT_CHUNK: Final = timedelta(hours=6)
RETENTION_BATCH_SIZE: Final = 1000


class SimulationStoreError(ValueError):
    """The requested change is not allowed. The message is safe to show the operator."""


class RunStatus:
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    STOPPED = "STOPPED"
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True)
class StoredStrategy:
    id: int
    version: StrategyVersion
    created_at: datetime
    created_by: str


@dataclass(frozen=True, slots=True)
class ImportResult:
    key: str
    version: int
    content_sha256: str
    created: bool


@dataclass(frozen=True, slots=True)
class RunRecord:
    """A run as stored. ``metrics``/``sensitivity`` are None until the run has them."""

    public_id: str
    kind: RunKind
    status: str
    end_reason: str | None
    strategy: StrategyVersion
    provider_id: str
    source_data_mode: DataMode
    seed: int
    assumptions: ExecutionAssumptions
    stale_after_seconds: int
    window_start: datetime
    window_end: datetime | None
    snapshots: int
    ticks: int
    inputs_sha256: str | None
    results_sha256: str | None
    cost_fingerprints: tuple[str, ...]
    trades: int
    filled: int
    net_profit: Decimal | None
    return_on_capital: Decimal | None
    metrics: Metrics | None
    sensitivity: tuple[ScenarioResult, ...] | None
    created_by: str
    started_at: datetime
    finished_at: datetime | None


@dataclass(slots=True)
class NewRun:
    """Everything a run records about its inputs before it has results."""

    kind: RunKind
    strategy_id: int
    provider_id: str
    source_data_mode: DataMode
    seed: int
    assumptions: ExecutionAssumptions
    stale_after_seconds: int
    window_start: datetime
    created_by: str
    started_at: datetime
    public_id: str = field(default_factory=lambda: str(uuid.uuid4()))


@dataclass(frozen=True, slots=True)
class RunResults:
    status: str
    finished_at: datetime | None
    window_end: datetime | None
    snapshots: int
    ticks: int
    inputs_sha256: str | None
    results_sha256: str | None
    cost_fingerprints: tuple[str, ...]
    metrics: Metrics | None
    sensitivity: tuple[ScenarioResult, ...] | None = None
    end_reason: str | None = None


@dataclass(slots=True)
class SnapshotStream:
    """Counts what a replay read, and what it had to skip (ads past their retention)."""

    read: int = 0
    skipped_without_ads: int = 0


def _rowcount(result: object) -> int:
    return result.rowcount if isinstance(result, CursorResult) else 0


def _strategy(row: StrategyRecord) -> StoredStrategy:
    return StoredStrategy(
        id=row.id,
        version=StrategyVersion(
            version=row.version,
            content=Strategy.model_validate(row.content),
            content_sha256=row.content_sha256,
        ),
        created_at=row.created_at,
        created_by=row.created_by,
    )


def _record(row: MarketSnapshot) -> SnapshotRecord | None:
    """A stored OK snapshot as the engine saw it; None when its ads were already purged."""

    if len(row.advertisements) != row.ad_count:
        return None
    return SnapshotRecord(
        query=IngestionQuery(
            pair=TradingPair(asset=row.asset_code, fiat=row.fiat_code),
            direction=TradeDirection(row.direction),
            payment_method_id=row.payment_method_id,
        ),
        provider_id=row.provider_id,
        data_mode=DataMode(row.data_mode),
        status=SnapshotStatus.OK,
        observed_at=row.observed_at,
        latency_ms=row.latency_ms,
        truncated_by_provider=row.truncated_by_provider,
        summary=SnapshotSummary(
            ad_count=row.ad_count,
            best_price=row.best_price,
            worst_price=row.worst_price,
            total_available_quantity=row.total_available_quantity or Decimal(0),
            merchant_ad_count=row.merchant_ad_count or 0,
        ),
        advertisements=tuple(
            AdvertisementRecord(
                rank=ad.rank,
                advertisement_id=ad.advertisement_id,
                price=ad.price,
                available_quantity=ad.available_quantity,
                min_limit=ad.min_limit,
                max_limit=ad.max_limit,
                limit_unit=LimitUnit(ad.limit_unit),
                limit_unit_verified=ad.limit_unit_verified,
                payment_method_ids=tuple(ad.payment_method_ids),
                payment_window_minutes=ad.payment_window_minutes,
                advertiser_key=ad.advertiser_key,
                is_merchant=ad.is_merchant,
                month_order_count=ad.month_order_count,
                month_completion_ratio=ad.month_completion_ratio,
                positive_feedback_ratio=ad.positive_feedback_ratio,
            )
            for ad in row.advertisements
        ),
    )


def _trade_row(run_id: int, trade: SimulatedTrade) -> PaperTrade:
    return PaperTrade(
        run_id=run_id,
        sequence=trade.sequence,
        result_mode=trade.result_mode.value,
        opportunity_key=trade.opportunity_key,
        outcome=trade.outcome.value,
        miss_reason=trade.miss_reason.value if trade.miss_reason else None,
        detected_at=trade.detected_at,
        decided_at=trade.decided_at,
        released_at=trade.released_at,
        buy_payment_method_id=trade.buy_rail,
        sell_payment_method_id=trade.sell_rail,
        buy_price=trade.buy_price,
        sell_price=trade.sell_price,
        quantity=trade.quantity,
        fiat_paid=trade.fiat_paid,
        capital_required=trade.capital_required,
        net_profit=trade.net_profit,
        details=trade.model_dump(mode="json"),
    )


def _run(row: SimulationRun, strategy: StrategyRecord) -> RunRecord:
    metrics = Metrics.model_validate(row.metrics) if row.metrics is not None else None
    return RunRecord(
        public_id=str(row.public_id),
        kind=RunKind(row.kind),
        status=row.status,
        end_reason=row.end_reason,
        strategy=_strategy(strategy).version,
        provider_id=row.provider_id,
        source_data_mode=DataMode(row.source_data_mode),
        seed=row.seed,
        assumptions=ExecutionAssumptions.model_validate(row.assumptions),
        stale_after_seconds=row.stale_after_seconds,
        window_start=row.window_start,
        window_end=row.window_end,
        snapshots=row.snapshots,
        ticks=row.ticks,
        inputs_sha256=row.inputs_sha256,
        results_sha256=row.results_sha256,
        cost_fingerprints=tuple(row.cost_fingerprints),
        trades=row.trades,
        filled=row.filled,
        # The metrics carry the figures at their own scale; the NUMERIC columns pad them.
        net_profit=metrics.net_profit if metrics else row.net_profit,
        return_on_capital=metrics.return_on_capital if metrics else row.return_on_capital,
        metrics=metrics,
        sensitivity=(
            tuple(ScenarioResult.model_validate(s) for s in row.sensitivity)
            if row.sensitivity is not None
            else None
        ),
        created_by=row.created_by,
        started_at=row.started_at,
        finished_at=row.finished_at,
    )


class SimulationRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    # --- strategies ---------------------------------------------------------------------
    def add_strategy(self, strategy: Strategy, *, created_by: str, now: datetime) -> ImportResult:
        """Store ``strategy`` as its next version unless it equals the latest one."""

        if not created_by.strip():
            raise SimulationStoreError("name who imports the strategy")
        digest = content_hash(strategy)
        with self._db.transaction() as session:
            session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _STRATEGY_LOCK})
            latest = session.execute(
                select(StrategyRecord)
                .where(StrategyRecord.strategy_key == strategy.key)
                .order_by(StrategyRecord.version.desc())
                .limit(1)
            ).scalar_one_or_none()
            if latest is not None and latest.content_sha256 == digest:
                return ImportResult(strategy.key, latest.version, digest, created=False)
            version = (latest.version + 1) if latest is not None else 1
            session.add(
                StrategyRecord(
                    strategy_key=strategy.key,
                    version=version,
                    description=strategy.description,
                    content=strategy.model_dump(mode="json"),
                    content_sha256=digest,
                    created_at=now,
                    created_by=created_by.strip(),
                )
            )
        return ImportResult(strategy.key, version, digest, created=True)

    def strategies(self) -> list[StoredStrategy]:
        statement = select(StrategyRecord).order_by(
            StrategyRecord.strategy_key, StrategyRecord.version
        )
        with self._db.transaction() as session:
            return [_strategy(row) for row in session.execute(statement).scalars()]

    def strategy(self, key: str, version: int | None = None) -> StoredStrategy | None:
        """A version of ``key``; the latest one without ``version``."""

        statement = select(StrategyRecord).where(StrategyRecord.strategy_key == key)
        if version is not None:
            statement = statement.where(StrategyRecord.version == version)
        statement = statement.order_by(StrategyRecord.version.desc()).limit(1)
        with self._db.transaction() as session:
            row = session.execute(statement).scalar_one_or_none()
            return _strategy(row) if row is not None else None

    # --- recorded market ------------------------------------------------------------------
    def snapshots(
        self,
        *,
        provider_id: str,
        pair: TradingPair,
        since: datetime,
        until: datetime,
        stream: SnapshotStream | None = None,
    ) -> Iterator[SnapshotRecord]:
        """Successful snapshots of ``[since, until]`` with their ads, oldest first, in chunks.

        Snapshots whose ads are past retention cannot be replayed; they are skipped and counted.
        """

        stream = stream or SnapshotStream()
        start = since
        while start <= until:
            stop = min(start + SNAPSHOT_CHUNK, until + timedelta(microseconds=1))
            statement = (
                select(MarketSnapshot)
                .where(
                    MarketSnapshot.provider_id == provider_id,
                    MarketSnapshot.asset_code == pair.asset,
                    MarketSnapshot.fiat_code == pair.fiat,
                    MarketSnapshot.status == SnapshotStatus.OK.value,
                    MarketSnapshot.observed_at >= start,
                    MarketSnapshot.observed_at < stop,
                )
                .options(selectinload(MarketSnapshot.advertisements))
                .order_by(MarketSnapshot.observed_at, MarketSnapshot.id)
            )
            with self._db.transaction() as session:
                rows = list(session.execute(statement).scalars())
                records = [_record(row) for row in rows]
            for record in records:
                if record is None:
                    stream.skipped_without_ads += 1
                    continue
                stream.read += 1
                yield record
            start = stop

    # --- runs -----------------------------------------------------------------------------
    def create_run(self, run: NewRun) -> str:
        with self._db.transaction() as session:
            session.add(self._new_row(run))
        return run.public_id

    @staticmethod
    def _new_row(run: NewRun) -> SimulationRun:
        return SimulationRun(
            public_id=run.public_id,
            kind=run.kind.value,
            status=RunStatus.RUNNING,
            strategy_id=run.strategy_id,
            provider_id=run.provider_id,
            source_data_mode=run.source_data_mode.value,
            seed=run.seed,
            assumptions=run.assumptions.model_dump(mode="json"),
            assumptions_sha256=run.assumptions.sha256,
            stale_after_seconds=run.stale_after_seconds,
            window_start=run.window_start,
            cost_fingerprints=[],
            created_by=run.created_by,
            started_at=run.started_at,
        )

    def _run_id(self, session: Session, public_id: str) -> int:
        found = session.execute(
            select(SimulationRun.id).where(SimulationRun.public_id == public_id)
        ).scalar_one_or_none()
        if found is None:
            raise SimulationStoreError(f"no run {public_id}")
        return found

    def add_trades(self, public_id: str, trades: Sequence[SimulatedTrade]) -> int:
        if not trades:
            return 0
        with self._db.transaction() as session:
            run_id = self._run_id(session, public_id)
            session.add_all([_trade_row(run_id, t) for t in trades])
        return len(trades)

    def finish_run(self, public_id: str, results: RunResults) -> None:
        metrics = results.metrics
        with self._db.transaction() as session:
            session.execute(
                update(SimulationRun)
                .where(SimulationRun.public_id == public_id)
                .values(
                    status=results.status,
                    end_reason=results.end_reason,
                    finished_at=results.finished_at,
                    window_end=results.window_end,
                    snapshots=results.snapshots,
                    ticks=results.ticks,
                    inputs_sha256=results.inputs_sha256,
                    results_sha256=results.results_sha256,
                    cost_fingerprints=list(results.cost_fingerprints),
                    trades=metrics.trades if metrics else 0,
                    filled=metrics.filled if metrics else 0,
                    net_profit=metrics.net_profit if metrics else None,
                    return_on_capital=metrics.return_on_capital if metrics else None,
                    metrics=metrics.model_dump(mode="json") if metrics else None,
                    sensitivity=(
                        [s.model_dump(mode="json") for s in results.sensitivity]
                        if results.sensitivity is not None
                        else None
                    ),
                )
            )

    def save_backtest(
        self, run: NewRun, trades: Sequence[SimulatedTrade], results: RunResults
    ) -> str:
        """A finished backtest, its trades and results, in one transaction."""

        with self._db.transaction() as session:
            row = self._new_row(run)
            session.add(row)
            session.flush()
            session.add_all([_trade_row(row.id, t) for t in trades])
        self.finish_run(run.public_id, results)
        return run.public_id

    def stop_running(self, kind: RunKind, now: datetime, reason: str) -> int:
        """Close runs of ``kind`` a previous process left RUNNING."""

        with self._db.transaction() as session:
            result = session.execute(
                update(SimulationRun)
                .where(SimulationRun.kind == kind.value, SimulationRun.status == RunStatus.RUNNING)
                .values(
                    status=RunStatus.STOPPED,
                    end_reason=reason,
                    finished_at=func.greatest(SimulationRun.started_at, now),
                )
            )
        return _rowcount(result)

    def list_runs(self, *, kind: RunKind | None, limit: int) -> list[RunRecord]:
        statement = (
            select(SimulationRun, StrategyRecord)
            .join(StrategyRecord, StrategyRecord.id == SimulationRun.strategy_id)
            .order_by(SimulationRun.started_at.desc(), SimulationRun.id.desc())
            .limit(limit)
        )
        if kind is not None:
            statement = statement.where(SimulationRun.kind == kind.value)
        with self._db.transaction() as session:
            return [_run(run, strategy) for run, strategy in session.execute(statement).all()]

    def get_run(self, public_id: str) -> RunRecord | None:
        statement = (
            select(SimulationRun, StrategyRecord)
            .join(StrategyRecord, StrategyRecord.id == SimulationRun.strategy_id)
            .where(SimulationRun.public_id == public_id)
        )
        with self._db.transaction() as session:
            found = session.execute(statement).first()
            return _run(*found) if found is not None else None

    def run_trades(self, public_id: str, *, limit: int | None = None) -> list[SimulatedTrade]:
        """The run's trades in sequence order (all of them without ``limit``)."""

        statement = (
            select(PaperTrade.details)
            .join(SimulationRun, SimulationRun.id == PaperTrade.run_id)
            .where(SimulationRun.public_id == public_id)
            .order_by(PaperTrade.sequence)
        )
        if limit is not None:
            statement = statement.limit(limit)
        with self._db.transaction() as session:
            rows = list(session.execute(statement).scalars())
        return [SimulatedTrade.model_validate(details) for details in rows]

    # --- retention --------------------------------------------------------------------------
    def purge(self, cutoff: datetime) -> int:
        """Delete runs that finished before ``cutoff`` (their trades cascade), in batches."""

        total = 0
        while True:
            old = (
                select(SimulationRun.id)
                .where(SimulationRun.finished_at.is_not(None), SimulationRun.finished_at < cutoff)
                .limit(RETENTION_BATCH_SIZE)
            )
            with self._db.transaction() as session:
                deleted = _rowcount(
                    session.execute(
                        delete(SimulationRun).where(SimulationRun.id.in_(old.scalar_subquery()))
                    )
                )
            total += deleted
            if deleted < RETENTION_BATCH_SIZE:
                return total
