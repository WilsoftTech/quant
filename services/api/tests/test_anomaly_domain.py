"""Statistical anomaly detector (Phase 08): deterministic, robust, tested on synthetic data."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.domain.anomaly import (
    AnomalyKind,
    AnomalySeverity,
    DetectorConfig,
    MerchantShareBucket,
    detect_anomalies,
    mad,
    median,
    robust_score,
)
from app.domain.market import TradeDirection
from app.domain.market_analytics import SeriesBucket
from tests.ai_helpers import BUY, SELL, bucket

TARGET = datetime(2026, 12, 26, 8, 0, tzinfo=UTC)
METHODS = ("MTNMobileMoney", "airtelmoney")


def history(
    values: list[str],
    *,
    method: str = "MTNMobileMoney",
    direction: TradeDirection = BUY,
    **kw: object,
) -> list[SeriesBucket]:
    """Hourly buckets ending at TARGET (the last value is the target hour)."""

    start = TARGET - timedelta(hours=len(values) - 1)
    return [
        bucket(method, direction, start + timedelta(hours=i), v, **kw)  # type: ignore[arg-type]
        for i, v in enumerate(values)
    ]


def noisy(base: int, count: int, seed: int = 7) -> list[str]:
    rng = random.Random(seed)  # noqa: S311 - deterministic synthetic data
    return [str(base + rng.randint(-5, 5)) for _ in range(count)]


def test_median_and_mad() -> None:
    values = [Decimal(v) for v in ("1", "2", "3", "4", "100")]
    assert median(values) == Decimal(3)
    assert mad(values, Decimal(3)) == Decimal(1)
    assert median([Decimal(1), Decimal(2)]) == Decimal("1.5")
    with pytest.raises(ValueError):
        median([])


def test_outliers_do_not_move_the_baseline() -> None:
    baseline = [Decimal(3800)] * 30 + [Decimal(10_000)] * 3  # a few earlier spikes
    score, centre, _ = robust_score(Decimal(3805), baseline, DetectorConfig())
    assert centre == Decimal(3800)
    assert abs(score) < Decimal("3.5")


def test_a_price_spike_is_detected_and_a_normal_hour_is_not() -> None:
    normal = history([*noisy(3800, 48), "3802"])
    assert detect_anomalies(normal, target=TARGET, methods=METHODS) == []

    spiked = history([*noisy(3800, 48), "3900"])
    found = detect_anomalies(spiked, target=TARGET, methods=METHODS)
    assert [a.kind for a in found] == [AnomalyKind.PRICE_OUTLIER]
    anomaly = found[0]
    assert anomaly.series == "MTNMobileMoney:USER_BUYS_ASSET"
    assert anomaly.value == Decimal(3900)
    assert anomaly.score > Decimal("3.5")
    assert anomaly.severity is AnomalySeverity.HIGH
    assert anomaly.key == f"PRICE_OUTLIER:MTNMobileMoney:USER_BUYS_ASSET:{TARGET.isoformat()}"


def test_detection_is_deterministic_and_ignores_extra_history() -> None:
    buckets = history([*noisy(3800, 200), "3900"])
    first = detect_anomalies(buckets, target=TARGET, methods=METHODS)
    again = detect_anomalies(list(reversed(buckets)), target=TARGET, methods=METHODS)
    assert first == again
    # Buckets older than the 7-day baseline change nothing.
    recent = [b for b in buckets if b.start >= TARGET - timedelta(days=7)]
    assert detect_anomalies(recent, target=TARGET, methods=METHODS) == first
    assert first[0].baseline_points == 24 * 7


def test_too_short_a_baseline_is_not_judged() -> None:
    buckets = history([*noisy(3800, 10), "9000"])
    assert detect_anomalies(buckets, target=TARGET, methods=METHODS) == []


def test_a_flat_baseline_uses_the_floor_instead_of_dividing_by_zero() -> None:
    flat = history(["3800"] * 48 + ["3801"])
    assert detect_anomalies(flat, target=TARGET, methods=METHODS) == []  # 1 UGX on 3800: noise
    jump = history(["3800"] * 48 + ["3850"])
    assert [a.kind for a in detect_anomalies(jump, target=TARGET, methods=METHODS)] == [
        AnomalyKind.PRICE_OUTLIER
    ]


def test_liquidity_is_flagged_only_when_it_drops() -> None:
    def liquidity(last: str) -> list[SeriesBucket]:
        values = noisy(1000, 48)
        start = TARGET - timedelta(hours=48)
        return [
            bucket("MTNMobileMoney", BUY, start + timedelta(hours=i), "3800", liquidity=v)
            for i, v in enumerate([*values, last])
        ]

    assert detect_anomalies(liquidity("5000"), target=TARGET, methods=METHODS) == []
    found = detect_anomalies(liquidity("100"), target=TARGET, methods=METHODS)
    assert [a.kind for a in found] == [AnomalyKind.LIQUIDITY_DROP]
    assert found[0].score < 0


def test_provider_instability_needs_failures_and_only_counts_upwards() -> None:
    start = TARGET - timedelta(hours=48)
    calm = [bucket("BANK", BUY, start + timedelta(hours=i), "3900") for i in range(48)]
    one_failure = [*calm, bucket("BANK", BUY, TARGET, "3900", failed=1)]
    assert detect_anomalies(one_failure, target=TARGET, methods=("BANK",)) == []
    many = [*calm, bucket("BANK", BUY, TARGET, "3900", failed=30)]
    found = detect_anomalies(many, target=TARGET, methods=("BANK",))
    assert [a.kind for a in found] == [AnomalyKind.PROVIDER_INSTABILITY]
    assert found[0].value == Decimal("0.5")


def test_a_spread_outlier_between_two_rails() -> None:
    buys = history([*noisy(3800, 48), "3800"])
    sells = history([*noisy(3820, 48, seed=3), "3900"], method="airtelmoney", direction=SELL)
    found = detect_anomalies(buys + sells, target=TARGET, methods=METHODS)
    kinds = {(a.kind, a.series) for a in found}
    assert (AnomalyKind.SPREAD_OUTLIER, "MTNMobileMoney>airtelmoney") in kinds
    spread = next(a for a in found if a.kind is AnomalyKind.SPREAD_OUTLIER)
    assert spread.buy_method == "MTNMobileMoney"
    assert spread.sell_method == "airtelmoney"
    assert spread.direction is None
    assert spread.payment_method_id is None


def test_merchant_share_shift() -> None:
    start = TARGET - timedelta(hours=48)
    shares = [
        MerchantShareBucket(
            payment_method_id="MTNMobileMoney",
            direction=BUY,
            start=start + timedelta(hours=i),
            observations=60,
            share=Decimal("0.8") if i < 48 else Decimal("0.1"),
        )
        for i in range(49)
    ]
    found = detect_anomalies([], target=TARGET, methods=METHODS, merchant_shares=shares)
    assert [a.kind for a in found] == [AnomalyKind.MERCHANT_SHARE_SHIFT]


def test_threshold_is_configurable() -> None:
    buckets = history([*noisy(3800, 48), "3812"])
    assert detect_anomalies(buckets, target=TARGET, methods=METHODS) == []
    strict = DetectorConfig(threshold=Decimal("1.5"))
    assert detect_anomalies(buckets, target=TARGET, methods=METHODS, config=strict)
