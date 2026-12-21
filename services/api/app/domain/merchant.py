"""Counterparty (advertiser) reliability score (Phase 03, docs/decisions/0011).

The score summarizes the provider's own 30-day statistics for an advertiser into one number in
[0, 1] and a letter grade. It is an aid for ranking, not a guarantee: Binance computes the
inputs, and they describe the past month only.

    score = 0.5 * completion ratio + 0.3 * positive feedback ratio + 0.2 * volume factor
    volume factor = min(30-day orders, 100) / 100

A missing input counts as 0 and marks the score ``incomplete`` (never optimistic). Advertisers
with fewer than :data:`LOW_HISTORY_ORDERS` orders are flagged ``low_history``. The score is
rounded down to 4 decimals so rounding can only lower it.
"""

from __future__ import annotations

from decimal import ROUND_FLOOR, Decimal
from enum import StrEnum
from typing import Final

from pydantic import BaseModel, ConfigDict, Field

from app.domain.precision import financial_context, quantize

COMPLETION_WEIGHT: Final = Decimal("0.5")
FEEDBACK_WEIGHT: Final = Decimal("0.3")
VOLUME_WEIGHT: Final = Decimal("0.2")
#: 30-day order count at which the volume factor saturates.
VOLUME_SATURATION_ORDERS: Final = 100
#: Below this many 30-day orders the ratios rest on too few trades to mean much.
LOW_HISTORY_ORDERS: Final = 20
SCORE_SCALE: Final = 4


class MerchantGrade(StrEnum):
    A = "A"  # score >= 0.95
    B = "B"  # score >= 0.85
    C = "C"  # score >= 0.70
    D = "D"  # below 0.70


_GRADE_FLOORS: Final = (
    (Decimal("0.95"), MerchantGrade.A),
    (Decimal("0.85"), MerchantGrade.B),
    (Decimal("0.70"), MerchantGrade.C),
)


class MerchantScore(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    score: Decimal = Field(ge=0, le=1)
    grade: MerchantGrade
    #: True when the provider did not report every input (missing inputs count as 0).
    incomplete: bool
    #: True when the advertiser has fewer than LOW_HISTORY_ORDERS orders in 30 days (or unknown).
    low_history: bool


def score_merchant(
    *,
    month_order_count: int | None,
    month_completion_ratio: Decimal | None,
    positive_feedback_ratio: Decimal | None,
) -> MerchantScore:
    for ratio in (month_completion_ratio, positive_feedback_ratio):
        if ratio is not None and not Decimal(0) <= ratio <= Decimal(1):
            raise ValueError("ratios must be fractions in [0, 1]")
    if month_order_count is not None and month_order_count < 0:
        raise ValueError("month_order_count must be >= 0")

    completion = month_completion_ratio if month_completion_ratio is not None else Decimal(0)
    feedback = positive_feedback_ratio if positive_feedback_ratio is not None else Decimal(0)
    orders = month_order_count if month_order_count is not None else 0
    with financial_context():
        volume = Decimal(min(orders, VOLUME_SATURATION_ORDERS)) / VOLUME_SATURATION_ORDERS
        raw = COMPLETION_WEIGHT * completion + FEEDBACK_WEIGHT * feedback + VOLUME_WEIGHT * volume
    score = quantize(raw, SCORE_SCALE, ROUND_FLOOR)
    grade = next((g for floor, g in _GRADE_FLOORS if score >= floor), MerchantGrade.D)
    return MerchantScore(
        score=score,
        grade=grade,
        incomplete=None in (month_order_count, month_completion_ratio, positive_feedback_ratio),
        low_history=month_order_count is None or month_order_count < LOW_HISTORY_ORDERS,
    )
