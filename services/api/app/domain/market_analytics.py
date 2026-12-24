"""Market statistics over stored summaries (Phase 04): buckets, gross spreads, analytics.

Pure: storage aggregates the rows (SQL, NUMERIC), this module joins and summarises them. Every
figure here is **gross**: a spread between the best buy and the best sell price, before any fee,
tax or settlement charge. Net figures exist only in ``domain/profitability.py``.

Time series join on bucket start. A bucket with no successful observation on one side has no
spread: nothing is interpolated or carried forward.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from enum import StrEnum
from typing import Final
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict

from app.domain.market import TradeDirection
from app.domain.precision import RATIO_STORAGE_SCALE, financial_context, quantize, round_rate

#: Averages are shown to 8 digits; the storage scale (18) only adds noise.
AVERAGE_SCALE: Final = 8


class Bucket(StrEnum):
    FIVE_MINUTES = "5m"
    HOUR = "1h"
    DAY = "1d"

    @property
    def span(self) -> timedelta:
        return _SPANS[self]

    @property
    def max_hours(self) -> int:
        """The longest window a bucket size may cover, so a response stays small."""

        return _MAX_HOURS[self]


_SPANS: Final = {
    Bucket.FIVE_MINUTES: timedelta(minutes=5),
    Bucket.HOUR: timedelta(hours=1),
    Bucket.DAY: timedelta(days=1),
}
_MAX_HOURS: Final = {Bucket.FIVE_MINUTES: 72, Bucket.HOUR: 24 * 30, Bucket.DAY: 24 * 90}


class _Value(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SeriesBucket(_Value):
    """One series (rail and direction) over one bucket, as storage aggregated it."""

    payment_method_id: str
    direction: TradeDirection
    start: AwareDatetime
    #: Successful and failed polling attempts in the bucket.
    samples: int
    failed: int
    #: Successful attempts that found a price. An empty book succeeds without one: it counts
    #: towards uptime and (as zero) towards liquidity, but not towards the price average.
    priced: int
    best_min: Decimal | None
    best_max: Decimal | None
    best_avg: Decimal | None
    liquidity_avg: Decimal | None


class SpreadBucket(_Value):
    start: AwareDatetime
    buy: SeriesBucket | None
    sell: SeriesBucket | None
    #: Average best sell minus average best buy. None unless both sides have a price.
    spread: Decimal | None
    #: ``spread / buy average``, for comparison only. None with ``spread``.
    spread_ratio: Decimal | None


def average(value: Decimal | None) -> Decimal | None:
    return None if value is None else round_rate(value, AVERAGE_SCALE)


def _ratio(numerator: Decimal, denominator: Decimal) -> Decimal | None:
    if denominator <= 0:
        return None
    with financial_context():
        return quantize(numerator / denominator, RATIO_STORAGE_SCALE, ROUND_HALF_EVEN)


def spread_series(
    buckets: Iterable[SeriesBucket], *, buy_method: str, sell_method: str
) -> list[SpreadBucket]:
    """Join the buy side of ``buy_method`` with the sell side of ``sell_method``, oldest first."""

    buys: dict[datetime, SeriesBucket] = {}
    sells: dict[datetime, SeriesBucket] = {}
    for item in buckets:
        if (
            item.direction is TradeDirection.USER_BUYS_ASSET
            and item.payment_method_id == buy_method
        ):
            buys[item.start] = item
        if (
            item.direction is TradeDirection.USER_SELLS_ASSET
            and item.payment_method_id == sell_method
        ):
            sells[item.start] = item
    result: list[SpreadBucket] = []
    for start in sorted(buys.keys() | sells.keys()):
        buy, sell = buys.get(start), sells.get(start)
        spread = ratio = None
        if buy and sell and buy.best_avg is not None and sell.best_avg is not None:
            with financial_context():
                spread = sell.best_avg - buy.best_avg
            ratio = _ratio(spread, buy.best_avg)
        result.append(
            SpreadBucket(start=start, buy=buy, sell=sell, spread=spread, spread_ratio=ratio)
        )
    return result


# ----------------------------------------------------------------------------------------
# Analytics summary (from hourly buckets)
# ----------------------------------------------------------------------------------------


class RailStats(_Value):
    payment_method_id: str
    direction: TradeDirection
    samples: int
    failed: int
    #: Successful attempts / all attempts. None without attempts.
    uptime_ratio: Decimal | None
    #: Price averaged over observations that had a price; liquidity over every successful one.
    best_avg: Decimal | None
    liquidity_avg: Decimal | None


class DailySpread(_Value):
    day: date
    hours: int
    spread_min: Decimal
    spread_avg: Decimal
    spread_max: Decimal
    #: Hours whose average gross spread was above zero.
    positive_hours: int


class HourlySpread(_Value):
    hour: int  # 0-23, operator time zone
    days: int
    spread_avg: Decimal


class PairStats(_Value):
    buy_method: str
    sell_method: str
    hours: int
    positive_hours: int
    spread_avg: Decimal | None
    spread_max: Decimal | None
    daily: tuple[DailySpread, ...]
    by_hour: tuple[HourlySpread, ...]


class DailyUptime(_Value):
    day: date
    samples: int
    failed: int
    uptime_ratio: Decimal | None
    alerts_opened: int


class MarketAnalytics(_Value):
    rails: tuple[RailStats, ...]
    pairs: tuple[PairStats, ...]
    uptime: tuple[DailyUptime, ...]


def _mean(values: Sequence[Decimal]) -> Decimal:
    with financial_context():
        return round_rate(sum(values, Decimal(0)) / len(values), AVERAGE_SCALE)


def _weighted(pairs: Sequence[tuple[Decimal | None, int]]) -> Decimal | None:
    known = [(value, weight) for value, weight in pairs if value is not None and weight > 0]
    total = sum(weight for _, weight in known)
    if not total:
        return None
    with financial_context():
        return round_rate(sum((v * w for v, w in known), Decimal(0)) / total, AVERAGE_SCALE)


def _rail_stats(buckets: Sequence[SeriesBucket]) -> list[RailStats]:
    grouped: dict[tuple[str, TradeDirection], list[SeriesBucket]] = defaultdict(list)
    for item in buckets:
        grouped[(item.payment_method_id, item.direction)].append(item)
    stats = []
    for (method, direction), items in sorted(grouped.items()):
        samples = sum(i.samples for i in items)
        failed = sum(i.failed for i in items)
        stats.append(
            RailStats(
                payment_method_id=method,
                direction=direction,
                samples=samples,
                failed=failed,
                uptime_ratio=_ratio(Decimal(samples - failed), Decimal(samples)),
                best_avg=_weighted([(i.best_avg, i.priced) for i in items]),
                liquidity_avg=_weighted([(i.liquidity_avg, i.samples - i.failed) for i in items]),
            )
        )
    return stats


def _pair_stats(
    buckets: Sequence[SeriesBucket], buy_method: str, sell_method: str, zone: ZoneInfo
) -> PairStats:
    priced = [
        (s.start.astimezone(zone), s.spread)
        for s in spread_series(buckets, buy_method=buy_method, sell_method=sell_method)
        if s.spread is not None
    ]
    by_day: dict[date, list[Decimal]] = defaultdict(list)
    by_hour: dict[int, list[Decimal]] = defaultdict(list)
    for local, spread in priced:
        by_day[local.date()].append(spread)
        by_hour[local.hour].append(spread)
    spreads = [spread for _, spread in priced]
    return PairStats(
        buy_method=buy_method,
        sell_method=sell_method,
        hours=len(spreads),
        positive_hours=sum(1 for s in spreads if s > 0),
        spread_avg=_mean(spreads) if spreads else None,
        spread_max=max(spreads, default=None),
        daily=tuple(
            DailySpread(
                day=day,
                hours=len(values),
                spread_min=min(values),
                spread_avg=_mean(values),
                spread_max=max(values),
                positive_hours=sum(1 for v in values if v > 0),
            )
            for day, values in sorted(by_day.items())
        ),
        by_hour=tuple(
            HourlySpread(hour=hour, days=len(values), spread_avg=_mean(values))
            for hour, values in sorted(by_hour.items())
        ),
    )


def market_analytics(
    hourly: Sequence[SeriesBucket],
    *,
    methods: Sequence[str],
    alerts_opened: Iterable[datetime],
    timezone: str,
) -> MarketAnalytics:
    """Summarise hourly buckets: per rail, per rail pair (buy on one, sell on another), per day.

    Days and hours of the day are in the operator's time zone.
    """

    zone = ZoneInfo(timezone)
    days: dict[date, list[int]] = defaultdict(lambda: [0, 0, 0])  # samples, failed, alerts
    for item in hourly:
        totals = days[item.start.astimezone(zone).date()]
        totals[0] += item.samples
        totals[1] += item.failed
    for opened in alerts_opened:
        days[opened.astimezone(zone).date()][2] += 1
    return MarketAnalytics(
        rails=tuple(_rail_stats(hourly)),
        pairs=tuple(_pair_stats(hourly, buy, sell, zone) for buy in methods for sell in methods),
        uptime=tuple(
            DailyUptime(
                day=day,
                samples=samples,
                failed=failed,
                uptime_ratio=_ratio(Decimal(samples - failed), Decimal(samples)),
                alerts_opened=alerts,
            )
            for day, (samples, failed, alerts) in sorted(days.items())
        ),
    )
