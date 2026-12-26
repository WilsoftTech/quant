"""AI storage, detection and API reads against an isolated PostgreSQL test database (_test).

Skipped without TEST_DATABASE_URL. Reuses the migrated-database fixtures of test_database.py.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.database.models import MarketSnapshot
from app.database.session import Database
from app.domain.anomaly import AnomalyKind, DetectorConfig
from app.domain.intelligence import NOT_IN_DATA
from app.domain.provider import DataMode
from app.services.ai.facts import FactSource, build_fact_sheet
from app.services.ai.repository import AIRepository, OutputKind, OutputStatus
from app.services.ai.service import AnomalyDetector, IntelligenceService
from app.services.ingestion.repository import IngestionRepository
from tests.ai_helpers import BUY, PAIR, SELL, ScriptedModel, config
from tests.conftest import client_for, make_settings
from tests.test_database import migrated, test_database_url  # noqa: F401 - pytest fixtures

pytestmark = pytest.mark.database

NOW = datetime(2026, 12, 26, 9, 30, tzinfo=UTC)
TARGET = datetime(2026, 12, 26, 8, 0, tzinfo=UTC)
METHODS = ("MTNMobileMoney", "airtelmoney")


@pytest.fixture
def db(migrated: Database) -> Iterator[Database]:  # noqa: F811
    def clean() -> None:
        with migrated.transaction() as session:
            session.execute(
                text("TRUNCATE ai_outputs, anomalies, advertisement_snapshots, market_snapshots")
            )

    clean()
    yield migrated
    clean()


def snapshot(
    at: datetime,
    method: str,
    direction: object,
    price: str,
    *,
    provider: str = "binance",
    quantity: str = "1000",
    ads: int = 10,
    merchants: int = 8,
) -> MarketSnapshot:
    return MarketSnapshot(
        provider_id=provider,
        asset_code="USDT",
        fiat_code="UGX",
        direction=getattr(direction, "value", direction),
        payment_method_id=method,
        data_mode="LIVE" if provider == "binance" else "MOCK",
        status="OK",
        observed_at=at,
        latency_ms=500,
        ad_count=ads,
        truncated_by_provider=False,
        best_price=Decimal(price),
        worst_price=Decimal(price),
        total_available_quantity=Decimal(quantity),
        merchant_ad_count=merchants,
    )


def seed_market(db: Database, *, spike: str = "3800", provider: str = "binance") -> None:
    """49 hours of MTN buy and Airtel sell snapshots, two per hour; the last hour is TARGET."""

    rows = []
    for hour in range(48, -1, -1):
        start = TARGET - timedelta(hours=hour)
        for minute in (10, 40):
            at = start + timedelta(minutes=minute)
            price = spike if hour == 0 else str(3800 + (hour % 3))
            rows.append(snapshot(at, "MTNMobileMoney", BUY, price, provider=provider))
            rows.append(
                snapshot(at, "airtelmoney", SELL, "3820", provider=provider, quantity="500")
            )
    with db.transaction() as session:
        session.add_all(rows)


def detector(db: Database, provider: str = "binance") -> AnomalyDetector:
    return AnomalyDetector(
        ingestion=IngestionRepository(db),
        ai=AIRepository(db),
        provider_id=provider,
        data_mode=DataMode.LIVE if provider == "binance" else DataMode.MOCK,
        pair=PAIR,
        methods=METHODS,
        config=DetectorConfig(),
        timezone="Africa/Kampala",
    )


def test_detection_over_storage_is_idempotent(db: Database) -> None:
    seed_market(db, spike="3900")
    first = detector(db).detect_hour(TARGET, now=NOW)
    kinds = sorted(a.kind for a in first.found)
    assert AnomalyKind.PRICE_OUTLIER in kinds
    assert AnomalyKind.SPREAD_OUTLIER in kinds  # the spike narrows MTN -> Airtel
    assert first.stored == len(first.found)
    again = detector(db).detect_hour(TARGET, now=NOW + timedelta(minutes=5))
    assert again.found == first.found
    assert again.stored == 0
    stored = AIRepository(db).list_anomalies(since=TARGET, limit=50)
    assert {s.anomaly.key for s in stored} == {a.key for a in first.found}
    price = next(s for s in stored if s.anomaly.kind is AnomalyKind.PRICE_OUTLIER)
    assert price.anomaly.value == Decimal(3900)
    assert price.threshold == Decimal("3.5")
    assert price.detected_at == NOW  # the first detection is kept


def test_a_calm_hour_stores_nothing(db: Database) -> None:
    seed_market(db)
    assert detector(db).detect_hour(TARGET, now=NOW).found == ()


def test_anomaly_constraints(db: Database) -> None:
    with pytest.raises(IntegrityError), db.transaction() as session:
        session.execute(
            text(
                "INSERT INTO anomalies (public_id, anomaly_key, provider_id, data_mode, "
                "asset_code, fiat_code, kind, severity, series, payment_method_id, bucket_start, "
                "value, baseline_median, baseline_mad, score, threshold, baseline_points, "
                "detected_at) VALUES (gen_random_uuid(), 'k', 'binance', 'LIVE', 'USDT', 'UGX', "
                "'SPREAD_OUTLIER', 'HIGH', 's', 'MTNMobileMoney', now(), 1, 1, 1, 9, 3.5, 24, "
                "now())"
            )
        )


def test_fact_inputs_from_storage(db: Database) -> None:
    seed_market(db)
    repository = AIRepository(db)
    latest = repository.latest_prices(provider_id="binance", pair=PAIR, payment_method_ids=METHODS)
    assert [(p.payment_method_id, p.direction) for p in latest] == [
        ("MTNMobileMoney", BUY),
        ("airtelmoney", SELL),
    ]
    assert latest[0].observed_at == TARGET + timedelta(minutes=40)
    shares = repository.merchant_shares(
        provider_id="binance",
        pair=PAIR,
        payment_method_ids=METHODS,
        since=TARGET,
        span=timedelta(hours=1),
        origin=datetime(2000, 1, 1, tzinfo=UTC),
    )
    assert {s.share for s in shares} == {Decimal("0.8")}
    source = FactSource(
        ingestion=IngestionRepository(db),
        ai=repository,
        provider_id="binance",
        data_mode=DataMode.LIVE,
        pair=PAIR,
        methods=METHODS,
        timezone="Africa/Kampala",
    )
    sheet = build_fact_sheet(source.gather(NOW, 24))
    labels = [f.label for f in sheet.facts]
    assert "Latest best price on MTNMobileMoney, buying USDT" in labels
    assert any(f.sources == (f"snapshot:{latest[0].snapshot_id}",) for f in sheet.facts)


@pytest.mark.anyio
async def test_outputs_round_trip_and_count_towards_the_caps(db: Database) -> None:
    seed_market(db)
    repository = AIRepository(db)
    source = FactSource(
        ingestion=IngestionRepository(db),
        ai=repository,
        provider_id="binance",
        data_mode=DataMode.LIVE,
        pair=PAIR,
        methods=METHODS,
        timezone="Africa/Kampala",
    )
    model = ScriptedModel(["Prices were steady [F2].", "The price is 1 UGX [F2].", NOT_IN_DATA])
    ai = IntelligenceService(
        config(max_requests_per_day=3),
        model=model,
        store=repository,
        facts=source,
        clock=lambda: NOW,
    )
    verified = await ai.commentary(now=NOW)
    rejected = await ai.commentary(now=NOW)
    answered = await ai.ask("What is the MTN price?", now=NOW)
    capped = await ai.commentary(now=NOW)
    assert [o.status for o in (verified, rejected, answered, capped)] == [
        OutputStatus.VERIFIED,
        OutputStatus.REJECTED,
        OutputStatus.NOT_IN_DATA,
        OutputStatus.FAILED,
    ]
    assert capped.error_code == "AI_DAILY_REQUEST_CAP"
    usage = repository.usage_since(NOW - timedelta(hours=1))
    assert (usage.requests, usage.tokens) == (3, 360)
    loaded = repository.get_output(verified.id)
    assert loaded is not None
    assert loaded.sheet == verified.sheet
    assert loaded.sheet_sha256 == verified.sheet.digest()
    shown = repository.list_outputs(
        limit=10, statuses=[OutputStatus.VERIFIED, OutputStatus.NOT_IN_DATA]
    )
    assert {o.id for o in shown} == {verified.id, answered.id}
    answers = repository.list_outputs(limit=10, kind=OutputKind.ANSWER)
    assert [o.question for o in answers] == ["What is the MTN price?"]
    assert repository.purge(outputs_before=NOW + timedelta(seconds=1), anomalies_before=TARGET) == (
        4,
        0,
    )


def test_ai_api_reads_shown_outputs_and_anomalies(db: Database, test_database_url: str) -> None:  # noqa: F811
    seed_market(db, spike="3900", provider="mock")
    detector(db, provider="mock").detect_hour(TARGET, now=NOW)
    repository = AIRepository(db)
    with db.transaction() as session:
        session.execute(text("UPDATE anomalies SET bucket_start = now() - interval '2 hours'"))
    settings = make_settings(database_url=test_database_url)
    with client_for(settings) as client:
        anomalies = client.get("/api/v1/ai/anomalies", params={"hours": 24})
        assert anomalies.status_code == 200
        body = anomalies.json()
        assert body["meta"]["data_mode"] == "MOCK"
        assert {a["kind"] for a in body["data"]} >= {"PRICE_OUTLIER"}
        assert all(isinstance(a["score"], str) for a in body["data"])  # decimals as strings

        assert client.get("/api/v1/ai/outputs").json()["data"] == []
        status = client.get("/api/v1/ai/status").json()["data"]
        assert status["storage_configured"] is True
        assert status["enabled"] is False
    assert repository.list_outputs(limit=1) == []


@pytest.mark.anyio
async def test_rejected_text_is_never_served(db: Database, test_database_url: str) -> None:  # noqa: F811
    seed_market(db, provider="mock")
    repository = AIRepository(db)
    source = FactSource(
        ingestion=IngestionRepository(db),
        ai=repository,
        provider_id="mock",
        data_mode=DataMode.MOCK,
        pair=PAIR,
        methods=METHODS,
        timezone="Africa/Kampala",
    )
    model = ScriptedModel(["SECRET-INVENTED 4242 UGX [F2].", "Prices were steady [F2]."])
    ai = IntelligenceService(
        config(),
        model=model,
        store=repository,
        facts=source,
    )
    rejected = await ai.commentary()
    verified = await ai.commentary()
    settings = make_settings(database_url=test_database_url)
    with client_for(settings) as client:
        listed = client.get("/api/v1/ai/outputs").json()["data"]
        assert [o["id"] for o in listed] == [verified.id]
        assert listed[0]["text"] == "Prices were steady [F2]."
        assert [f["id"] for f in listed[0]["facts"]] == ["F2"]
        assert listed[0]["label"].startswith("AI-generated")
        audit = client.get("/api/v1/ai/outputs", params={"include_rejected": "true"}).text
        assert "SECRET-INVENTED" not in audit
        detail = client.get(f"/api/v1/ai/outputs/{rejected.id}").json()["data"]
        assert detail["text"] is None
        assert detail["status"] == "REJECTED"
        assert detail["verification"]["invented_numbers"] == ["4242"]
        assert len(detail["facts"]) > 1  # the whole fact sheet, for review
        missing = client.get("/api/v1/ai/outputs/00000000-0000-4000-8000-000000000000")
        assert missing.status_code == 404
