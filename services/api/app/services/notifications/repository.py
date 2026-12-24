"""Storage for the alert audit log (synchronous; run in a worker thread)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.database.models import NotificationDelivery
from app.database.session import Database
from app.domain.notification import (
    DeliveryRecord,
    DeliveryStatus,
    DigestFigures,
    NotificationKind,
)
from app.domain.provider import DataMode


def _record(row: NotificationDelivery) -> DeliveryRecord:
    return DeliveryRecord(
        dedup_key=row.dedup_key,
        channel=row.channel,
        kind=NotificationKind(row.kind),
        status=DeliveryStatus(row.status),
        reason=row.reason,
        subject=row.subject,
        title=row.title,
        data_mode=DataMode(row.data_mode) if row.data_mode else None,
        payload_sha256=row.payload_sha256,
        attempts=row.attempts,
        http_status=row.http_status,
        decided_at=row.decided_at,
        sent_at=row.sent_at,
    )


class NotificationRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def record(self, item: DeliveryRecord) -> bool:
        """Store a decision. False if one with the same key exists (it is never overwritten)."""

        statement = (
            pg_insert(NotificationDelivery)
            .values(
                dedup_key=item.dedup_key,
                channel=item.channel,
                kind=item.kind.value,
                status=item.status.value,
                reason=item.reason,
                subject=item.subject,
                title=item.title,
                data_mode=item.data_mode.value if item.data_mode else None,
                payload_sha256=item.payload_sha256,
                attempts=item.attempts,
                http_status=item.http_status,
                decided_at=item.decided_at,
                sent_at=item.sent_at,
            )
            .on_conflict_do_nothing(index_elements=["dedup_key"])
            .returning(NotificationDelivery.id)
        )
        with self._db.transaction() as session:
            return session.execute(statement).first() is not None

    def exists(self, dedup_key: str) -> bool:
        statement = select(NotificationDelivery.id).where(
            NotificationDelivery.dedup_key == dedup_key
        )
        with self._db.transaction() as session:
            return session.execute(statement).first() is not None

    def recent(self, *, limit: int, status: DeliveryStatus | None = None) -> list[DeliveryRecord]:
        statement = (
            select(NotificationDelivery)
            .order_by(NotificationDelivery.decided_at.desc(), NotificationDelivery.id.desc())
            .limit(limit)
        )
        if status is not None:
            statement = statement.where(NotificationDelivery.status == status.value)
        with self._db.transaction() as session:
            return [_record(row) for row in session.execute(statement).scalars()]

    def figures_since(self, since: datetime) -> DigestFigures:
        """Counts for the daily digest. The digest itself is not counted."""

        statement = (
            select(
                NotificationDelivery.kind,
                NotificationDelivery.status,
                NotificationDelivery.reason,
                func.count(),
            )
            .where(
                NotificationDelivery.decided_at >= since,
                NotificationDelivery.kind != NotificationKind.DAILY_DIGEST.value,
            )
            .group_by(
                NotificationDelivery.kind, NotificationDelivery.status, NotificationDelivery.reason
            )
        )
        sent = failed = announced = opened = 0
        suppressed: dict[str, int] = {}
        with self._db.transaction() as session:
            for kind, status, reason, count in session.execute(statement):
                if status == DeliveryStatus.SENT.value:
                    sent += count
                    if kind == NotificationKind.OPPORTUNITY_NEW.value:
                        announced += count
                    elif kind == NotificationKind.PROVIDER_ALERT_OPENED.value:
                        opened += count
                elif status == DeliveryStatus.FAILED.value:
                    failed += count
                else:
                    key = reason or "UNKNOWN"
                    suppressed[key] = suppressed.get(key, 0) + count
        return DigestFigures(
            since=since,
            sent=sent,
            failed=failed,
            suppressed=suppressed,
            opportunities_announced=announced,
            provider_alerts_opened=opened,
        )

    def purge(self, cutoff: datetime) -> int:
        statement = delete(NotificationDelivery).where(NotificationDelivery.decided_at < cutoff)
        with self._db.transaction() as session:
            result = session.execute(statement)
            return int(getattr(result, "rowcount", 0) or 0)
