"""Read models of Phase 06 for the API."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Final

from app.domain.currency import get_fiat_currency
from app.domain.performance import compute_metrics, equity_curve
from app.domain.simulation import SimulatedTrade
from app.schemas.simulation import (
    EquityPoint,
    PaperStatusView,
    RunDetailView,
    RunSummaryView,
    StrategyView,
)
from app.services.simulation.backtest import run_limitations
from app.services.simulation.paper import PaperTradingService
from app.services.simulation.repository import RunRecord, StoredStrategy

#: Equity points returned with a run; longer curves keep the newest points.
MAX_EQUITY_POINTS: Final = 2000


def strategy_view(stored: StoredStrategy) -> StrategyView:
    v = stored.version
    return StrategyView(
        key=v.content.key,
        version=v.version,
        content_sha256=v.content_sha256,
        created_at=stored.created_at,
        created_by=stored.created_by,
        strategy=v.content,
    )


def run_summary(run: RunRecord) -> RunSummaryView:
    return RunSummaryView(
        id=run.public_id,
        kind=run.kind,
        status=run.status,
        end_reason=run.end_reason,
        source_data_mode=run.source_data_mode,
        strategy_key=run.strategy.content.key,
        strategy_version=run.strategy.version,
        strategy_sha256=run.strategy.content_sha256,
        fiat=run.strategy.content.fiat,
        seed=run.seed,
        window_start=run.window_start,
        window_end=run.window_end,
        started_at=run.started_at,
        finished_at=run.finished_at,
        trades=run.trades,
        filled=run.filled,
        net_profit=run.net_profit,
        return_on_capital=run.return_on_capital,
        inputs_sha256=run.inputs_sha256,
        results_sha256=run.results_sha256,
    )


def run_detail(run: RunRecord, trades: Sequence[SimulatedTrade], *, now: datetime) -> RunDetailView:
    """``trades`` are all the run's trades: stored ones plus, for a live run, unwritten ones."""

    strategy = run.strategy.content
    metrics = run.metrics
    final = metrics is not None
    if metrics is None:
        metrics = compute_metrics(
            trades,
            capital_limit=strategy.capital_limit,
            window_start=run.window_start,
            window_end=max(run.window_end or now, run.window_start),
            fiat_minor_units=get_fiat_currency(strategy.fiat).minor_units,
        )
    summary = run_summary(run)
    if not final:
        summary = summary.model_copy(
            update={
                "trades": metrics.trades,
                "filled": metrics.filled,
                "net_profit": metrics.net_profit,
                "return_on_capital": metrics.return_on_capital,
            }
        )
    curve = equity_curve(trades)
    return RunDetailView(
        summary=summary,
        strategy=strategy,
        assumptions=run.assumptions,
        assumptions_sha256=run.assumptions.sha256,
        stale_after_seconds=run.stale_after_seconds,
        snapshots=run.snapshots,
        ticks=run.ticks,
        cost_fingerprints=list(run.cost_fingerprints),
        metrics=metrics,
        metrics_final=final,
        sensitivity=list(run.sensitivity) if run.sensitivity is not None else None,
        equity=[EquityPoint(at=at, cumulative_net=v) for at, v in curve[-MAX_EQUITY_POINTS:]],
        equity_truncated=len(curve) > MAX_EQUITY_POINTS,
        limitations=run_limitations(run, run.cost_fingerprints),
    )


def paper_status(service: PaperTradingService) -> PaperStatusView:
    state, simulator = service.state, service.simulator
    sim_state = simulator.state if simulator is not None else None
    strategy = state.strategy
    return PaperStatusView(
        enabled=service.config.enabled,
        active=service.active,
        problem=state.problem,
        run_id=state.run_id,
        strategy_key=strategy.content.key if strategy else None,
        strategy_version=strategy.version if strategy else None,
        started_at=state.started_at,
        last_tick_at=sim_state.last_tick_at if sim_state else None,
        ticks=sim_state.ticks if sim_state else 0,
        detected=sim_state.detected if sim_state else 0,
        open_cycles=sim_state.open_cycles if sim_state else 0,
        capital_locked=sim_state.capital_locked if sim_state else Decimal(0),
        capital_limit=strategy.content.capital_limit if strategy else None,
        trades_total=state.trades_total,
        net_total=state.net_total,
        pending_writes=service.pending_writes,
        last_flush_failed=state.last_flush_failed,
        dropped_trades=state.dropped_trades,
        assumptions=state.assumptions,
        source_data_mode=service.source_data_mode,
    )
