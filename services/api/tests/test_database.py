"""Database configuration and migration tests.

Tests marked ``database`` need ``TEST_DATABASE_URL`` pointing at an isolated PostgreSQL
database whose name ends in ``_test``. They are skipped otherwise and refuse to touch any
other database, because they create and drop tables.
"""

from __future__ import annotations

import os
from argparse import Namespace
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select, text

from app.database.models import ProviderHealthCheck
from app.database.session import Database, database_name, normalize_database_url
from app.database.types import CryptoAmount, ExchangeRateValue, FiatAmount, RatioValue
from app.domain.provider import DataMode, HealthStatus, ProviderHealth
from app.services.health_records import make_health_recorder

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
