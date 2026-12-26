"""Storage for anomalies, model outputs and the facts they are built from (synchronous).

Run in a worker thread (docs/decisions/0005). Reads aggregate in SQL; nothing here reads an
advertiser key, an advertisement id or any personal field.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import Numeric, cast, delete, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.database.models import AIOutput, AnomalyRecord, MarketSnapshot, OpportunityRecord
from app.database.session import Database
from app.domain.anomaly import Anomaly, AnomalyKind, AnomalySeverity, MerchantShareBucket
from app.domain.ingestion import SnapshotStatus
from app.domain.intelligence import FactSheet, Verification, VerificationStatus
from app.domain.market import TradeDirection, TradingPair
from app.domain.market_analytics import average
from app.domain.provider import DataMode


class OutputKind(StrEnum):
    COMMENTARY = "COMMENTARY"
    ANSWER = "ANSWER"


class OutputStatus(StrEnum):
    VERIFIED = "VERIFIED"
    NOT_IN_DATA = "NOT_IN_DATA"
    REJECTED = "REJECTED"
    FAILED = "FAILED"  # the model call failed or was not allowed (cap, timeout)

    @classmethod
    def of(cls, verification: Verification) -> OutputStatus:
        return cls(verification.status.value)


@dataclass(frozen=True, slots=True)
class StoredAnomaly:
    id: str
    anomaly: Anomaly
    provider_id: str
    data_mode: DataMode
    pair: str
    threshold: Decimal
    detected_at: datetime


@dataclass(frozen=True, slots=True)
class LatestPrice:
    snapshot_id: int
    payment_method_id: str
    direction: TradeDirection
    observed_at: datetime
    best_price: Decimal | None
    total_available_quantity: Decimal | None
    ad_count: int


@dataclass(frozen=True, slots=True)
class OpenOpportunity:
    id: str
    state: str
    profitability: str
    buy_method: str
    sell_method: str
    gross_spread_ratio: Decimal
    data_mode: DataMode
    last_evaluated_at: datetime


@dataclass(frozen=True, slots=True)
class NewOutput:
    kind: OutputKind
    status: OutputStatus
    prompt_version: str
    provider: str
    model: str
    local: bool
    question: str | None
    sheet: FactSheet
    output: str | None
    verification: Verification | None
    error_code: str | None
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: int | None
    model_called: bool
    created_at: datetime


@dataclass(frozen=True, slots=True)
class StoredOutput:
    id: str
    kind: OutputKind
    status: OutputStatus
    prompt_version: str
    provider: str
    model: str
    local: bool
    question: str | None
    sheet: FactSheet
    sheet_sha256: str
    output: str | None
    verification: Verification | None
    error_code: str | None
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: int | None
    model_called: bool
    created_at: datetime


@dataclass(frozen=True, slots=True)
class Usage:
    requests: int
    tokens: int


def _anomaly(row: AnomalyRecord) -> StoredAnomaly:
    return StoredAnomaly(
        id=row.public_id,
        anomaly=Anomaly(
            key=row.anomaly_key,
            kind=AnomalyKind(row.kind),
            severity=AnomalySeverity(row.severity),
            series=row.series,
            payment_method_id=row.payment_method_id,
            direction=TradeDirection(row.direction) if row.direction else None,
            buy_method=row.buy_method,
            sell_method=row.sell_method,
            bucket_start=row.bucket_start,
            value=row.value,
            baseline_median=row.baseline_median,
            baseline_mad=row.baseline_mad,
            score=row.score,
            baseline_points=row.baseline_points,
        ),
        provider_id=row.provider_id,
        data_mode=DataMode(row.data_mode),
        pair=f"{row.asset_code}/{row.fiat_code}",
        threshold=row.threshold,
        detected_at=row.detected_at,
    )


def _output(row: AIOutput) -> StoredOutput:
    return StoredOutput(
        id=row.public_id,
        kind=OutputKind(row.kind),
        status=OutputStatus(row.status),
        prompt_version=row.prompt_version,
        provider=row.provider,
        model=row.model,
        local=row.local,
        question=row.question,
        sheet=FactSheet.model_validate(row.fact_sheet),
        sheet_sha256=row.fact_sheet_sha256,
        output=row.output,
        verification=(
            Verification.model_validate(row.verification) if row.verification is not None else None
        ),
        error_code=row.error_code,
        input_tokens=row.input_tokens,
        output_tokens=row.output_tokens,
        latency_ms=row.latency_ms,
        model_called=row.model_called,
        created_at=row.created_at,
    )


def _rowcount(result: Any) -> int:
    return int(getattr(result, "rowcount", 0) or 0)


class AIRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    # --- anomalies ---------------------------------------------------------------------
    def insert_anomalies(
        self,
        anomalies: Sequence[Anomaly],
        *,
        provider_id: str,
        data_mode: DataMode,
        pair: TradingPair,
        threshold: Decimal,
        detected_at: datetime,
    ) -> int:
        """Store new anomalies. One with an existing key is kept as it was (idempotent)."""

        if not anomalies:
            return 0
        rows = [
            {
                "public_id": str(uuid.uuid4()),
                "anomaly_key": a.key,
                "provider_id": provider_id,
                "data_mode": data_mode.value,
                "asset_code": pair.asset,
                "fiat_code": pair.fiat,
                "kind": a.kind.value,
                "severity": a.severity.value,
                "series": a.series,
                "payment_method_id": a.payment_method_id,
                "direction": a.direction.value if a.direction else None,
                "buy_method": a.buy_method,
                "sell_method": a.sell_method,
                "bucket_start": a.bucket_start,
                "value": a.value,
                "baseline_median": a.baseline_median,
                "baseline_mad": a.baseline_mad,
                "score": a.score,
                "threshold": threshold,
                "baseline_points": a.baseline_points,
                "detected_at": detected_at,
            }
            for a in anomalies
        ]
        statement = (
            pg_insert(AnomalyRecord)
            .values(rows)
            .on_conflict_do_nothing(index_elements=["anomaly_key"])
            .returning(AnomalyRecord.id)
        )
        with self._db.transaction() as session:
            return len(session.execute(statement).all())

    def list_anomalies(
        self, *, since: datetime, limit: int, provider_id: str | None = None
    ) -> list[StoredAnomaly]:
        """Newest hour first, then by key."""

        statement = (
            select(AnomalyRecord)
            .where(AnomalyRecord.bucket_start >= since)
            .order_by(AnomalyRecord.bucket_start.desc(), AnomalyRecord.anomaly_key)
            .limit(limit)
        )
        if provider_id is not None:
            statement = statement.where(AnomalyRecord.provider_id == provider_id)
        with self._db.transaction() as session:
            return [_anomaly(row) for row in session.execute(statement).scalars()]

    # --- facts -------------------------------------------------------------------------
    def merchant_shares(
        self,
        *,
        provider_id: str,
        pair: TradingPair,
        payment_method_ids: Sequence[str],
        since: datetime,
        span: timedelta,
        origin: datetime,
    ) -> list[MerchantShareBucket]:
        """Per bucket, the average share of listed advertisements placed by merchants."""

        if not payment_method_ids:
            return []
        start = func.date_bin(span, MarketSnapshot.observed_at, origin).label("start")
        share = cast(MarketSnapshot.merchant_ad_count, Numeric) / MarketSnapshot.ad_count
        statement = (
            select(
                MarketSnapshot.payment_method_id,
                MarketSnapshot.direction,
                start,
                func.count().label("observations"),
                func.avg(share).label("share"),
            )
            .where(
                MarketSnapshot.provider_id == provider_id,
                MarketSnapshot.asset_code == pair.asset,
                MarketSnapshot.fiat_code == pair.fiat,
                MarketSnapshot.payment_method_id.in_(list(payment_method_ids)),
                MarketSnapshot.observed_at >= since,
                MarketSnapshot.status == SnapshotStatus.OK.value,
                MarketSnapshot.ad_count > 0,
                MarketSnapshot.merchant_ad_count.is_not(None),
            )
            .group_by(MarketSnapshot.payment_method_id, MarketSnapshot.direction, start)
            .order_by(start, MarketSnapshot.payment_method_id, MarketSnapshot.direction)
        )
        with self._db.transaction() as session:
            rows = session.execute(statement).all()
        return [
            MerchantShareBucket(
                payment_method_id=row.payment_method_id,
                direction=TradeDirection(row.direction),
                start=row.start,
                observations=row.observations,
                share=average(row.share),
            )
            for row in rows
        ]

    def latest_prices(
        self, *, provider_id: str, pair: TradingPair, payment_method_ids: Sequence[str]
    ) -> list[LatestPrice]:
        """The newest successful snapshot of every series, by rail then direction."""

        if not payment_method_ids:
            return []
        statement = (
            select(MarketSnapshot)
            .where(
                MarketSnapshot.provider_id == provider_id,
                MarketSnapshot.asset_code == pair.asset,
                MarketSnapshot.fiat_code == pair.fiat,
                MarketSnapshot.payment_method_id.in_(list(payment_method_ids)),
                MarketSnapshot.status == SnapshotStatus.OK.value,
            )
            .ext(distinct_on(MarketSnapshot.payment_method_id, MarketSnapshot.direction))
            .order_by(
                MarketSnapshot.payment_method_id,
                MarketSnapshot.direction,
                MarketSnapshot.observed_at.desc(),
                MarketSnapshot.id.desc(),
            )
        )
        with self._db.transaction() as session:
            return [
                LatestPrice(
                    snapshot_id=row.id,
                    payment_method_id=row.payment_method_id,
                    direction=TradeDirection(row.direction),
                    observed_at=row.observed_at,
                    best_price=row.best_price,
                    total_available_quantity=row.total_available_quantity,
                    ad_count=row.ad_count,
                )
                for row in session.execute(statement).scalars()
            ]

    def open_opportunities(self, *, provider_id: str, limit: int) -> list[OpenOpportunity]:
        """Open opportunities, best gross spread first. Net figures are not read (ADR 0020)."""

        statement = (
            select(
                OpportunityRecord.public_id,
                OpportunityRecord.state,
                OpportunityRecord.profitability,
                OpportunityRecord.buy_payment_method_id,
                OpportunityRecord.sell_payment_method_id,
                OpportunityRecord.gross_spread_ratio,
                OpportunityRecord.data_mode,
                OpportunityRecord.last_evaluated_at,
            )
            .where(
                OpportunityRecord.provider_id == provider_id,
                OpportunityRecord.ended_at.is_(None),
            )
            .order_by(OpportunityRecord.gross_spread_ratio.desc(), OpportunityRecord.public_id)
            .limit(limit)
        )
        with self._db.transaction() as session:
            return [
                OpenOpportunity(
                    id=row.public_id,
                    state=row.state,
                    profitability=row.profitability,
                    buy_method=row.buy_payment_method_id,
                    sell_method=row.sell_payment_method_id,
                    gross_spread_ratio=row.gross_spread_ratio,
                    data_mode=DataMode(row.data_mode),
                    last_evaluated_at=row.last_evaluated_at,
                )
                for row in session.execute(statement).all()
            ]

    # --- outputs -----------------------------------------------------------------------
    def insert_output(self, item: NewOutput) -> StoredOutput:
        row = AIOutput(
            public_id=str(uuid.uuid4()),
            kind=item.kind.value,
            status=item.status.value,
            prompt_version=item.prompt_version,
            provider=item.provider,
            model=item.model,
            local=item.local,
            question=item.question,
            fact_sheet=item.sheet.model_dump(mode="json"),
            fact_sheet_sha256=item.sheet.digest(),
            output=item.output,
            verification=(item.verification.model_dump(mode="json") if item.verification else None),
            error_code=item.error_code,
            input_tokens=item.input_tokens,
            output_tokens=item.output_tokens,
            latency_ms=item.latency_ms,
            model_called=item.model_called,
            created_at=item.created_at,
        )
        with self._db.transaction() as session:
            session.add(row)
            session.flush()
            return _output(row)

    def list_outputs(
        self,
        *,
        limit: int,
        kind: OutputKind | None = None,
        statuses: Sequence[OutputStatus] | None = None,
    ) -> list[StoredOutput]:
        statement = (
            select(AIOutput).order_by(AIOutput.created_at.desc(), AIOutput.id.desc()).limit(limit)
        )
        if kind is not None:
            statement = statement.where(AIOutput.kind == kind.value)
        if statuses is not None:
            statement = statement.where(AIOutput.status.in_([s.value for s in statuses]))
        with self._db.transaction() as session:
            return [_output(row) for row in session.execute(statement).scalars()]

    def get_output(self, public_id: str) -> StoredOutput | None:
        statement = select(AIOutput).where(AIOutput.public_id == public_id)
        with self._db.transaction() as session:
            row = session.execute(statement).scalar_one_or_none()
            return _output(row) if row is not None else None

    def usage_since(self, since: datetime) -> Usage:
        """Model calls and tokens since ``since`` (the daily caps)."""

        statement = select(
            func.count(),
            func.coalesce(func.sum(AIOutput.input_tokens), 0),
            func.coalesce(func.sum(AIOutput.output_tokens), 0),
        ).where(AIOutput.created_at >= since, AIOutput.model_called.is_(True))
        with self._db.transaction() as session:
            requests, tokens_in, tokens_out = session.execute(statement).one()
        return Usage(requests=int(requests), tokens=int(tokens_in) + int(tokens_out))

    def purge(self, *, outputs_before: datetime, anomalies_before: datetime) -> tuple[int, int]:
        with self._db.transaction() as session:
            outputs = session.execute(delete(AIOutput).where(AIOutput.created_at < outputs_before))
            anomalies = session.execute(
                delete(AnomalyRecord).where(AnomalyRecord.bucket_start < anomalies_before)
            )
            return _rowcount(outputs), _rowcount(anomalies)


__all__ = [
    "AIRepository",
    "LatestPrice",
    "NewOutput",
    "OpenOpportunity",
    "OutputKind",
    "OutputStatus",
    "StoredAnomaly",
    "StoredOutput",
    "Usage",
    "VerificationStatus",
]
