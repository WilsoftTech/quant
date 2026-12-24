"""Gross spreads and analytics over bucketed market summaries (pure domain, no database)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.domain.market import TradeDirection
from app.domain.market_analytics import (
    Bucket,
    SeriesBucket,
    market_analytics,
    spread_series,
)

D = Decimal
BUY, SELL = TradeDirection.USER_BUYS_ASSET, TradeDirection.USER_SELLS_ASSET
MTN, AIRTEL = "MTNMobileMoney", "airtelmoney"
# 21:00 UTC is midnight in Kampala (UTC+3).
T0 = datetime(2026, 12, 20, 21, 0, tzinfo=UTC)


def bucket(
    method: str,
    direction: TradeDirection,
    hour: int,
    price: str | None,
    *,
    samples: int = 60,
    failed: int = 0,
    priced: int | None = None,
    liquidity: str | None = "1000",
) -> SeriesBucket:
    value = D(price) if price is not None else None
    ok = samples - failed
    return SeriesBucket(
        payment_method_id=method,
        direction=direction,
        start=T0 + timedelta(hours=hour),
        samples=samples,
        failed=failed,
        priced=(ok if value is not None else 0) if priced is None else priced,
        best_min=value,
        best_max=value,
        best_avg=value,
        liquidity_avg=D(liquidity) if liquidity is not None else None,
    )


def test_bucket_sizes_bound_the_window() -> None:
    assert Bucket("5m").span == timedelta(minutes=5)
    assert (Bucket.FIVE_MINUTES.max_hours, Bucket.HOUR.max_hours, Bucket.DAY.max_hours) == (
        72,
        720,
        2160,
    )


def test_spread_is_sell_minus_buy_and_never_interpolated() -> None:
    rows = [
        bucket(MTN, BUY, 0, "3700"),
        bucket(MTN, SELL, 0, "3760.5"),
        bucket(MTN, BUY, 1, "3710"),  # no sell observation in hour 1
        bucket(MTN, SELL, 2, "3750"),  # no buy observation in hour 2
        bucket(AIRTEL, SELL, 0, "9999"),  # another rail is ignored
    ]
    series = spread_series(rows, buy_method=MTN, sell_method=MTN)
    assert [s.start for s in series] == [T0, T0 + timedelta(hours=1), T0 + timedelta(hours=2)]
    assert series[0].spread == D("60.5")
    assert series[0].spread_ratio == D("0.0163513514")  # 60.5 / 3700, 10 digits
    assert [s.spread for s in series[1:]] == [None, None]
    assert series[1].sell is None
    assert series[2].buy is None


def test_a_failed_bucket_has_no_price_and_no_spread() -> None:
    rows = [bucket(MTN, BUY, 0, None, failed=60), bucket(MTN, SELL, 0, "3760")]
    (only,) = spread_series(rows, buy_method=MTN, sell_method=MTN)
    assert only.spread is None
    assert only.spread_ratio is None


def test_cross_rail_spread_buys_on_one_rail_and_sells_on_the_other() -> None:
    rows = [bucket(MTN, BUY, 0, "3700"), bucket(AIRTEL, SELL, 0, "3790")]
    (cross,) = spread_series(rows, buy_method=MTN, sell_method=AIRTEL)
    assert cross.spread == D("90")
    assert spread_series(rows, buy_method=AIRTEL, sell_method=MTN) == []  # neither side observed


def test_analytics_by_rail_pair_day_and_hour_in_the_operator_time_zone() -> None:
    rows = [
        bucket(MTN, BUY, 0, "3700", samples=60, failed=0),
        bucket(MTN, SELL, 0, "3750", samples=60, failed=0),
        bucket(MTN, BUY, 1, "3710", samples=60, failed=30, liquidity="2000"),
        bucket(MTN, SELL, 1, "3700", samples=60, failed=0),  # negative spread
        bucket(MTN, BUY, 24, "3700"),  # the next local day, hour 0
        bucket(MTN, SELL, 24, "3720"),
    ]
    alerts = [T0 + timedelta(hours=2), T0 + timedelta(hours=25)]
    stats = market_analytics(rows, methods=[MTN], alerts_opened=alerts, timezone="Africa/Kampala")

    buy = next(r for r in stats.rails if r.direction is BUY)
    assert (buy.samples, buy.failed) == (180, 30)
    assert buy.uptime_ratio == D("0.8333333333")
    # Weighted by successful observations: (3700*60 + 3710*30 + 3700*60) / 150.
    assert buy.best_avg == D("3702")
    assert buy.liquidity_avg == D("1200")

    (pair,) = stats.pairs
    assert (pair.buy_method, pair.sell_method) == (MTN, MTN)
    assert (pair.hours, pair.positive_hours) == (3, 2)
    assert pair.spread_max == D("50")
    assert pair.spread_avg == D("20")  # (50 - 10 + 20) / 3
    first, second = pair.daily
    assert str(first.day) == "2026-12-21"
    assert str(second.day) == "2026-12-22"
    assert (first.spread_min, first.spread_avg, first.spread_max) == (D("-10"), D("20"), D("50"))
    assert first.positive_hours == 1
    assert [(h.hour, h.days, h.spread_avg) for h in pair.by_hour] == [
        (0, 2, D("35")),
        (1, 1, D("-10")),
    ]

    day_one, day_two = stats.uptime
    assert (day_one.samples, day_one.failed, day_one.alerts_opened) == (240, 30, 1)
    assert day_one.uptime_ratio == D("0.875")
    assert (day_two.samples, day_two.alerts_opened) == (120, 1)


def test_analytics_without_data_is_empty_not_zero() -> None:
    stats = market_analytics([], methods=[MTN, AIRTEL], alerts_opened=[], timezone="UTC")
    assert stats.rails == ()
    assert stats.uptime == ()
    assert len(stats.pairs) == 4  # every ordered rail pair
    assert all(p.spread_avg is None and p.spread_max is None and p.hours == 0 for p in stats.pairs)


@pytest.mark.parametrize("value", ["3700.123456789", "0.000000001"])
def test_spread_arithmetic_is_exact_decimal(value: str) -> None:
    rows = [bucket(MTN, BUY, 0, value), bucket(MTN, SELL, 0, "3800")]
    (only,) = spread_series(rows, buy_method=MTN, sell_method=MTN)
    assert only.spread == D("3800") - D(value)


def test_price_average_is_weighted_by_observations_that_had_a_price() -> None:
    # Hour 0: one price of 4000 and 59 empty books (successful, no price, zero liquidity).
    # Hour 1: 60 prices of 4400. The price average must not count the empty books.
    rows = [
        bucket(MTN, BUY, 0, "4000", samples=60, priced=1, liquidity="0"),
        bucket(MTN, BUY, 1, "4400", samples=60, priced=60, liquidity="1000"),
    ]
    (rail,) = market_analytics(rows, methods=[MTN], alerts_opened=[], timezone="UTC").rails
    # (4000 x 1 + 4400 x 60) / 61, to 8 places.
    assert rail.best_avg == D("4393.44262295")
    # Liquidity and uptime still count every successful observation, empty books included.
    assert rail.liquidity_avg == D("500")
    assert rail.uptime_ratio == D("1")
