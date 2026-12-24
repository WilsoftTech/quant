"""Builders for simulation tests: recorded snapshots and strategies. Every number is fictitious."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from app.domain.ingestion import (
    AdvertisementRecord,
    IngestionQuery,
    SnapshotRecord,
    SnapshotStatus,
    SnapshotSummary,
)
from app.domain.market import TradeDirection
from app.domain.profitability import ResolvedCosts
from app.domain.provider import DataMode
from app.domain.simulation import BacktestOutcome, run_backtest
from app.domain.strategy import ExecutionAssumptions, Strategy
from tests.cost_helpers import MTN, T0, verified_book
from tests.opportunity_helpers import PAIR, ad

D = Decimal
BUY, SELL = TradeDirection.USER_BUYS_ASSET, TradeDirection.USER_SELLS_ASSET
STALE_AFTER = 180
INTERVAL = timedelta(seconds=60)


def snapshot(
    direction: TradeDirection,
    at: datetime,
    *ads: AdvertisementRecord,
    rail: str = MTN,
    mode: DataMode = DataMode.LIVE,
    provider: str = "binance",
) -> SnapshotRecord:
    prices = [x.price for x in ads]
    lowest_first = direction is BUY
    return SnapshotRecord(
        query=IngestionQuery(pair=PAIR, direction=direction, payment_method_id=rail),
        provider_id=provider,
        data_mode=mode,
        status=SnapshotStatus.OK,
        observed_at=at,
        latency_ms=100,
        summary=SnapshotSummary(
            ad_count=len(ads),
            best_price=(min(prices) if lowest_first else max(prices)) if ads else None,
            worst_price=(max(prices) if lowest_first else min(prices)) if ads else None,
            total_available_quantity=sum((x.available_quantity for x in ads), D(0)),
            merchant_ad_count=len(ads),
        ),
        advertisements=tuple(ads),
    )


def buy_ad(advertisement_id: str = "b1", price: str = "3700", **kw: Any) -> AdvertisementRecord:
    return ad(advertisement_id, price=price, key="b" * 32, **kw)


def sell_ad(advertisement_id: str = "s1", price: str = "3760", **kw: Any) -> AdvertisementRecord:
    return ad(advertisement_id, price=price, key="c" * 32, **kw)


Market = Callable[[int, datetime], Iterable[SnapshotRecord]]


def constant(tick: int, at: datetime) -> list[SnapshotRecord]:
    """The same two ads every minute: buy at 3,700, sell at 3,760."""

    return [snapshot(BUY, at, buy_ad()), snapshot(SELL, at, sell_ad())]


def recorded(market: Market = constant, minutes: int = 180) -> list[SnapshotRecord]:
    records: list[SnapshotRecord] = []
    for tick in range(minutes):
        records.extend(market(tick, T0 + tick * INTERVAL))
    return sorted(records, key=lambda r: r.observed_at)


def strategy(**overrides: Any) -> Strategy:
    values: dict[str, Any] = {
        "key": "test-strategy",
        "description": "Fictitious strategy",
        "asset": "USDT",
        "fiat": "UGX",
        "capital_limit": D("100000000"),
        "max_open_cycles": 10,
    }
    return Strategy.model_validate({**values, **overrides})


def costs_from(costs: ResolvedCosts | None = None) -> Callable[[datetime], ResolvedCosts]:
    resolved = costs or ResolvedCosts(verified_book(), T0.date())
    return lambda _moment: resolved


def backtest(
    records: list[SnapshotRecord],
    assumptions: ExecutionAssumptions | None = None,
    *,
    seed: int = 7,
    plan: Strategy | None = None,
    costs: ResolvedCosts | None = None,
    mode: DataMode = DataMode.LIVE,
    end: datetime | None = None,
) -> BacktestOutcome:
    return run_backtest(
        records,
        strategy=plan or strategy(),
        assumptions=assumptions or ExecutionAssumptions.frictionless(),
        seed=seed,
        costs_at=costs_from(costs),
        data_mode=mode,
        stale_after_seconds=STALE_AFTER,
        end=end or (records[-1].observed_at if records else T0),
    )
