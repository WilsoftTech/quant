"""Alert audit log against an isolated PostgreSQL test database (name ending in _test).

Skipped without TEST_DATABASE_URL. Reuses the migrated-database fixtures of test_database.py.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.database.session import Database
from app.domain.notification import (
    DeliveryRecord,
    DeliveryStatus,
    NotificationKind,
    SuppressionReason,
    payload_sha256,
)
from app.domain.provider import DataMode
from app.services.notifications.repository import NotificationRepository
from app.services.notifications.service import AlertService
from tests.cost_helpers import T0
from tests.notification_helpers import Clock, FakeChannel, config, tracked
from tests.test_database import migrated, test_database_url  # noqa: F401 - pytest fixtures

pytestmark = pytest.mark.database


@pytest.fixture
def repository(migrated: Database) -> Iterator[NotificationRepository]:  # noqa: F811
    def clean() -> None:
        with migrated.transaction() as session:
            session.execute(text("DELETE FROM notification_deliveries"))

    clean()
    yield NotificationRepository(migrated)
    clean()


def record(key: str, status: DeliveryStatus = DeliveryStatus.SENT, **kw: object) -> DeliveryRecord:
    values: dict[str, object] = {
        "dedup_key": key,
        "channel": "telegram",
        "kind": NotificationKind.OPPORTUNITY_NEW,
        "status": status,
        "reason": None if status is DeliveryStatus.SENT else "TELEGRAM_REJECTED",
        "subject": "00000000-0000-4000-8000-000000000001",
        "title": "USDT/UGX MTNMobileMoney → MTNMobileMoney",
        "data_mode": DataMode.LIVE,
        "payload_sha256": payload_sha256("text"),
        "attempts": 1,
        "decided_at": T0,
        "sent_at": T0 if status is DeliveryStatus.SENT else None,
    }
    values.update(kw)
    return DeliveryRecord.model_validate(values)


def test_record_is_written_once_per_key(repository: NotificationRepository) -> None:
    assert repository.record(record("k1"))
    assert not repository.record(record("k1", DeliveryStatus.FAILED))  # never overwritten
    assert repository.exists("k1")
    assert not repository.exists("k2")
    (stored,) = repository.recent(limit=10)
    assert stored == record("k1")


def test_recent_is_newest_first_and_filters_by_status(repository: NotificationRepository) -> None:
    repository.record(record("old", decided_at=T0, sent_at=T0))
    repository.record(
        record(
            "new",
            DeliveryStatus.SUPPRESSED,
            reason="HOURLY_CAP",
            decided_at=T0 + timedelta(minutes=1),
        )
    )
    assert [r.dedup_key for r in repository.recent(limit=10)] == ["new", "old"]
    assert [r.dedup_key for r in repository.recent(limit=10, status=DeliveryStatus.SENT)] == ["old"]
    assert len(repository.recent(limit=1)) == 1


def test_constraints_keep_status_fields_consistent(migrated: Database) -> None:  # noqa: F811
    insert = text(
        "INSERT INTO notification_deliveries (dedup_key, channel, kind, status, reason, "
        "subject, title, attempts, decided_at, sent_at) "
        "VALUES (:key, 'telegram', :kind, :status, :reason, 's', 't', 0, now(), :sent_at)"
    )
    sent, none = "SENT", None
    bad: list[dict[str, Any]] = [
        {"key": "a", "kind": "OPPORTUNITY_NEW", "status": "SENT", "reason": "X", "sent_at": T0},
        {"key": "b", "kind": "OPPORTUNITY_NEW", "status": sent, "reason": none, "sent_at": none},
        {
            "key": "c",
            "kind": "OPPORTUNITY_NEW",
            "status": "FAILED",
            "reason": None,
            "sent_at": None,
        },
        {"key": "d", "kind": "NOPE", "status": "SUPPRESSED", "reason": "X", "sent_at": None},
        {"key": "e", "kind": "TEST", "status": "MAYBE", "reason": "X", "sent_at": None},
    ]
    for values in bad:
        with pytest.raises(IntegrityError), migrated.transaction() as session:
            session.execute(insert, values)


def test_digest_figures_and_retention(repository: NotificationRepository) -> None:
    repository.record(record("sent"))
    repository.record(
        record(
            "opened",
            kind=NotificationKind.PROVIDER_ALERT_OPENED,
            subject="binance:PROVIDER_UNAVAILABLE",
        )
    )
    repository.record(record("failed", DeliveryStatus.FAILED))
    for n in range(2):
        repository.record(record(f"s{n}", DeliveryStatus.SUPPRESSED, reason="NOT_NET_PROFITABLE"))
    repository.record(record("digest", kind=NotificationKind.DAILY_DIGEST, subject="2026-12-19"))
    repository.record(record("ancient", decided_at=T0 - timedelta(days=100)))

    figures = repository.figures_since(T0 - timedelta(hours=24))
    assert (figures.sent, figures.failed) == (2, 1)
    assert figures.suppressed == {"NOT_NET_PROFITABLE": 2}
    assert (figures.opportunities_announced, figures.provider_alerts_opened) == (1, 1)

    assert repository.purge(T0 - timedelta(days=90)) == 1
    assert not repository.exists("ancient")


@pytest.mark.anyio
async def test_service_writes_every_decision_and_survives_a_restart(
    repository: NotificationRepository,
) -> None:
    clock = Clock()
    channel = FakeChannel(clock=clock)
    alerts = AlertService(
        config=config(), channel=channel, repository=repository, clock=clock, sleep=clock.sleep
    )
    await alerts.on_opportunity_changes(
        [tracked(), tracked("00000000-0000-4000-8000-000000000002", verified=False)]
    )
    await alerts.deliver_pending()
    stored = {r.status: r for r in repository.recent(limit=10)}
    assert stored[DeliveryStatus.SENT].sent_at is not None
    assert stored[DeliveryStatus.SUPPRESSED].reason == SuppressionReason.NOT_NET_PROFITABLE.value
    assert alerts.pending_writes == 0

    # A restarted process must not send the same digest twice in a day.
    digest = AlertService(
        config=config(digest_enabled=True, digest_hour=8),
        channel=channel,
        repository=repository,
        clock=clock,
        sleep=clock.sleep,
    )
    await digest.on_cycle()
    await digest.deliver_pending()
    again = AlertService(
        config=config(digest_enabled=True, digest_hour=8),
        channel=channel,
        repository=repository,
        clock=clock,
        sleep=clock.sleep,
    )
    await again.on_cycle()
    await again.deliver_pending()
    digests = [text for text, _ in channel.sent if text.startswith("Daily digest")]
    assert len(digests) == 1
    assert "1 sent" in digests[0]
    assert "1 suppressed" in digests[0]


def test_migration_adds_the_audit_table(migrated: Database) -> None:  # noqa: F811
    with migrated.transaction() as session:
        columns = set(
            session.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'notification_deliveries'"
                )
            ).scalars()
        )
        version = session.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    assert {"dedup_key", "status", "reason", "payload_sha256", "decided_at"} <= columns
    assert "text" not in columns  # only a hash of the message is stored
    # Revisions are numbered; later phases add migrations on top of 0005.
    assert version >= "0005_notification_deliveries"


def test_deliveries_api_reads_the_audit_log(
    repository: NotificationRepository,
    test_database_url: str,  # noqa: F811
) -> None:
    from tests.conftest import client_for, make_settings

    repository.record(record("api-1"))
    repository.record(
        record(
            "api-2",
            DeliveryStatus.SUPPRESSED,
            reason="QUIET_HOURS",
            decided_at=T0 + timedelta(seconds=1),
        )
    )
    with client_for(make_settings(database_url=test_database_url)) as client:
        everything = client.get("/api/v1/notifications/deliveries").json()["data"]
        sent = client.get("/api/v1/notifications/deliveries?status=SENT").json()["data"]
    assert [d["status"] for d in everything] == ["SUPPRESSED", "SENT"]
    assert everything[0]["reason"] == "QUIET_HOURS"
    assert [d["status"] for d in sent] == ["SENT"]
    assert "dedup_key" not in everything[0]
    assert "payload_sha256" not in everything[0]
