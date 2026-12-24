"""API schemas for paper trading and backtests (Phase 06). Read only, every payload PAPER.

Simulated results are never market data: ``result_mode`` is always ``PAPER``, and
``source_data_mode`` says whether the replayed snapshots were LIVE or MOCK. Decimals serialize as
strings.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict

from app.domain.performance import Metrics, ScenarioResult
from app.domain.provider import DataMode
from app.domain.simulation import SimulatedTrade
from app.domain.strategy import ExecutionAssumptions, ResultMode, RunKind, Strategy


class _Schema(BaseModel):
    model_config = ConfigDict(extra="forbid")


RunListKind = Literal["all", "BACKTEST", "PAPER"]


class StrategyView(_Schema):
    key: str
    version: int
    content_sha256: str
    created_at: AwareDatetime
    created_by: str
    strategy: Strategy


class RunSummaryView(_Schema):
    id: str
    kind: RunKind
    status: str
    end_reason: str | None
    result_mode: ResultMode = ResultMode.PAPER
    source_data_mode: DataMode
    strategy_key: str
    strategy_version: int
    strategy_sha256: str
    fiat: str
    seed: int
    window_start: AwareDatetime
    window_end: AwareDatetime | None
    started_at: AwareDatetime
    finished_at: AwareDatetime | None
    trades: int
    filled: int
    net_profit: Decimal | None
    return_on_capital: Decimal | None
    inputs_sha256: str | None
    results_sha256: str | None


class EquityPoint(_Schema):
    at: AwareDatetime
    cumulative_net: Decimal


class RunDetailView(_Schema):
    summary: RunSummaryView
    strategy: Strategy
    assumptions: ExecutionAssumptions
    assumptions_sha256: str
    stale_after_seconds: int
    snapshots: int
    ticks: int
    cost_fingerprints: list[str]
    #: Stored for finished runs; computed from the trades so far for a running one.
    metrics: Metrics
    metrics_final: bool
    sensitivity: list[ScenarioResult] | None
    equity: list[EquityPoint]
    equity_truncated: bool
    limitations: list[str]


class CycleListView(_Schema):
    """The simulated cycles of a run (newest ``limit`` of ``total``)."""

    result_mode: ResultMode = ResultMode.PAPER
    run_id: str
    total: int
    cycles: list[SimulatedTrade]


class PaperStatusView(_Schema):
    result_mode: ResultMode = ResultMode.PAPER
    enabled: bool
    active: bool
    #: Why an enabled runner is not running, e.g. STRATEGY_NOT_FOUND.
    problem: str | None
    run_id: str | None
    strategy_key: str | None
    strategy_version: int | None
    started_at: AwareDatetime | None
    last_tick_at: AwareDatetime | None
    ticks: int
    detected: int
    open_cycles: int
    capital_locked: Decimal
    capital_limit: Decimal | None
    trades_total: int
    net_total: Decimal
    pending_writes: int
    last_flush_failed: bool
    dropped_trades: int
    assumptions: ExecutionAssumptions | None
    source_data_mode: DataMode
