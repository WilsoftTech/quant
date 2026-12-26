"""Statistical anomaly detection over stored hourly buckets (Phase 08, docs/decisions/0021).

Pure and deterministic: the same buckets, target hour and configuration always give the same
anomalies, in the same order. No model is involved. Each detector compares the value of one
series in the **target hour** with the same series over the preceding baseline window, using
robust statistics (median and median absolute deviation, MAD):

``score = 0.6745 * (value - median) / scale``, with ``scale = max(MAD, floor)``.

The 0.6745 factor makes the score comparable to a z-score for normally distributed data, and the
median and MAD are not moved by the outliers they look for. ``floor`` keeps a perfectly flat
baseline (MAD 0) from turning a tiny change into an infinite score: it is a fraction of the
median, or an absolute minimum for series whose median is zero (failure ratios).

Detectors:

* ``PRICE_OUTLIER``: the average best price of a rail and direction, both ways.
* ``SPREAD_OUTLIER``: the gross spread of a rail pair (buy on one, sell on another), both ways.
* ``LIQUIDITY_DROP``: the average visible quantity of a rail and direction, downwards only.
* ``PROVIDER_INSTABILITY``: the share of failed polling attempts, upwards only, and only with at
  least ``min_failed`` failures in the target hour.
* ``MERCHANT_SHARE_SHIFT``: the share of advertisements placed by merchants, both ways.

Every figure is gross market data. An anomaly says "this hour is unusual for this series"; it is
never a trading signal.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from enum import StrEnum
from typing import Final

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.domain.market import TradeDirection
from app.domain.market_analytics import SeriesBucket, spread_series
from app.domain.precision import financial_context, quantize

#: Scales a MAD to the standard deviation of a normal distribution.
MAD_TO_SIGMA: Final = Decimal("0.6745")
SCORE_SCALE: Final = 4
VALUE_SCALE: Final = 8


class AnomalyKind(StrEnum):
    PRICE_OUTLIER = "PRICE_OUTLIER"
    SPREAD_OUTLIER = "SPREAD_OUTLIER"
    LIQUIDITY_DROP = "LIQUIDITY_DROP"
    PROVIDER_INSTABILITY = "PROVIDER_INSTABILITY"
    MERCHANT_SHARE_SHIFT = "MERCHANT_SHARE_SHIFT"


class AnomalySeverity(StrEnum):
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class _Value(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DetectorConfig(_Value):
    #: |score| at or above which a value is anomalous. Twice this is HIGH.
    threshold: Decimal = Field(default=Decimal("3.5"), gt=0, le=100)
    #: Baseline hours a series needs before it is judged at all.
    min_baseline_points: int = Field(default=24, ge=3, le=10_000)
    baseline: timedelta = Field(default=timedelta(days=7))
    #: The MAD is never taken below this fraction of the baseline median ...
    relative_floor: Decimal = Field(default=Decimal("0.001"), ge=0, le=1)
    #: ... nor below this absolute value (for ratios whose median is 0).
    absolute_floor: Decimal = Field(default=Decimal("0.01"), ge=0)
    #: PROVIDER_INSTABILITY needs at least this many failed attempts in the target hour.
    min_failed: int = Field(default=2, ge=1, le=1000)


class MerchantShareBucket(_Value):
    """Share of advertisements placed by merchants in one series and hour (from storage)."""

    payment_method_id: str
    direction: TradeDirection
    start: AwareDatetime
    #: Successful observations that listed at least one advertisement.
    observations: int
    share: Decimal | None


class Anomaly(_Value):
    key: str
    kind: AnomalyKind
    severity: AnomalySeverity
    #: ``RAIL:DIRECTION`` for a series, ``BUY_RAIL>SELL_RAIL`` for a pair.
    series: str
    payment_method_id: str | None
    direction: TradeDirection | None
    buy_method: str | None
    sell_method: str | None
    bucket_start: AwareDatetime
    value: Decimal
    baseline_median: Decimal
    baseline_mad: Decimal
    score: Decimal
    baseline_points: int


def median(values: Sequence[Decimal]) -> Decimal:
    if not values:
        raise ValueError("median of no values")
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    with financial_context():
        return (ordered[middle - 1] + ordered[middle]) / 2


def mad(values: Sequence[Decimal], centre: Decimal) -> Decimal:
    with financial_context():
        return median([abs(v - centre) for v in values])


def robust_score(
    value: Decimal, baseline: Sequence[Decimal], config: DetectorConfig
) -> tuple[Decimal, Decimal, Decimal]:
    """(score, median, MAD) of ``value`` against ``baseline``."""

    centre = median(baseline)
    spread = mad(baseline, centre)
    with financial_context():
        scale = max(spread, abs(centre) * config.relative_floor, config.absolute_floor)
        score = MAD_TO_SIGMA * (value - centre) / scale
    return quantize(score, SCORE_SCALE, ROUND_HALF_EVEN), centre, spread


def _round(value: Decimal) -> Decimal:
    return quantize(value, VALUE_SCALE, ROUND_HALF_EVEN)


class _Judge:
    def __init__(self, target: datetime, config: DetectorConfig) -> None:
        self.target = target
        self.config = config
        self.found: list[Anomaly] = []

    def judge(
        self,
        *,
        kind: AnomalyKind,
        series: str,
        points: dict[datetime, Decimal],
        upward: bool = True,
        downward: bool = True,
        method: str | None = None,
        direction: TradeDirection | None = None,
        pair: tuple[str, str] | None = None,
    ) -> None:
        value = points.get(self.target)
        if value is None:
            return
        start = self.target - self.config.baseline
        baseline = [v for at, v in points.items() if start <= at < self.target]
        if len(baseline) < self.config.min_baseline_points:
            return
        score, centre, spread = robust_score(value, baseline, self.config)
        if not (
            (upward and score >= self.config.threshold)
            or (downward and score <= -self.config.threshold)
        ):
            return
        high = abs(score) >= 2 * self.config.threshold
        self.found.append(
            Anomaly(
                key=f"{kind.value}:{series}:{self.target.isoformat()}",
                kind=kind,
                severity=AnomalySeverity.HIGH if high else AnomalySeverity.MEDIUM,
                series=series,
                payment_method_id=method,
                direction=direction,
                buy_method=pair[0] if pair else None,
                sell_method=pair[1] if pair else None,
                bucket_start=self.target,
                value=_round(value),
                baseline_median=_round(centre),
                baseline_mad=_round(spread),
                score=score,
                baseline_points=len(baseline),
            )
        )


def _failure_ratio(bucket: SeriesBucket) -> Decimal | None:
    if bucket.samples <= 0:
        return None
    with financial_context():
        return Decimal(bucket.failed) / Decimal(bucket.samples)


def detect_anomalies(
    hourly: Iterable[SeriesBucket],
    *,
    target: datetime,
    methods: Sequence[str],
    merchant_shares: Iterable[MerchantShareBucket] = (),
    config: DetectorConfig | None = None,
) -> list[Anomaly]:
    """Anomalies of the hour starting at ``target``, sorted by key.

    ``hourly`` must cover ``target`` and the baseline before it. Buckets outside that window are
    ignored, so passing more history changes nothing.
    """

    config = config or DetectorConfig()
    buckets = list(hourly)
    judge = _Judge(target, config)

    by_series: dict[tuple[str, TradeDirection], list[SeriesBucket]] = defaultdict(list)
    for item in buckets:
        by_series[(item.payment_method_id, item.direction)].append(item)
    for (method, direction), items in sorted(by_series.items()):
        series = f"{method}:{direction.value}"
        prices = {i.start: i.best_avg for i in items if i.best_avg is not None}
        judge.judge(
            kind=AnomalyKind.PRICE_OUTLIER,
            series=series,
            points=prices,
            method=method,
            direction=direction,
        )
        liquidity = {i.start: i.liquidity_avg for i in items if i.liquidity_avg is not None}
        judge.judge(
            kind=AnomalyKind.LIQUIDITY_DROP,
            series=series,
            points=liquidity,
            upward=False,
            method=method,
            direction=direction,
        )
        failures = {i.start: r for i in items if (r := _failure_ratio(i)) is not None}
        current = next((i for i in items if i.start == target), None)
        if current is not None and current.failed >= config.min_failed:
            judge.judge(
                kind=AnomalyKind.PROVIDER_INSTABILITY,
                series=series,
                points=failures,
                downward=False,
                method=method,
                direction=direction,
            )

    for buy in methods:
        for sell in methods:
            spreads = {
                s.start: s.spread
                for s in spread_series(buckets, buy_method=buy, sell_method=sell)
                if s.spread is not None
            }
            judge.judge(
                kind=AnomalyKind.SPREAD_OUTLIER,
                series=f"{buy}>{sell}",
                points=spreads,
                pair=(buy, sell),
            )

    shares: dict[tuple[str, TradeDirection], dict[datetime, Decimal]] = defaultdict(dict)
    for share in merchant_shares:
        if share.share is not None and share.observations > 0:
            shares[(share.payment_method_id, share.direction)][share.start] = share.share
    for (method, direction), points in sorted(shares.items()):
        judge.judge(
            kind=AnomalyKind.MERCHANT_SHARE_SHIFT,
            series=f"{method}:{direction.value}",
            points=points,
            method=method,
            direction=direction,
        )

    return sorted(judge.found, key=lambda a: a.key)
