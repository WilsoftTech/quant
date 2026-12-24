"""Backtests from stored snapshots, and their verification by replay (Phase 06).

Run by the operator CLI (``scripts/simulation.py``), never by the API, which stays GET-only
(docs/decisions/0017). Snapshots are streamed from the database in chunks, so a week of
advertisements never sits in memory at once. Costs are the verified tariffs as stored now,
applied with the dates in effect on each simulated day.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Final
from zoneinfo import ZoneInfo

from app.domain.costs import CostBook
from app.domain.currency import get_fiat_currency
from app.domain.performance import Metrics, ScenarioResult, compute_metrics, scenarios
from app.domain.profitability import ResolvedCosts
from app.domain.provider import DataMode
from app.domain.simulation import BacktestOutcome, CostsAt, run_backtest
from app.domain.strategy import ExecutionAssumptions, RunKind, Strategy
from app.services.simulation.repository import (
    NewRun,
    RunRecord,
    RunResults,
    RunStatus,
    SimulationRepository,
    SnapshotStream,
    StoredStrategy,
)

#: Shown with every run. Results describe a simulation, never a trade.
LIMITATIONS: Final = (
    "Simulated (PAPER): no order was placed, and no result here is a realized profit.",
    "Fills between snapshots are modelled, not observed: snapshots are about a minute apart "
    "and show only the top 20 advertisements of each slice.",
    "Delays, failure rates and their costs are assumptions, not measurements, until Phase 07 "
    "reconciliation provides real execution data.",
    "Advertisement history is kept 7 days (ADR 0008), so a backtest covers at most that.",
    "A net figure exists only where every charge on the route is verified (ADR 0012). Without "
    "verified costs no cycle can be entered.",
    "Past results do not predict future ones.",
)


#: ``MockMarketDataProvider.provider_id``. Simulation code imports nothing from providers.
MOCK_PROVIDER_ID: Final = "mock"


def data_mode_of(provider_id: str) -> DataMode:
    return DataMode.MOCK if provider_id == MOCK_PROVIDER_ID else DataMode.LIVE


def costs_by_day(book: CostBook | None, timezone: str) -> CostsAt:
    """The costs in effect on each instant's local day; one resolution per day."""

    zone = ZoneInfo(timezone)
    memo: dict[date, ResolvedCosts] = {}

    def at(moment: datetime) -> ResolvedCosts:
        day = moment.astimezone(zone).date()
        if day not in memo:
            memo[day] = ResolvedCosts(book, day)
        return memo[day]

    return at


def run_limitations(run: RunRecord | None, cost_fingerprints: tuple[str, ...]) -> list[str]:
    found = list(LIMITATIONS)
    if not cost_fingerprints:
        found.append(
            "No verified settlement profile applied during this window: the profitability gate "
            "blocked every net figure, so the strategy could not enter any cycle."
        )
    if run is not None and run.source_data_mode is DataMode.MOCK:
        found.append("Replayed MOCK data: simulated prices can never pass the gate.")
    return found


@dataclass(frozen=True, slots=True)
class BacktestRequest:
    strategy: StoredStrategy
    since: datetime
    until: datetime
    seed: int
    assumptions: ExecutionAssumptions
    stale_after_seconds: int
    created_by: str
    sensitivity: bool = True


@dataclass(frozen=True, slots=True)
class BacktestReport:
    public_id: str
    outcome: BacktestOutcome
    metrics: Metrics
    sensitivity: tuple[ScenarioResult, ...] | None
    skipped_without_ads: int


def _replay(
    repository: SimulationRepository,
    strategy: Strategy,
    *,
    since: datetime,
    until: datetime,
    seed: int,
    assumptions: ExecutionAssumptions,
    stale_after_seconds: int,
    costs_at: CostsAt,
    stream: SnapshotStream | None = None,
) -> BacktestOutcome:
    records = repository.snapshots(
        provider_id=strategy.provider_id,
        pair=strategy.pair,
        since=since,
        until=until,
        stream=stream,
    )
    return run_backtest(
        records,
        strategy=strategy,
        assumptions=assumptions,
        seed=seed,
        costs_at=costs_at,
        data_mode=data_mode_of(strategy.provider_id),
        stale_after_seconds=stale_after_seconds,
        end=until,
    )


def _metrics(
    strategy: Strategy, outcome: BacktestOutcome, since: datetime, until: datetime
) -> Metrics:
    return compute_metrics(
        outcome.trades,
        capital_limit=strategy.capital_limit,
        window_start=since,
        window_end=until,
        fiat_minor_units=get_fiat_currency(strategy.fiat).minor_units,
    )


def run_and_store(
    repository: SimulationRepository,
    book: CostBook | None,
    request: BacktestRequest,
    *,
    timezone: str,
    now: Callable[[], datetime],
) -> BacktestReport:
    """Run a backtest (and its sensitivity sweep), store it with its trades, and report it."""

    if request.until <= request.since:
        raise ValueError("the window must end after it starts")
    strategy = request.strategy.version.content
    costs_at = costs_by_day(book, timezone)
    started = now()
    stream = SnapshotStream()

    def replay(
        assumptions: ExecutionAssumptions, into: SnapshotStream | None = None
    ) -> BacktestOutcome:
        return _replay(
            repository,
            strategy,
            since=request.since,
            until=request.until,
            seed=request.seed,
            assumptions=assumptions,
            stale_after_seconds=request.stale_after_seconds,
            costs_at=costs_at,
            stream=into,
        )

    outcome = replay(request.assumptions, stream)
    metrics = _metrics(strategy, outcome, request.since, request.until)
    sensitivity: tuple[ScenarioResult, ...] | None = None
    if request.sensitivity:
        results = []
        for scenario in scenarios(request.assumptions):
            same = scenario.assumptions == request.assumptions
            found = outcome if same else replay(scenario.assumptions)
            m = _metrics(strategy, found, request.since, request.until)
            results.append(
                ScenarioResult(
                    name=scenario.name,
                    description=scenario.description,
                    assumptions_sha256=scenario.assumptions.sha256,
                    filled=m.filled,
                    net_profit=m.net_profit,
                    hit_rate=m.hit_rate,
                    return_on_capital=m.return_on_capital,
                    max_drawdown=m.max_drawdown,
                    results_sha256=found.results_sha256,
                )
            )
        sensitivity = tuple(results)
    run = NewRun(
        kind=RunKind.BACKTEST,
        strategy_id=request.strategy.id,
        provider_id=strategy.provider_id,
        source_data_mode=data_mode_of(strategy.provider_id),
        seed=request.seed,
        assumptions=request.assumptions,
        stale_after_seconds=request.stale_after_seconds,
        window_start=request.since,
        created_by=request.created_by,
        started_at=started,
    )
    repository.save_backtest(
        run,
        outcome.trades,
        RunResults(
            status=RunStatus.COMPLETED,
            finished_at=max(now(), started),
            window_end=request.until,
            snapshots=outcome.snapshots,
            ticks=outcome.ticks,
            inputs_sha256=outcome.inputs_sha256,
            results_sha256=outcome.results_sha256,
            cost_fingerprints=outcome.cost_fingerprints,
            metrics=metrics,
            sensitivity=sensitivity,
        ),
    )
    return BacktestReport(
        public_id=run.public_id,
        outcome=outcome,
        metrics=metrics,
        sensitivity=sensitivity,
        skipped_without_ads=stream.skipped_without_ads,
    )


@dataclass(frozen=True, slots=True)
class Verification:
    """Whether a stored backtest is reproduced bit for bit from its recorded inputs and seed."""

    inputs_match: bool
    results_match: bool
    costs_match: bool
    snapshots: int
    skipped_without_ads: int

    @property
    def reproduced(self) -> bool:
        return self.inputs_match and self.results_match


def verify(
    repository: SimulationRepository, book: CostBook | None, run: RunRecord, *, timezone: str
) -> Verification:
    if run.kind is not RunKind.BACKTEST or run.window_end is None:
        raise ValueError("only a finished backtest can be replayed")
    stream = SnapshotStream()
    outcome = _replay(
        repository,
        run.strategy.content,
        since=run.window_start,
        until=run.window_end,
        seed=run.seed,
        assumptions=run.assumptions,
        stale_after_seconds=run.stale_after_seconds,
        costs_at=costs_by_day(book, timezone),
        stream=stream,
    )
    return Verification(
        inputs_match=outcome.inputs_sha256 == run.inputs_sha256,
        results_match=outcome.results_sha256 == run.results_sha256,
        costs_match=outcome.cost_fingerprints == run.cost_fingerprints,
        snapshots=outcome.snapshots,
        skipped_without_ads=stream.skipped_without_ads,
    )
