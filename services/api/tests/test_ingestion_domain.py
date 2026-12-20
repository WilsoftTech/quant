"""Pure ingestion rules: query plan, summaries, storage records, backoff and alerts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.domain.ingestion import (
    PSEUDONYM_LENGTH,
    AlertSeverity,
    AlertType,
    CycleOutcome,
    IngestionQuery,
    SnapshotRecord,
    SnapshotStatus,
    advertisement_record,
    cycle_outcome,
    evaluate_alerts,
    failed_snapshot,
    fit_scale,
    is_stale,
    next_delay_seconds,
    plan_queries,
    pseudonymize_advertiser,
    successful_snapshot,
    summarize,
)
from app.domain.market import (
    AdvertisementPage,
    AdvertisementQuery,
    LimitUnit,
    MarketAdvertisement,
    MerchantStatistics,
    OrderLimits,
    TradeDirection,
    TradingPair,
)
from app.domain.provider import DataFreshness, DataMode

PAIR = TradingPair(asset="USDT", fiat="UGX")
NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
KEY = b"k" * 32


def ad(
    price: str,
    *,
    nickname: str = "trader",
    merchant: bool = False,
    quantity: str = "100",
    completion: str | None = "0.978",
    direction: TradeDirection = TradeDirection.USER_BUYS_ASSET,
) -> MarketAdvertisement:
    return MarketAdvertisement(
        provider_id="binance",
        advertisement_id=f"AD-{price}",
        pair=PAIR,
        direction=direction,
        price=Decimal(price),
        available_quantity=Decimal(quantity),
        limits=OrderLimits(
            minimum=Decimal("4.63"),
            maximum=Decimal("2086.71"),
            unit=LimitUnit.ASSET,
            unit_verified=False,
        ),
        payment_method_ids=("MTNMobileMoney",),
        payment_window_minutes=15,
        merchant=MerchantStatistics(
            nickname=nickname,
            is_merchant=merchant,
            month_order_count=698,
            month_completion_ratio=Decimal(completion) if completion else None,
            positive_feedback_ratio=Decimal("0.99782844"),
        ),
        data_mode=DataMode.LIVE,
    )


def page(direction: TradeDirection, *ads: MarketAdvertisement) -> AdvertisementPage:
    return AdvertisementPage(
        query=AdvertisementQuery(
            pair=PAIR, direction=direction, payment_method_id="MTNMobileMoney"
        ),
        advertisements=ads,
        freshness=DataFreshness.live(NOW, 180),
        truncated_by_provider=False,
    )


def query(direction: TradeDirection = TradeDirection.USER_BUYS_ASSET) -> IngestionQuery:
    return IngestionQuery(pair=PAIR, direction=direction, payment_method_id="MTNMobileMoney")


# --- query plan -----------------------------------------------------------------------------


def test_plan_covers_every_method_and_direction_in_stable_order() -> None:
    plan = plan_queries((PAIR,), ("MTNMobileMoney", "airtelmoney", "BANK"))
    assert len(plan) == 6
    assert [q.key for q in plan[:2]] == [
        "USDT/UGX:USER_BUYS_ASSET:MTNMobileMoney",
        "USDT/UGX:USER_SELLS_ASSET:MTNMobileMoney",
    ]
    assert len({q.key for q in plan}) == 6
    assert plan[0].to_advertisement_query(20).payment_method_id == "MTNMobileMoney"


# --- summaries ------------------------------------------------------------------------------


def test_summary_best_price_follows_the_users_direction() -> None:
    buy = summarize(
        page(TradeDirection.USER_BUYS_ASSET, ad("4313.00", merchant=True), ad("4320.50"))
    )
    assert (buy.best_price, buy.worst_price) == (Decimal("4313.00"), Decimal("4320.50"))
    sell = summarize(page(TradeDirection.USER_SELLS_ASSET, ad("4342.00"), ad("4330.00")))
    assert (sell.best_price, sell.worst_price) == (Decimal("4342.00"), Decimal("4330.00"))
    assert buy.merchant_ad_count == 1
    assert buy.total_available_quantity == Decimal("200")


def test_summary_of_empty_page_has_no_prices() -> None:
    summary = summarize(page(TradeDirection.USER_BUYS_ASSET))
    assert summary.ad_count == 0
    assert summary.best_price is None
    assert summary.total_available_quantity == Decimal(0)


def test_summary_sums_quantities_exactly() -> None:
    summary = summarize(
        page(
            TradeDirection.USER_BUYS_ASSET,
            ad("1", quantity="0.1"),
            ad("2", quantity="0.2"),
        )
    )
    assert summary.total_available_quantity == Decimal("0.3")  # never 0.30000000000000004


# --- pseudonyms and storage records ---------------------------------------------------------


def test_pseudonym_is_stable_keyed_and_not_the_nickname() -> None:
    first = pseudonymize_advertiser(KEY, "binance", "advertiser_1_01")
    assert first == pseudonymize_advertiser(KEY, "binance", "advertiser_1_01")
    assert len(first) == PSEUDONYM_LENGTH
    assert "advertiser" not in first
    assert first != pseudonymize_advertiser(b"x" * 32, "binance", "advertiser_1_01")
    assert first != pseudonymize_advertiser(KEY, "okx", "advertiser_1_01")
    with pytest.raises(ValueError):
        pseudonymize_advertiser(b"", "binance", "advertiser_1_01")


def test_advertisement_record_rounds_ratios_at_the_storage_boundary() -> None:
    record = advertisement_record(1, ad("4313.00", completion="0.12345678901234"), KEY)
    assert record.month_completion_ratio == Decimal("0.1234567890")  # NUMERIC(20, 10)
    assert str(record.positive_feedback_ratio) == "0.99782844"  # fits: kept as reported
    assert str(record.price) == "4313.00"  # provider scale kept, no invented digits
    assert record.limit_unit is LimitUnit.ASSET
    assert record.limit_unit_verified is False
    assert "trader" not in record.model_dump_json()


def test_successful_snapshot_ranks_ads_and_never_stores_nicknames() -> None:
    record = successful_snapshot(
        query(),
        page(
            TradeDirection.USER_BUYS_ASSET, ad("4313", nickname="alice"), ad("4314", nickname="bob")
        ),
        provider_id="binance",
        data_mode=DataMode.LIVE,
        observed_at=NOW,
        latency_ms=120,
        pseudonym_key=KEY,
    )
    assert record.status is SnapshotStatus.OK
    assert [a.rank for a in record.advertisements] == [1, 2]
    dumped = record.model_dump_json()
    assert "alice" not in dumped
    assert "bob" not in dumped


def test_snapshot_record_consistency_is_enforced() -> None:
    failed = failed_snapshot(
        query(),
        provider_id="binance",
        data_mode=DataMode.LIVE,
        observed_at=NOW,
        latency_ms=5,
        error_code="PROVIDER_TIMEOUT",
    )
    assert failed.summary is None
    with pytest.raises(ValidationError):
        SnapshotRecord(
            query=query(),
            provider_id="binance",
            data_mode=DataMode.LIVE,
            status=SnapshotStatus.OK,
            observed_at=NOW,
            error_code="PROVIDER_TIMEOUT",
        )
    with pytest.raises(ValidationError):
        SnapshotRecord(
            query=query(),
            provider_id="binance",
            data_mode=DataMode.LIVE,
            status=SnapshotStatus.FAILED,
            observed_at=NOW,
        )


@pytest.mark.parametrize(
    ("value", "scale", "expected"),
    [
        ("4313.00", 18, "4313.00"),
        ("0.12345678905", 10, "0.1234567890"),  # half-even at the boundary
        ("0.12345678915", 10, "0.1234567892"),
        ("1E+3", 2, "1E+3"),
    ],
)
def test_fit_scale_rounds_only_when_needed(value: str, scale: int, expected: str) -> None:
    assert str(fit_scale(Decimal(value), scale)) == expected


def test_cycle_outcome() -> None:
    assert cycle_outcome(6, 6) is CycleOutcome.SUCCESS
    assert cycle_outcome(2, 6) is CycleOutcome.PARTIAL
    assert cycle_outcome(0, 6) is CycleOutcome.FAILED
    with pytest.raises(ValueError):
        cycle_outcome(0, 0)


# --- scheduling -----------------------------------------------------------------------------


@pytest.mark.parametrize("jitter", [0.0, 0.5, 0.999])
def test_normal_delay_never_undercuts_the_interval(jitter: float) -> None:
    delay = next_delay_seconds(interval=60, backoff_level=0, max_backoff=900, jitter=jitter)
    assert 60 <= delay <= 66


def test_backoff_grows_exponentially_and_respects_the_cap() -> None:
    delays = [
        next_delay_seconds(interval=60, backoff_level=level, max_backoff=900, jitter=0.999)
        for level in range(1, 8)
    ]
    assert delays[0] == pytest.approx(120, rel=0.01)
    assert delays[1] == pytest.approx(240, rel=0.01)
    assert all(d <= 900 for d in delays)
    assert delays[-1] == pytest.approx(900, rel=0.01)
    low = next_delay_seconds(interval=60, backoff_level=1, max_backoff=900, jitter=0.0)
    assert low == pytest.approx(96)  # 120 * 0.8
    assert next_delay_seconds(interval=60, backoff_level=99, max_backoff=900, jitter=0) >= 60


@pytest.mark.parametrize(
    ("interval", "level", "cap", "jitter"),
    [(0, 0, 900, 0.1), (60, -1, 900, 0.1), (60, 0, 30, 0.1), (60, 0, 900, 1.0)],
)
def test_invalid_backoff_arguments(interval: float, level: int, cap: float, jitter: float) -> None:
    with pytest.raises(ValueError):
        next_delay_seconds(interval=interval, backoff_level=level, max_backoff=cap, jitter=jitter)


# --- alerts ---------------------------------------------------------------------------------


def test_staleness_rules() -> None:
    start = NOW - timedelta(seconds=100)
    assert not is_stale(NOW - timedelta(seconds=60), now=NOW, running_since=start, stale_after=180)
    assert is_stale(NOW - timedelta(seconds=181), now=NOW, running_since=start, stale_after=180)
    # Never succeeded: stale only after the service had a fair chance.
    assert not is_stale(None, now=NOW, running_since=start, stale_after=180)
    assert is_stale(None, now=NOW, running_since=NOW - timedelta(hours=1), stale_after=180)


def test_alert_evaluation() -> None:
    quiet = evaluate_alerts(
        consecutive_failed_cycles=2,
        failure_threshold=3,
        rate_limited=False,
        stale_queries=0,
        total_queries=6,
        stale_after_seconds=180,
    )
    assert quiet == {}
    loud = evaluate_alerts(
        consecutive_failed_cycles=3,
        failure_threshold=3,
        rate_limited=True,
        stale_queries=6,
        total_queries=6,
        stale_after_seconds=180,
    )
    assert set(loud) == set(AlertType)
    assert loud[AlertType.PROVIDER_UNAVAILABLE].severity is AlertSeverity.CRITICAL
    assert loud[AlertType.DATA_STALE].message.startswith("6 of 6")
