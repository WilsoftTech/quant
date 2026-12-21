"""Storage for the opportunity engine (synchronous; run in a worker thread, docs/decisions/0005)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Final

from sqlalchemy import CursorResult, Date, cast, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.database.models import (
    AdvertisementSnapshot,
    CostProfileRecord,
    MarketSnapshot,
    OpportunityRecord,
)
from app.database.session import Database
from app.domain.costs import CostProfile
from app.domain.opportunity import Evaluation
from app.domain.opportunity_lifecycle import EndReason, OpportunityState, TrackedOpportunity

#: Rows deleted per retention statement.
RETENTION_BATCH_SIZE: Final = 5000
_OPEN_STATES: Final = (OpportunityState.DETECTED.value, OpportunityState.ACTIVE.value)


@dataclass(frozen=True, slots=True)
class MerchantHistory:
    """What the stored advertisement snapshots say about one pseudonymous advertiser."""

    advertiser_key: str
    ad_observations: int
    snapshots: int
    days_observed: int
    first_seen_at: datetime
    last_seen_at: datetime
    directions: tuple[str, ...]
    payment_method_ids: tuple[str, ...]
    is_merchant: bool
    month_order_count: int | None
    month_completion_ratio: Decimal | None
    positive_feedback_ratio: Decimal | None


def _row_values(item: TrackedOpportunity) -> dict[str, object]:
    e = item.evaluation
    return {
        "public_id": item.id,
        "opportunity_key": e.key,
        "provider_id": e.provider_id,
        "data_mode": e.data_mode.value,
        "asset_code": e.pair.asset,
        "fiat_code": e.pair.fiat,
        "kind": e.kind.value,
        "state": item.state.value,
        "profitability": e.profitability.value,
        "buy_payment_method_id": e.buy.payment_method_id,
        "sell_payment_method_id": e.sell.payment_method_id,
        "buy_advertisement_id": e.buy.ad.advertisement_id,
        "sell_advertisement_id": e.sell.ad.advertisement_id,
        "buy_price": e.buy.ad.price,
        "sell_price": e.sell.ad.price,
        "quantity": e.quantity,
        "fiat_paid": e.fiat_paid,
        "fiat_received": e.fiat_received,
        "gross_profit": e.gross_profit,
        "gross_spread_ratio": e.gross_spread_ratio,
        "total_costs": e.total_costs,
        "net_profit": e.net_profit,
        "net_return_ratio": e.net_return_ratio,
        "capital_required": e.capital_required,
        "limits_verified": e.limits_verified,
        "cost_profile_version": e.cost_profile_version,
        "cost_profile_sha256": e.cost_profile_sha256,
        "detected_at": item.detected_at,
        "activated_at": item.activated_at,
        "last_evaluated_at": item.last_evaluated_at,
        "ended_at": item.ended_at,
        "end_reason": item.end_reason.value if item.end_reason else None,
        "details": {"evaluation": e.model_dump(mode="json"), "evaluations": item.evaluations},
    }


def _tracked(row: OpportunityRecord) -> TrackedOpportunity:
    details = row.details
    return TrackedOpportunity(
        id=str(row.public_id),
        state=OpportunityState(row.state),
        evaluation=Evaluation.model_validate(details["evaluation"]),
        detected_at=row.detected_at,
        activated_at=row.activated_at,
        last_evaluated_at=row.last_evaluated_at,
        ended_at=row.ended_at,
        end_reason=EndReason(row.end_reason) if row.end_reason else None,
        evaluations=int(str(details.get("evaluations", 1))),
    )


class OpportunityRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def record_cost_profile(self, profile: CostProfile, loaded_at: datetime) -> bool:
        """Remember a profile version (once per distinct file). Returns True when new."""

        if profile.content_sha256 is None:
            raise ValueError("a stored cost profile needs its content hash")
        statement = (
            pg_insert(CostProfileRecord)
            .values(
                version=profile.version,
                content_sha256=profile.content_sha256,
                source=profile.source,
                as_of=profile.as_of,
                first_loaded_at=loaded_at,
            )
            .on_conflict_do_nothing(index_elements=["content_sha256"])
            .returning(CostProfileRecord.id)
        )
        with self._db.transaction() as session:
            return session.execute(statement).first() is not None

    def upsert(self, items: Sequence[TrackedOpportunity]) -> int:
        """Insert new opportunities and update changed ones, in one transaction."""

        if not items:
            return 0
        rows = [_row_values(item) for item in items]
        statement = pg_insert(OpportunityRecord)
        updatable = [key for key in rows[0] if key not in {"public_id", "detected_at"}]
        statement = statement.on_conflict_do_update(
            index_elements=["public_id"],
            set_={key: statement.excluded[key] for key in updatable},
        )
        with self._db.transaction() as session:
            session.execute(statement, rows)
        return len(rows)

    def close_open(self, ended_at: datetime, reason: EndReason) -> int:
        """End every opportunity a previous process left open (its tracking state is gone)."""

        statement = (
            update(OpportunityRecord)
            .where(OpportunityRecord.state.in_(_OPEN_STATES))
            .values(
                state=OpportunityState.EXPIRED.value,
                ended_at=func.greatest(OpportunityRecord.detected_at, ended_at),
                end_reason=reason.value,
            )
        )
        with self._db.transaction() as session:
            result = session.execute(statement)
        return result.rowcount if isinstance(result, CursorResult) else 0

    def get(self, public_id: str) -> TrackedOpportunity | None:
        statement = select(OpportunityRecord).where(OpportunityRecord.public_id == public_id)
        with self._db.transaction() as session:
            row = session.execute(statement).scalar_one_or_none()
            return _tracked(row) if row is not None else None

    def list_recent(self, *, open_only: bool, limit: int) -> list[TrackedOpportunity]:
        statement = (
            select(OpportunityRecord).order_by(OpportunityRecord.detected_at.desc()).limit(limit)
        )
        if open_only:
            statement = statement.where(OpportunityRecord.state.in_(_OPEN_STATES))
        with self._db.transaction() as session:
            return [_tracked(row) for row in session.execute(statement).scalars()]

    def purge(self, cutoff: datetime) -> int:
        """Delete ended opportunities that ended before ``cutoff``, in batches."""

        ids = (
            select(OpportunityRecord.id)
            .where(OpportunityRecord.ended_at.is_not(None), OpportunityRecord.ended_at < cutoff)
            .limit(RETENTION_BATCH_SIZE)
        )
        total = 0
        while True:
            with self._db.transaction() as session:
                result = session.execute(
                    delete(OpportunityRecord).where(OpportunityRecord.id.in_(ids.scalar_subquery()))
                )
            deleted = result.rowcount if isinstance(result, CursorResult) else 0
            total += deleted
            if deleted < RETENTION_BATCH_SIZE:
                return total

    def merchant_history(self, advertiser_key: str) -> MerchantHistory | None:
        """Aggregate the stored ad snapshots of one advertiser (bounded by ad retention)."""

        ad, snap = AdvertisementSnapshot, MarketSnapshot
        joined = select(ad, snap).join(snap, snap.id == ad.snapshot_id)
        aggregate = (
            select(
                func.count(ad.id),
                func.count(func.distinct(ad.snapshot_id)),
                func.count(func.distinct(cast(func.timezone("UTC", snap.observed_at), Date))),
                func.min(snap.observed_at),
                func.max(snap.observed_at),
                func.array_agg(func.distinct(snap.direction)),
                func.array_agg(func.distinct(snap.payment_method_id)),
            )
            .select_from(ad)
            .join(snap, snap.id == ad.snapshot_id)
            .where(ad.advertiser_key == advertiser_key)
        )
        latest = (
            joined.where(ad.advertiser_key == advertiser_key)
            .order_by(snap.observed_at.desc(), ad.id.desc())
            .limit(1)
        )
        with self._db.transaction() as session:
            counts = session.execute(aggregate).one()
            newest = session.execute(latest).first()
        if newest is None or counts[0] == 0:
            return None
        row: AdvertisementSnapshot = newest[0]
        return MerchantHistory(
            advertiser_key=advertiser_key,
            ad_observations=int(counts[0]),
            snapshots=int(counts[1]),
            days_observed=int(counts[2]),
            first_seen_at=counts[3],
            last_seen_at=counts[4],
            directions=tuple(sorted(counts[5] or ())),
            payment_method_ids=tuple(sorted(counts[6] or ())),
            is_merchant=row.is_merchant,
            month_order_count=row.month_order_count,
            month_completion_ratio=row.month_completion_ratio,
            positive_feedback_ratio=row.positive_feedback_ratio,
        )
