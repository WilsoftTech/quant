"""Storage for ingestion: snapshots, alerts and retention (synchronous; run in a worker thread).

All methods are plain blocking calls on the SQLAlchemy engine. The async ingestion service runs
them through ``anyio.to_thread`` (docs/decisions/0005).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from sqlalchemy import CursorResult, Result, Select, delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import InstrumentedAttribute

from app.database.models import (
    AdvertisementSnapshot,
    Base,
    MarketSnapshot,
    ProviderAlert,
    ProviderHealthCheck,
)
from app.database.session import Database
from app.domain.ingestion import (
    AlertCondition,
    AlertSeverity,
    AlertType,
    SnapshotRecord,
    SnapshotStatus,
)
from app.domain.market import TradeDirection, TradingPair
from app.domain.market_analytics import SeriesBucket, average

#: Rows deleted per retention statement: keeps each transaction short.
RETENTION_BATCH_SIZE: Final = 5000
#: Upper bound on history points returned by one query.
HISTORY_MAX_POINTS: Final = 5000


@dataclass(frozen=True, slots=True)
class RetentionPolicy:
    advertisement_days: int
    market_summary_days: int
    health_check_days: int
    alert_days: int


@dataclass(frozen=True, slots=True)
class PurgeResult:
    advertisements: int
    market_snapshots: int
    health_checks: int
    alerts: int


@dataclass(frozen=True, slots=True)
class StoredAlert:
    id: int
    provider_id: str
    alert_type: AlertType
    severity: AlertSeverity
    message: str
    opened_at: datetime
    resolved_at: datetime | None


@dataclass(frozen=True, slots=True)
class HistoryPoint:
    observed_at: datetime
    status: SnapshotStatus
    error_code: str | None
    ad_count: int
    best_price: Decimal | None
    worst_price: Decimal | None
    total_available_quantity: Decimal | None
    merchant_ad_count: int | None


def _rowcount(result: Result[Any]) -> int:
    return result.rowcount if isinstance(result, CursorResult) else 0


def _snapshot_row(record: SnapshotRecord) -> MarketSnapshot:
    summary = record.summary
    row = MarketSnapshot(
        provider_id=record.provider_id,
        asset_code=record.query.pair.asset,
        fiat_code=record.query.pair.fiat,
        direction=record.query.direction.value,
        payment_method_id=record.query.payment_method_id,
        data_mode=record.data_mode.value,
        status=record.status.value,
        error_code=record.error_code,
        observed_at=record.observed_at,
        latency_ms=record.latency_ms,
        ad_count=summary.ad_count if summary else 0,
        truncated_by_provider=record.truncated_by_provider,
        best_price=summary.best_price if summary else None,
        worst_price=summary.worst_price if summary else None,
        total_available_quantity=summary.total_available_quantity if summary else None,
        merchant_ad_count=summary.merchant_ad_count if summary else None,
    )
    row.advertisements = [
        AdvertisementSnapshot(
            rank=ad.rank,
            advertisement_id=ad.advertisement_id,
            price=ad.price,
            available_quantity=ad.available_quantity,
            min_limit=ad.min_limit,
            max_limit=ad.max_limit,
            limit_unit=ad.limit_unit.value,
            limit_unit_verified=ad.limit_unit_verified,
            payment_method_ids=list(ad.payment_method_ids),
            payment_window_minutes=ad.payment_window_minutes,
            advertiser_key=ad.advertiser_key,
            is_merchant=ad.is_merchant,
            month_order_count=ad.month_order_count,
            month_completion_ratio=ad.month_completion_ratio,
            positive_feedback_ratio=ad.positive_feedback_ratio,
        )
        for ad in record.advertisements
    ]
    return row


def _stored_alert(row: ProviderAlert) -> StoredAlert:
    return StoredAlert(
        id=row.id,
        provider_id=row.provider_id,
        alert_type=AlertType(row.alert_type),
        severity=AlertSeverity(row.severity),
        message=row.message,
        opened_at=row.opened_at,
        resolved_at=row.resolved_at,
    )


class IngestionRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    # --- snapshots ---------------------------------------------------------------------
    def insert_snapshots(self, records: Sequence[SnapshotRecord]) -> int:
        """Insert snapshots (with their advertisements) in one transaction."""

        if not records:
            return 0
        ordered = sorted(records, key=lambda r: r.observed_at)
        with self._db.transaction() as session:
            session.add_all([_snapshot_row(r) for r in ordered])
        return len(ordered)

    def price_history(
        self,
        *,
        provider_id: str,
        pair: TradingPair,
        direction: TradeDirection,
        payment_method_id: str,
        since: datetime,
        limit: int = HISTORY_MAX_POINTS,
    ) -> list[HistoryPoint]:
        """Market summaries for one series, oldest first (successful and failed attempts)."""

        statement: Select[MarketSnapshot] = (
            select(MarketSnapshot)
            .where(
                MarketSnapshot.provider_id == provider_id,
                MarketSnapshot.asset_code == pair.asset,
                MarketSnapshot.fiat_code == pair.fiat,
                MarketSnapshot.direction == direction.value,
                MarketSnapshot.payment_method_id == payment_method_id,
                MarketSnapshot.observed_at >= since,
            )
            .order_by(MarketSnapshot.observed_at.desc())
            .limit(min(limit, HISTORY_MAX_POINTS))
        )
        with self._db.transaction() as session:
            rows = list(session.execute(statement).scalars())
        return [
            HistoryPoint(
                observed_at=row.observed_at,
                status=SnapshotStatus(row.status),
                error_code=row.error_code,
                ad_count=row.ad_count,
                best_price=row.best_price,
                worst_price=row.worst_price,
                total_available_quantity=row.total_available_quantity,
                merchant_ad_count=row.merchant_ad_count,
            )
            for row in reversed(rows)
        ]

    def bucketed_history(
        self,
        *,
        provider_id: str,
        pair: TradingPair,
        payment_method_ids: Sequence[str],
        since: datetime,
        span: timedelta,
        origin: datetime,
    ) -> list[SeriesBucket]:
        """Per-bucket aggregates of every series of ``payment_method_ids``, oldest first.

        Aggregated in SQL over NUMERIC columns, so the rows never leave the database. Buckets
        start at ``origin`` plus a whole number of ``span`` (``date_bin``). Failed attempts count
        as samples and carry no price; empty buckets are absent.
        """

        if not payment_method_ids:
            return []
        start = func.date_bin(span, MarketSnapshot.observed_at, origin).label("start")
        ok = MarketSnapshot.status == SnapshotStatus.OK.value
        statement = (
            select(
                MarketSnapshot.payment_method_id,
                MarketSnapshot.direction,
                start,
                func.count().label("samples"),
                func.count().filter(~ok).label("failed"),
                func.count(MarketSnapshot.best_price).label("priced"),  # non-null prices only
                func.min(MarketSnapshot.best_price).label("best_min"),
                func.max(MarketSnapshot.best_price).label("best_max"),
                func.avg(MarketSnapshot.best_price).label("best_avg"),
                func.avg(MarketSnapshot.total_available_quantity).label("liquidity_avg"),
            )
            .where(
                MarketSnapshot.provider_id == provider_id,
                MarketSnapshot.asset_code == pair.asset,
                MarketSnapshot.fiat_code == pair.fiat,
                MarketSnapshot.payment_method_id.in_(list(payment_method_ids)),
                MarketSnapshot.observed_at >= since,
            )
            .group_by(MarketSnapshot.payment_method_id, MarketSnapshot.direction, start)
            .order_by(start, MarketSnapshot.payment_method_id, MarketSnapshot.direction)
        )
        with self._db.transaction() as session:
            rows = session.execute(statement).all()
        return [
            SeriesBucket(
                payment_method_id=row.payment_method_id,
                direction=TradeDirection(row.direction),
                start=row.start,
                samples=row.samples,
                failed=row.failed,
                priced=row.priced,
                best_min=row.best_min,
                best_max=row.best_max,
                best_avg=average(row.best_avg),
                liquidity_avg=average(row.liquidity_avg),
            )
            for row in rows
        ]

    def latest_observation(
        self, *, provider_id: str, pair: TradingPair, payment_method_ids: Sequence[str]
    ) -> datetime | None:
        """When the newest successful snapshot of these series was observed, if any."""

        if not payment_method_ids:
            return None
        statement = select(func.max(MarketSnapshot.observed_at)).where(
            MarketSnapshot.provider_id == provider_id,
            MarketSnapshot.asset_code == pair.asset,
            MarketSnapshot.fiat_code == pair.fiat,
            MarketSnapshot.payment_method_id.in_(list(payment_method_ids)),
            MarketSnapshot.status == SnapshotStatus.OK.value,
        )
        with self._db.transaction() as session:
            latest: datetime | None = session.execute(statement).scalar_one()
        return latest

    def alerts_opened_since(self, provider_id: str, since: datetime) -> list[datetime]:
        statement = select(ProviderAlert.opened_at).where(
            ProviderAlert.provider_id == provider_id, ProviderAlert.opened_at >= since
        )
        with self._db.transaction() as session:
            return list(session.execute(statement).scalars())

    # --- alerts ------------------------------------------------------------------------
    def open_alerts(self, provider_id: str) -> list[StoredAlert]:
        statement = select(ProviderAlert).where(
            ProviderAlert.provider_id == provider_id, ProviderAlert.resolved_at.is_(None)
        )
        with self._db.transaction() as session:
            return [_stored_alert(row) for row in session.execute(statement).scalars()]

    def open_alert(self, provider_id: str, condition: AlertCondition, opened_at: datetime) -> bool:
        """Open an alert. Returns False if one of that type is already open (no duplicate)."""

        statement = (
            pg_insert(ProviderAlert)
            .values(
                provider_id=provider_id,
                alert_type=condition.alert_type.value,
                severity=condition.severity.value,
                message=condition.message,
                opened_at=opened_at,
            )
            .on_conflict_do_nothing(
                index_elements=["provider_id", "alert_type"],
                index_where=text("resolved_at IS NULL"),
            )
            .returning(ProviderAlert.id)
        )
        with self._db.transaction() as session:
            return session.execute(statement).first() is not None

    def resolve_alert(self, provider_id: str, alert_type: AlertType, resolved_at: datetime) -> bool:
        statement = (
            update(ProviderAlert)
            .where(
                ProviderAlert.provider_id == provider_id,
                ProviderAlert.alert_type == alert_type.value,
                ProviderAlert.resolved_at.is_(None),
            )
            .values(resolved_at=resolved_at)
            .returning(ProviderAlert.id)
        )
        with self._db.transaction() as session:
            return session.execute(statement).first() is not None

    def list_alerts(self, *, active_only: bool, limit: int) -> list[StoredAlert]:
        statement = select(ProviderAlert).order_by(ProviderAlert.opened_at.desc()).limit(limit)
        if active_only:
            statement = statement.where(ProviderAlert.resolved_at.is_(None))
        with self._db.transaction() as session:
            return [_stored_alert(row) for row in session.execute(statement).scalars()]

    # --- retention ---------------------------------------------------------------------
    def purge(self, now: datetime, policy: RetentionPolicy) -> PurgeResult:
        """Delete data past its retention window, in short batched transactions."""

        ads_cutoff = now - timedelta(days=policy.advertisement_days)
        summary_cutoff = now - timedelta(days=policy.market_summary_days)
        health_cutoff = now - timedelta(days=policy.health_check_days)
        alert_cutoff = now - timedelta(days=policy.alert_days)

        old_ads = (
            select(AdvertisementSnapshot.id)
            .join(MarketSnapshot, MarketSnapshot.id == AdvertisementSnapshot.snapshot_id)
            .where(MarketSnapshot.observed_at < ads_cutoff)
            .limit(RETENTION_BATCH_SIZE)
        )
        old_summaries = (
            select(MarketSnapshot.id)
            .where(MarketSnapshot.observed_at < summary_cutoff)
            .limit(RETENTION_BATCH_SIZE)
        )
        old_health = (
            select(ProviderHealthCheck.id)
            .where(ProviderHealthCheck.checked_at < health_cutoff)
            .limit(RETENTION_BATCH_SIZE)
        )
        old_alerts = (
            select(ProviderAlert.id)
            .where(ProviderAlert.resolved_at.is_not(None), ProviderAlert.resolved_at < alert_cutoff)
            .limit(RETENTION_BATCH_SIZE)
        )
        return PurgeResult(
            advertisements=self._delete_in_batches(
                AdvertisementSnapshot, AdvertisementSnapshot.id, old_ads
            ),
            market_snapshots=self._delete_in_batches(
                MarketSnapshot, MarketSnapshot.id, old_summaries
            ),
            health_checks=self._delete_in_batches(
                ProviderHealthCheck, ProviderHealthCheck.id, old_health
            ),
            alerts=self._delete_in_batches(ProviderAlert, ProviderAlert.id, old_alerts),
        )

    def _delete_in_batches(
        self,
        model: type[Base],
        id_column: InstrumentedAttribute[int],
        ids: Select[int],
    ) -> int:
        total = 0
        while True:
            with self._db.transaction() as session:
                deleted = _rowcount(
                    session.execute(delete(model).where(id_column.in_(ids.scalar_subquery())))
                )
            total += deleted
            if deleted < RETENTION_BATCH_SIZE:
                return total
