"""Database configuration and migration tests.

Tests marked ``database`` need ``TEST_DATABASE_URL`` pointing at an isolated PostgreSQL
database whose name ends in ``_test``. They are skipped otherwise and refuse to touch any
other database, because they create and drop tables.
"""

from __future__ import annotations

import os
import time
from argparse import Namespace
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database.models import AdvertisementSnapshot, MarketSnapshot, ProviderHealthCheck
from app.database.session import Database, database_name, normalize_database_url
from app.database.types import CryptoAmount, ExchangeRateValue, FiatAmount, RatioValue
from app.domain.ingestion import (
    AlertCondition,
    AlertSeverity,
    AlertType,
    IngestionQuery,
    SnapshotStatus,
    failed_snapshot,
    successful_snapshot,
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
from app.domain.market_analytics import SeriesBucket, spread_series
from app.domain.provider import DataFreshness, DataMode, HealthStatus, ProviderHealth
from app.services.health_records import make_health_recorder
from app.services.ingestion.repository import IngestionRepository, RetentionPolicy
from tests.conftest import client_for, make_settings

SERVICE_DIR = Path(__file__).resolve().parents[1]


# --- pure configuration tests ---------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "postgres://u:p@host/db?sslmode=require",
        "postgresql://u:p@host/db?sslmode=require&channel_binding=require",
        "postgresql+psycopg://u:p@host/db",
    ],
)
def test_database_url_uses_psycopg3_and_keeps_options(url: str) -> None:
    normalized = normalize_database_url(url)
    assert normalized.startswith("postgresql+psycopg://u:p@host/db")
    if "sslmode" in url:
        assert "sslmode=require" in normalized


def test_non_postgres_urls_rejected() -> None:
    with pytest.raises(ValueError):
        normalize_database_url("sqlite:///local.db")


def test_financial_column_types_are_numeric_not_float() -> None:
    for column_type, scale in ((FiatAmount, 8), (CryptoAmount, 18), (ExchangeRateValue, 18)):
        assert (column_type.precision, column_type.scale) == (38, scale)
        assert column_type.asdecimal is True
    assert RatioValue.scale == 10


# --- integration tests (isolated PostgreSQL) ------------------------------------------------


@pytest.fixture(scope="module")
def test_database_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")
    name = database_name(url) or ""
    if not name.endswith("_test"):
        pytest.fail(f"Refusing to run destructive tests against database {name!r}")
    return url


def alembic_config(url: str) -> Config:
    config = Config(str(SERVICE_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(SERVICE_DIR / "migrations"))
    config.cmd_opts = Namespace(x=[f"url={url}"])
    return config


@pytest.fixture(scope="module")
def migrated(test_database_url: str) -> Iterator[Database]:
    config = alembic_config(test_database_url)
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    db = Database(test_database_url, connect_timeout_seconds=5)
    yield db
    db.dispose()


@pytest.mark.database
def test_migration_is_reversible(test_database_url: str) -> None:
    config = alembic_config(test_database_url)
    command.upgrade(config, "head")
    command.downgrade(config, "base")
    db = Database(test_database_url)
    try:
        with db.transaction() as session:
            tables = set(
                session.execute(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                ).scalars()
            )
        assert tables <= {"alembic_version"}
    finally:
        db.dispose()
    command.upgrade(config, "head")


@pytest.mark.database
def test_seeded_reference_data(migrated: Database) -> None:
    with migrated.transaction() as session:
        providers = set(session.execute(text("SELECT id FROM data_providers")).scalars())
        pairs = session.execute(text("SELECT asset_code, fiat_code FROM trading_pairs")).all()
    assert providers == {"mock", "binance"}
    assert [tuple(row) for row in pairs] == [("USDT", "UGX")]


@pytest.mark.database
def test_ping_and_transaction_rollback(migrated: Database) -> None:
    migrated.ping()

    def failing_unit_of_work() -> None:
        with migrated.transaction() as session:
            session.execute(
                text("INSERT INTO trading_pairs (asset_code, fiat_code) VALUES ('USDC', 'KES')")
            )
            raise RuntimeError("abort the unit of work")

    with pytest.raises(RuntimeError):
        failing_unit_of_work()
    with migrated.transaction() as session:
        count = session.execute(
            text("SELECT count(*) FROM trading_pairs WHERE asset_code = 'USDC'")
        ).scalar_one()
    assert count == 0


@pytest.mark.database
def test_constraints_reject_invalid_codes(migrated: Database) -> None:
    from sqlalchemy.exc import IntegrityError

    with pytest.raises(IntegrityError), migrated.transaction() as session:
        session.execute(
            text("INSERT INTO trading_pairs (asset_code, fiat_code) VALUES ('USDT', 'ugx')")
        )


@pytest.mark.database
def test_numeric_round_trip_is_exact(migrated: Database) -> None:
    value = Decimal("123456789012345678901234567890.12345678")
    tiny = Decimal("0.000000000000000001")
    with migrated.transaction() as session:
        fiat = session.execute(text("SELECT CAST(:v AS NUMERIC(38, 8))"), {"v": value}).scalar_one()
        crypto = session.execute(
            text("SELECT CAST(:v AS NUMERIC(38, 18))"), {"v": tiny}
        ).scalar_one()
    assert fiat == value
    assert isinstance(fiat, Decimal)
    assert crypto == tiny


@pytest.mark.database
@pytest.mark.anyio
async def test_health_records_are_persisted(migrated: Database) -> None:
    recorder = make_health_recorder(migrated)
    checked_at = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)
    await recorder(
        ProviderHealth(
            provider_id="binance",
            status=HealthStatus.UNAVAILABLE,
            data_mode=DataMode.LIVE,
            checked_at=checked_at,
            latency_ms=120,
            error_code="PROVIDER_TIMEOUT",
        )
    )
    with migrated.transaction() as session:
        row = session.execute(
            select(ProviderHealthCheck).where(ProviderHealthCheck.checked_at == checked_at)
        ).scalar_one()
        assert (row.provider_id, row.status, row.error_code) == (
            "binance",
            "UNAVAILABLE",
            "PROVIDER_TIMEOUT",
        )
        session.delete(row)


# --- Phase 02: ingestion storage ------------------------------------------------------------

PAIR = TradingPair(asset="USDT", fiat="UGX")
KEY = b"database-test-pseudonym-key-000000"
OBSERVED = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
POLICY = RetentionPolicy(
    advertisement_days=7, market_summary_days=90, health_check_days=30, alert_days=90
)


@pytest.fixture
def repository(migrated: Database) -> Iterator[IngestionRepository]:
    def clean() -> None:
        with migrated.transaction() as session:
            session.execute(text("DELETE FROM market_snapshots"))
            session.execute(text("DELETE FROM provider_alerts"))

    clean()
    yield IngestionRepository(migrated)
    clean()


def ingestion_query(direction: TradeDirection = TradeDirection.USER_BUYS_ASSET) -> IngestionQuery:
    return IngestionQuery(pair=PAIR, direction=direction, payment_method_id="MTNMobileMoney")


def live_ad(price: str, nickname: str) -> MarketAdvertisement:
    return MarketAdvertisement(
        provider_id="binance",
        advertisement_id=f"AD-{price}",
        pair=PAIR,
        direction=TradeDirection.USER_BUYS_ASSET,
        price=Decimal(price),
        available_quantity=Decimal("156.54"),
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
            is_merchant=True,
            month_order_count=698,
            month_completion_ratio=Decimal("0.978"),
            positive_feedback_ratio=Decimal("0.99782844"),
        ),
        data_mode=DataMode.LIVE,
    )


def ok_snapshot(observed_at: datetime, *prices: str):  # type: ignore[no-untyped-def]
    query = ingestion_query()
    page = AdvertisementPage(
        query=AdvertisementQuery(
            pair=PAIR, direction=query.direction, payment_method_id=query.payment_method_id
        ),
        advertisements=tuple(live_ad(p, f"nick-{p}") for p in prices),
        freshness=DataFreshness.live(observed_at, 180),
        truncated_by_provider=True,
    )
    return successful_snapshot(
        query,
        page,
        provider_id="binance",
        data_mode=DataMode.LIVE,
        observed_at=observed_at,
        latency_ms=850,
        pseudonym_key=KEY,
    )


@pytest.mark.database
def test_snapshots_round_trip_exactly_without_nicknames(repository: IngestionRepository) -> None:
    assert repository.insert_snapshots([ok_snapshot(OBSERVED, "4313.00", "4314.85")]) == 1
    db = repository._db
    with db.transaction() as session:
        snapshot = session.execute(select(MarketSnapshot)).scalar_one()
        ads = list(session.execute(select(AdvertisementSnapshot)).scalars())
        assert snapshot.best_price == Decimal("4313.00")
        assert isinstance(snapshot.best_price, Decimal)
        assert snapshot.total_available_quantity == Decimal("313.08")
        assert [a.rank for a in sorted(ads, key=lambda a: a.rank)] == [1, 2]
        assert ads[0].month_completion_ratio == Decimal("0.978")
        assert ads[0].payment_method_ids == ["MTNMobileMoney"]
        columns = set(
            session.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'advertisement_snapshots'"
                )
            ).scalars()
        )
    assert not any("nick" in c for c in columns)
    assert all(len(a.advertiser_key) == 32 for a in ads)


@pytest.mark.database
def test_failed_snapshots_are_stored_and_history_is_ordered(
    repository: IngestionRepository,
) -> None:
    failed = failed_snapshot(
        ingestion_query(),
        provider_id="binance",
        data_mode=DataMode.LIVE,
        observed_at=OBSERVED + timedelta(minutes=1),
        latency_ms=10_000,
        error_code="PROVIDER_TIMEOUT",
    )
    repository.insert_snapshots([failed, ok_snapshot(OBSERVED, "4313.00")])
    points = repository.price_history(
        provider_id="binance",
        pair=PAIR,
        direction=TradeDirection.USER_BUYS_ASSET,
        payment_method_id="MTNMobileMoney",
        since=OBSERVED - timedelta(hours=1),
    )
    assert [p.status for p in points] == [SnapshotStatus.OK, SnapshotStatus.FAILED]
    assert points[0].best_price == Decimal("4313.00")
    assert points[1].error_code == "PROVIDER_TIMEOUT"
    other = repository.price_history(
        provider_id="binance",
        pair=PAIR,
        direction=TradeDirection.USER_SELLS_ASSET,
        payment_method_id="MTNMobileMoney",
        since=OBSERVED - timedelta(hours=1),
    )
    assert other == []


def _summary_row(
    session: Session,
    direction: str,
    minutes: int,
    price: str | None,
    method: str = "MTNMobileMoney",
    *,
    empty: bool = False,
) -> None:
    """A summary row: priced, failed (``price=None``) or an empty book (``empty=True``)."""

    ok = price is not None or empty
    session.execute(
        text(
            "INSERT INTO market_snapshots (provider_id, asset_code, fiat_code, direction, "
            "payment_method_id, data_mode, status, error_code, observed_at, best_price, "
            "total_available_quantity) VALUES ('binance', 'USDT', 'UGX', :direction, :method, "
            "'LIVE', :status, :error, :at, :price, :liquidity)"
        ),
        {
            "direction": direction,
            "method": method,
            "status": "OK" if ok else "FAILED",
            "error": None if ok else "PROVIDER_TIMEOUT",
            "at": OBSERVED + timedelta(minutes=minutes),
            "price": Decimal(price) if price else None,
            "liquidity": Decimal("100.5") if price else (Decimal(0) if empty else None),
        },
    )


@pytest.mark.database
def test_bucketed_history_aggregates_numeric_values_in_sql(
    repository: IngestionRepository,
) -> None:
    with repository._db.transaction() as session:
        for minutes, price in (
            (1, "3700"),
            (3, "3702"),
            (4, None),
            (31, "3710.000000000000000001"),
        ):
            _summary_row(session, "USER_BUYS_ASSET", minutes, price)
        _summary_row(session, "USER_BUYS_ASSET", 5, None, empty=True)  # succeeded, no ads
        _summary_row(session, "USER_SELLS_ASSET", 2, "3760.5")
        _summary_row(session, "USER_SELLS_ASSET", 2, "9999", method="BANK")  # not requested
    kampala = datetime(2000, 1, 1, tzinfo=ZoneInfo("Africa/Kampala"))

    def load(span: timedelta) -> list[SeriesBucket]:
        return repository.bucketed_history(
            provider_id="binance",
            pair=PAIR,
            payment_method_ids=["MTNMobileMoney"],
            since=OBSERVED - timedelta(days=2),
            span=span,
            origin=kampala,
        )

    buy, sell = load(timedelta(hours=1))
    assert (buy.direction, sell.direction) == (
        TradeDirection.USER_BUYS_ASSET,
        TradeDirection.USER_SELLS_ASSET,
    )
    assert buy.start == OBSERVED  # 12:00 UTC is 15:00 in Kampala, a whole hour
    assert (buy.samples, buy.failed, buy.priced) == (5, 1, 3)  # the empty book has no price
    assert (buy.best_min, buy.best_max) == (Decimal("3700"), Decimal("3710.000000000000000001"))
    assert buy.best_avg == Decimal("3704.00000000")  # NUMERIC average, rounded to 8 digits
    assert isinstance(buy.best_avg, Decimal)
    assert buy.liquidity_avg == Decimal("75.375")  # the empty book counts as zero liquidity
    (hour,) = spread_series([buy, sell], buy_method="MTNMobileMoney", sell_method="MTNMobileMoney")
    assert hour.spread == Decimal("56.5")

    five = load(timedelta(minutes=5))
    assert [(b.direction.value, b.start.minute, b.samples) for b in five] == [
        ("USER_BUYS_ASSET", 0, 3),
        ("USER_SELLS_ASSET", 0, 1),
        ("USER_BUYS_ASSET", 5, 1),
        ("USER_BUYS_ASSET", 30, 1),
    ]
    latest = repository.latest_observation(
        provider_id="binance", pair=PAIR, payment_method_ids=["MTNMobileMoney"]
    )
    assert latest == OBSERVED + timedelta(minutes=31)  # successful rows of the requested rails
    assert (
        repository.latest_observation(provider_id="binance", pair=PAIR, payment_method_ids=[])
        is None
    )
    (day_buy, _) = load(timedelta(days=1))
    assert day_buy.start == datetime(2026, 12, 19, 21, 0, tzinfo=UTC)  # Kampala midnight
    assert (
        repository.bucketed_history(
            provider_id="binance",
            pair=PAIR,
            payment_method_ids=[],
            since=OBSERVED,
            span=timedelta(hours=1),
            origin=kampala,
        )
        == []
    )


@pytest.mark.database
def test_snapshot_constraints(repository: IngestionRepository) -> None:
    db = repository._db
    with pytest.raises(IntegrityError), db.transaction() as session:
        session.execute(
            text(
                "INSERT INTO market_snapshots (provider_id, asset_code, fiat_code, direction, "
                "payment_method_id, data_mode, status, error_code, observed_at) VALUES "
                "('binance', 'USDT', 'UGX', 'BUY', 'BANK', 'LIVE', 'OK', NULL, now())"
            )
        )
    with pytest.raises(IntegrityError), db.transaction() as session:
        session.execute(
            text(
                "INSERT INTO market_snapshots (provider_id, asset_code, fiat_code, direction, "
                "payment_method_id, data_mode, status, error_code, observed_at) VALUES "
                "('binance', 'USDT', 'UGX', 'USER_BUYS_ASSET', 'BANK', 'LIVE', 'OK', 'X', now())"
            )
        )


@pytest.mark.database
def test_only_one_open_alert_per_type(repository: IngestionRepository) -> None:
    condition = AlertCondition(
        alert_type=AlertType.DATA_STALE, severity=AlertSeverity.WARNING, message="stale"
    )
    assert repository.open_alert("binance", condition, OBSERVED) is True
    assert repository.open_alert("binance", condition, OBSERVED) is False
    assert [a.alert_type for a in repository.open_alerts("binance")] == [AlertType.DATA_STALE]
    assert repository.resolve_alert("binance", AlertType.DATA_STALE, OBSERVED) is True
    assert repository.resolve_alert("binance", AlertType.DATA_STALE, OBSERVED) is False
    assert repository.open_alert("binance", condition, OBSERVED + timedelta(minutes=5)) is True
    all_alerts = repository.list_alerts(active_only=False, limit=10)
    assert len(all_alerts) == 2
    assert len(repository.list_alerts(active_only=True, limit=10)) == 1


@pytest.mark.database
def test_retention_purges_by_age(repository: IngestionRepository) -> None:
    now = OBSERVED
    repository.insert_snapshots(
        [
            ok_snapshot(now - timedelta(days=100), "4300.00"),  # past every window
            ok_snapshot(now - timedelta(days=10), "4310.00"),  # ads expire, summary stays
            ok_snapshot(now - timedelta(hours=1), "4313.00"),  # kept whole
        ]
    )
    old_alert = AlertCondition(
        alert_type=AlertType.PROVIDER_RATE_LIMITED, severity=AlertSeverity.WARNING, message="x"
    )
    repository.open_alert("binance", old_alert, now - timedelta(days=200))
    repository.resolve_alert("binance", AlertType.PROVIDER_RATE_LIMITED, now - timedelta(days=199))

    result = repository.purge(now, POLICY)

    assert result.market_snapshots == 1
    assert result.advertisements == 2  # the 100-day and 10-day snapshots' ads
    assert result.alerts == 1
    with repository._db.transaction() as session:
        remaining = session.execute(
            select(MarketSnapshot.best_price, MarketSnapshot.ad_count).order_by(
                MarketSnapshot.observed_at
            )
        ).all()
        ad_count = session.execute(text("SELECT count(*) FROM advertisement_snapshots")).scalar()
    assert [tuple(r) for r in remaining] == [(Decimal("4310.00"), 1), (Decimal("4313.00"), 1)]
    assert ad_count == 1
    assert repository.purge(now, POLICY).market_snapshots == 0  # idempotent


@pytest.mark.database
def test_ingestion_runs_end_to_end_through_the_api(
    repository: IngestionRepository, test_database_url: str
) -> None:
    settings = make_settings(
        database_url=test_database_url,
        ingestion_enabled=True,
        ingestion_interval_seconds=30,
        ingestion_request_spacing_seconds=0.5,
        advertiser_pseudonym_key="end-to-end-pseudonym-key-0123456789",
    )
    with client_for(settings) as client:
        deadline = time.monotonic() + 30
        status: dict[str, object] = {}
        while time.monotonic() < deadline:
            status = client.get("/api/v1/ingestion/status").json()["data"]
            if int(str(status["cycles_completed"])) >= 1:
                break
            time.sleep(0.2)
        assert status["running"] is True
        assert status["last_cycle_outcome"] == "SUCCESS"
        assert status["last_flush_at"] is not None

        latest = client.get("/api/v1/markets/snapshots/latest")
        body = latest.json()
        assert body["meta"]["data_mode"] == "MOCK"
        assert len(body["data"]) == 6
        assert all(item["freshness"]["state"] == "MOCK" for item in body["data"])
        assert body["data"][0]["advertisements"][0]["price"] == "4005.00"
        assert "SIMULATED-TRADER" not in latest.text  # nicknames are never exposed

        history = client.get(
            "/api/v1/markets/history",
            params={"direction": "USER_BUYS_ASSET", "payment_method": "MTNMobileMoney"},
        ).json()["data"]
        assert history["points"][0]["status"] == "OK"
        assert history["points"][0]["best_price"] == "4005.000000000000000000"

        aggregate = client.get(
            "/api/v1/markets/history/aggregate",
            params={
                "buy_method": "MTNMobileMoney",
                "sell_method": "MTNMobileMoney",
                "bucket": "5m",
            },
        ).json()
        assert aggregate["meta"]["data_mode"] == "MOCK"
        # The mock provider stamps observations with the real clock, and requests are spaced,
        # so a cycle may straddle a 5-minute boundary: one or more buckets.
        buckets = aggregate["data"]["buckets"]
        assert buckets
        buy = next(b["buy"] for b in buckets if b["buy"] and b["buy"]["best_avg"] is not None)
        assert buy["best_avg"] == "4005.00000000"  # a decimal string, never a float
        assert buy["priced"] >= 1
        assert all(b["spread"] is None or isinstance(b["spread"], str) for b in buckets)
        assert aggregate["data"]["latest_bucket"] == buckets[-1]["start"]

        summary = client.get("/api/v1/analytics/summary", params={"days": 1}).json()["data"]
        assert summary["data_mode"] == "MOCK"
        assert summary["timezone"] == "Africa/Kampala"
        # Freshness of the observations, separate from when the report was generated.
        assert summary["freshness"]["state"] == "MOCK"
        assert summary["freshness"]["observed_at"] is not None
        assert {r["direction"] for r in summary["rails"]} == {"USER_BUYS_ASSET", "USER_SELLS_ASSET"}
        assert sum(day["samples"] for day in summary["uptime"]) >= 6

        assert client.get("/api/v1/alerts", params={"state": "all"}).status_code == 200
        ready = client.get("/ready").json()
        assert next(c for c in ready["checks"] if c["name"] == "ingestion")["status"] == "ok"
