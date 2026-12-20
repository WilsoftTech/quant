"""Pure rules for market-data ingestion (Phase 02).

Nothing here performs I/O. The ingestion service (``app/services/ingestion``) supplies clocks,
randomness and storage; this module decides *what* to query, *how* a provider page becomes a
storable snapshot, *how long* to wait between cycles and *which* alerts should be open.

Data minimization (docs/decisions/0008): advertiser nicknames never leave this module. They are
replaced by a keyed pseudonym (HMAC-SHA256) that is stable for the same advertiser, so later
phases can score merchant reliability without storing personal data in clear text.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Decimal
from enum import StrEnum
from itertools import product
from typing import Final

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from app.domain.market import (
    AdvertisementPage,
    AdvertisementQuery,
    LimitUnit,
    MarketAdvertisement,
    NonNegativeDecimal,
    PositiveDecimal,
    TradeDirection,
    TradingPair,
)
from app.domain.precision import (
    CRYPTO_STORAGE_SCALE,
    RATE_STORAGE_SCALE,
    RATIO_STORAGE_SCALE,
    financial_context,
    quantize,
)
from app.domain.provider import DataMode

#: Length (hex characters) of an advertiser pseudonym: 128 bits of the HMAC-SHA256 digest.
PSEUDONYM_LENGTH: Final = 32
#: Lower bound of the jitter factor applied to backoff delays (delays never exceed the cap).
BACKOFF_JITTER_FLOOR: Final = 0.8
#: Upper bound of the jitter factor applied to normal intervals (delays never undercut it).
INTERVAL_JITTER_CEILING: Final = 1.1


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SnapshotStatus(StrEnum):
    OK = "OK"
    FAILED = "FAILED"


class CycleOutcome(StrEnum):
    SUCCESS = "SUCCESS"  # every planned query returned data
    PARTIAL = "PARTIAL"  # some queries returned data
    FAILED = "FAILED"  # no query returned data


class AlertType(StrEnum):
    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"
    PROVIDER_RATE_LIMITED = "PROVIDER_RATE_LIMITED"
    DATA_STALE = "DATA_STALE"


class AlertSeverity(StrEnum):
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


# ----------------------------------------------------------------------------------------
# Query plan
# ----------------------------------------------------------------------------------------


class IngestionQuery(_Frozen):
    """One polled market slice: a pair, the user's direction and one payment method."""

    pair: TradingPair
    direction: TradeDirection
    payment_method_id: str = Field(min_length=1, max_length=64)

    @property
    def key(self) -> str:
        return f"{self.pair.symbol}:{self.direction.value}:{self.payment_method_id}"

    def to_advertisement_query(self, limit: int) -> AdvertisementQuery:
        return AdvertisementQuery(
            pair=self.pair,
            direction=self.direction,
            payment_method_id=self.payment_method_id,
            limit=limit,
        )


def plan_queries(
    pairs: tuple[TradingPair, ...], payment_method_ids: tuple[str, ...]
) -> tuple[IngestionQuery, ...]:
    """Every (pair, payment method, direction) combination, in a stable order."""

    return tuple(
        IngestionQuery(pair=pair, direction=direction, payment_method_id=method)
        for pair, method, direction in product(pairs, payment_method_ids, TradeDirection)
    )


# ----------------------------------------------------------------------------------------
# Snapshots
# ----------------------------------------------------------------------------------------


class SnapshotSummary(_Frozen):
    """Market-level view of one query result. Prices are fiat per unit of asset."""

    ad_count: int = Field(ge=0)
    best_price: PositiveDecimal | None
    worst_price: PositiveDecimal | None
    total_available_quantity: NonNegativeDecimal
    merchant_ad_count: int = Field(ge=0)


class AdvertisementRecord(_Frozen):
    """One advertisement as stored: rounded to storage scales, advertiser pseudonymized."""

    rank: int = Field(ge=1, le=20)
    advertisement_id: str = Field(min_length=1, max_length=64)
    price: PositiveDecimal
    available_quantity: NonNegativeDecimal
    min_limit: NonNegativeDecimal
    max_limit: NonNegativeDecimal
    limit_unit: LimitUnit
    limit_unit_verified: bool
    payment_method_ids: tuple[str, ...]
    payment_window_minutes: int | None = Field(default=None, ge=0)
    advertiser_key: str = Field(min_length=PSEUDONYM_LENGTH, max_length=PSEUDONYM_LENGTH)
    is_merchant: bool
    month_order_count: int | None = Field(default=None, ge=0)
    month_completion_ratio: NonNegativeDecimal | None = None
    positive_feedback_ratio: NonNegativeDecimal | None = None


class SnapshotRecord(_Frozen):
    """The result of one query attempt, successful or not."""

    query: IngestionQuery
    provider_id: str = Field(min_length=1, max_length=32)
    data_mode: DataMode
    status: SnapshotStatus
    observed_at: AwareDatetime
    latency_ms: int | None = Field(default=None, ge=0)
    error_code: str | None = Field(default=None, max_length=64)
    truncated_by_provider: bool = False
    summary: SnapshotSummary | None = None
    advertisements: tuple[AdvertisementRecord, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> SnapshotRecord:
        if self.status is SnapshotStatus.OK:
            if self.error_code is not None or self.summary is None:
                raise ValueError("an OK snapshot has a summary and no error code")
            if self.summary.ad_count != len(self.advertisements):
                raise ValueError("summary.ad_count must equal the number of advertisements")
        elif self.error_code is None or self.summary is not None or self.advertisements:
            raise ValueError("a FAILED snapshot has an error code and no data")
        return self


def summarize(page: AdvertisementPage) -> SnapshotSummary:
    ads = page.advertisements
    with financial_context():
        total = sum((ad.available_quantity for ad in ads), Decimal(0))
    if not ads:
        return SnapshotSummary(
            ad_count=0,
            best_price=None,
            worst_price=None,
            total_available_quantity=total,
            merchant_ad_count=0,
        )
    prices = [ad.price for ad in ads]
    lowest, highest = min(prices), max(prices)
    buying = page.query.direction.best_price_is_lowest
    return SnapshotSummary(
        ad_count=len(ads),
        best_price=lowest if buying else highest,
        worst_price=highest if buying else lowest,
        total_available_quantity=fit_scale(total, CRYPTO_STORAGE_SCALE),
        merchant_ad_count=sum(1 for ad in ads if ad.merchant.is_merchant),
    )


def pseudonymize_advertiser(key: bytes, provider_id: str, nickname: str) -> str:
    """Stable, keyed pseudonym for an advertiser. Not reversible without the key."""

    if not key:
        raise ValueError("a pseudonymization key is required")
    message = f"{provider_id}\x1f{nickname}".encode()
    return hmac.new(key, message, hashlib.sha256).hexdigest()[:PSEUDONYM_LENGTH]


def fit_scale(value: Decimal, scale: int) -> Decimal:
    """Round to ``scale`` digits (neutral, half-even) only when the value has more digits.

    Values that already fit keep their provider scale (``4313.00`` stays ``4313.00``), so no
    precision is invented; the database pads them to the column scale on storage.
    """

    exponent = value.as_tuple().exponent
    if isinstance(exponent, int) and exponent >= -scale:
        return value
    return quantize(value, scale, ROUND_HALF_EVEN)


def _ratio(value: Decimal | None) -> Decimal | None:
    return None if value is None else fit_scale(value, RATIO_STORAGE_SCALE)


def advertisement_record(
    rank: int, ad: MarketAdvertisement, pseudonym_key: bytes
) -> AdvertisementRecord:
    """Storage boundary: neutral rounding to column scales and advertiser pseudonymization."""

    return AdvertisementRecord(
        rank=rank,
        advertisement_id=ad.advertisement_id,
        price=fit_scale(ad.price, RATE_STORAGE_SCALE),
        available_quantity=fit_scale(ad.available_quantity, CRYPTO_STORAGE_SCALE),
        min_limit=fit_scale(ad.limits.minimum, CRYPTO_STORAGE_SCALE),
        max_limit=fit_scale(ad.limits.maximum, CRYPTO_STORAGE_SCALE),
        limit_unit=ad.limits.unit,
        limit_unit_verified=ad.limits.unit_verified,
        payment_method_ids=ad.payment_method_ids,
        payment_window_minutes=ad.payment_window_minutes,
        advertiser_key=pseudonymize_advertiser(pseudonym_key, ad.provider_id, ad.merchant.nickname),
        is_merchant=ad.merchant.is_merchant,
        month_order_count=ad.merchant.month_order_count,
        month_completion_ratio=_ratio(ad.merchant.month_completion_ratio),
        positive_feedback_ratio=_ratio(ad.merchant.positive_feedback_ratio),
    )


def successful_snapshot(
    query: IngestionQuery,
    page: AdvertisementPage,
    *,
    provider_id: str,
    data_mode: DataMode,
    observed_at: datetime,
    latency_ms: int | None,
    pseudonym_key: bytes,
) -> SnapshotRecord:
    ads = tuple(
        advertisement_record(rank, ad, pseudonym_key)
        for rank, ad in enumerate(page.advertisements, start=1)
    )
    return SnapshotRecord(
        query=query,
        provider_id=provider_id,
        data_mode=data_mode,
        status=SnapshotStatus.OK,
        observed_at=observed_at,
        latency_ms=latency_ms,
        truncated_by_provider=page.truncated_by_provider,
        summary=summarize(page),
        advertisements=ads,
    )


def failed_snapshot(
    query: IngestionQuery,
    *,
    provider_id: str,
    data_mode: DataMode,
    observed_at: datetime,
    latency_ms: int | None,
    error_code: str,
) -> SnapshotRecord:
    return SnapshotRecord(
        query=query,
        provider_id=provider_id,
        data_mode=data_mode,
        status=SnapshotStatus.FAILED,
        observed_at=observed_at,
        latency_ms=latency_ms,
        error_code=error_code,
    )


def cycle_outcome(succeeded: int, planned: int) -> CycleOutcome:
    if planned <= 0:
        raise ValueError("a cycle plans at least one query")
    if succeeded >= planned:
        return CycleOutcome.SUCCESS
    return CycleOutcome.PARTIAL if succeeded > 0 else CycleOutcome.FAILED


# ----------------------------------------------------------------------------------------
# Scheduling
# ----------------------------------------------------------------------------------------


def next_delay_seconds(
    *, interval: float, backoff_level: int, max_backoff: float, jitter: float
) -> float:
    """Delay before the next cycle.

    * ``backoff_level == 0``: the normal interval stretched by up to 10 % jitter. It is never
      shorter than ``interval``, so each query keeps its minimum spacing.
    * ``backoff_level >= 1`` (failed or rate-limited cycles): exponential backoff
      ``interval * 2**level`` capped at ``max_backoff``, then jittered down by up to 20 % so
      retries spread out without ever exceeding the cap. It never drops below ``interval``.

    ``jitter`` is a uniform random number in [0, 1).
    """

    if interval <= 0 or max_backoff < interval:
        raise ValueError("require 0 < interval <= max_backoff")
    if backoff_level < 0 or not 0 <= jitter < 1:
        raise ValueError("backoff_level must be >= 0 and jitter in [0, 1)")
    if backoff_level == 0:
        return interval * (1 + (INTERVAL_JITTER_CEILING - 1) * jitter)
    capped = min(max_backoff, interval * 2 ** min(backoff_level, 32))
    jittered = capped * (BACKOFF_JITTER_FLOOR + (1 - BACKOFF_JITTER_FLOOR) * jitter)
    return max(interval, jittered)


# ----------------------------------------------------------------------------------------
# Alerts
# ----------------------------------------------------------------------------------------


class AlertCondition(_Frozen):
    alert_type: AlertType
    severity: AlertSeverity
    message: str = Field(min_length=1, max_length=500)


def is_stale(
    last_ok_at: datetime | None, *, now: datetime, running_since: datetime, stale_after: float
) -> bool:
    """A query is stale when its newest successful snapshot is older than ``stale_after``.

    A query that has never succeeded becomes stale once the service has been running for
    ``stale_after`` seconds (it gets a fair chance to collect data first).
    """

    reference = last_ok_at or running_since
    return (now - reference).total_seconds() > stale_after


def evaluate_alerts(
    *,
    consecutive_failed_cycles: int,
    failure_threshold: int,
    rate_limited: bool,
    stale_queries: int,
    total_queries: int,
    stale_after_seconds: int,
) -> dict[AlertType, AlertCondition]:
    """The alerts that should be open now. Messages never contain raw provider text."""

    alerts: dict[AlertType, AlertCondition] = {}
    if consecutive_failed_cycles >= failure_threshold:
        alerts[AlertType.PROVIDER_UNAVAILABLE] = AlertCondition(
            alert_type=AlertType.PROVIDER_UNAVAILABLE,
            severity=AlertSeverity.CRITICAL,
            message=(
                f"No market data in {consecutive_failed_cycles} consecutive ingestion cycles."
            ),
        )
    if rate_limited:
        alerts[AlertType.PROVIDER_RATE_LIMITED] = AlertCondition(
            alert_type=AlertType.PROVIDER_RATE_LIMITED,
            severity=AlertSeverity.WARNING,
            message="The provider rate-limited ingestion; polling is backing off.",
        )
    if stale_queries > 0:
        alerts[AlertType.DATA_STALE] = AlertCondition(
            alert_type=AlertType.DATA_STALE,
            severity=AlertSeverity.WARNING,
            message=(
                f"{stale_queries} of {total_queries} market slices have no data newer than "
                f"{stale_after_seconds} s."
            ),
        )
    return alerts
