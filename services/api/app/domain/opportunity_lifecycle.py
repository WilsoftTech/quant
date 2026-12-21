"""Opportunity lifecycle (Phase 03, docs/decisions/0010). Pure: no clock, no I/O.

States::

    DETECTED ──seen again──▶ ACTIVE
        │                      │
        └──────────┬───────────┘
                   ▼
     EXPIRED      (a leg's slice is no longer fresh, or one of the two ads disappeared)
     INVALIDATED  (both ads are still listed, but the cycle no longer qualifies:
                   prices, quantities or limits moved against it)

An opportunity seen in a single evaluation is only ``DETECTED``; it becomes ``ACTIVE`` when the
next evaluation, on newer snapshots, still finds it. Ended opportunities never reopen: if the
same cycle qualifies again later it is a new opportunity with a new id.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.domain.market import TradeDirection
from app.domain.opportunity import Evaluation, rank


class OpportunityState(StrEnum):
    DETECTED = "DETECTED"
    ACTIVE = "ACTIVE"
    EXPIRED = "EXPIRED"
    INVALIDATED = "INVALIDATED"

    @property
    def is_open(self) -> bool:
        return self in (OpportunityState.DETECTED, OpportunityState.ACTIVE)


class EndReason(StrEnum):
    DATA_STALE = "DATA_STALE"
    AD_GONE = "AD_GONE"
    NO_LONGER_QUALIFIES = "NO_LONGER_QUALIFIES"
    ENGINE_RESTARTED = "ENGINE_RESTARTED"


class TrackedOpportunity(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1, max_length=36)
    state: OpportunityState
    evaluation: Evaluation
    detected_at: AwareDatetime
    activated_at: AwareDatetime | None = None
    last_evaluated_at: AwareDatetime
    ended_at: AwareDatetime | None = None
    end_reason: EndReason | None = None
    evaluations: int = Field(default=1, ge=1)

    @property
    def key(self) -> str:
        return self.evaluation.key


@dataclass(frozen=True, slots=True)
class MarketView:
    """What the latest evaluation saw: fresh slices and the ads listed in them."""

    #: (direction, payment rail) slices whose newest data is fresh.
    fresh_slices: frozenset[tuple[TradeDirection, str]]
    #: (direction, payment rail, advertisement id) for every ad in a fresh slice.
    listed_ads: frozenset[tuple[TradeDirection, str, str]]


@dataclass(frozen=True, slots=True)
class LifecycleResult:
    open: dict[str, TrackedOpportunity]
    #: Opportunities created or changed by this step (to persist).
    changed: list[TrackedOpportunity]


def material(evaluation: Evaluation) -> tuple[object, ...]:
    """The money-relevant content of an evaluation.

    Observation times change every cycle; persisting an opportunity only when this tuple
    changes keeps database writes proportional to real market changes.
    """

    return (
        evaluation.buy.ad.price,
        evaluation.sell.ad.price,
        evaluation.quantity,
        evaluation.fiat_paid,
        evaluation.fiat_received,
        evaluation.total_costs,
        evaluation.net_profit,
        evaluation.profitability,
        evaluation.gate.blockers,
        evaluation.cost_profile_sha256,
        evaluation.size_bound_by,
    )


def _end_reason(evaluation: Evaluation, view: MarketView) -> EndReason:
    legs = (evaluation.buy, evaluation.sell)
    if any((leg.direction, leg.payment_method_id) not in view.fresh_slices for leg in legs):
        return EndReason.DATA_STALE
    if any(
        (leg.direction, leg.payment_method_id, leg.ad.advertisement_id) not in view.listed_ads
        for leg in legs
    ):
        return EndReason.AD_GONE
    return EndReason.NO_LONGER_QUALIFIES


def _end(tracked: TrackedOpportunity, reason: EndReason, now: datetime) -> TrackedOpportunity:
    state = (
        OpportunityState.INVALIDATED
        if reason is EndReason.NO_LONGER_QUALIFIES
        else OpportunityState.EXPIRED
    )
    # The wall clock can step back; an end before the detection would never be storable.
    ended_at = max(now, tracked.detected_at)
    return tracked.model_copy(update={"state": state, "ended_at": ended_at, "end_reason": reason})


def advance(
    open_opportunities: Mapping[str, TrackedOpportunity],
    qualifying: Mapping[str, Evaluation],
    view: MarketView,
    *,
    now: datetime,
    max_per_rail_pair: int,
    new_id: Callable[[], str],
) -> LifecycleResult:
    """Apply one evaluation round to the open opportunities.

    * An open opportunity that still qualifies is updated (DETECTED becomes ACTIVE).
    * One that no longer qualifies ends: EXPIRED or INVALIDATED (see the module docstring).
    * New qualifying cycles are DETECTED, at most ``max_per_rail_pair`` open per rail pair
      (the best-ranked first). An open opportunity is never displaced by a better newcomer.
    """

    if max_per_rail_pair < 1:
        raise ValueError("max_per_rail_pair must be >= 1")
    still_open: dict[str, TrackedOpportunity] = {}
    changed: list[TrackedOpportunity] = []

    for key, tracked in open_opportunities.items():
        evaluation = qualifying.get(key)
        if evaluation is None:
            changed.append(_end(tracked, _end_reason(tracked.evaluation, view), now))
            continue
        updated = tracked.model_copy(
            update={
                "evaluation": evaluation,
                "last_evaluated_at": now,
                "evaluations": tracked.evaluations + 1,
            }
        )
        if tracked.state is OpportunityState.DETECTED:
            updated = updated.model_copy(
                update={"state": OpportunityState.ACTIVE, "activated_at": now}
            )
        still_open[key] = updated
        if updated.state is not tracked.state or material(evaluation) != material(
            tracked.evaluation
        ):
            changed.append(updated)

    per_pair = Counter(t.evaluation.rail_pair for t in still_open.values())
    for evaluation in rank(e for k, e in qualifying.items() if k not in still_open):
        if per_pair[evaluation.rail_pair] >= max_per_rail_pair:
            continue
        per_pair[evaluation.rail_pair] += 1
        created = TrackedOpportunity(
            id=new_id(),
            state=OpportunityState.DETECTED,
            evaluation=evaluation,
            detected_at=now,
            last_evaluated_at=now,
        )
        still_open[evaluation.key] = created
        changed.append(created)

    return LifecycleResult(open=still_open, changed=changed)
