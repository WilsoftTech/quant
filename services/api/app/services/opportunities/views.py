"""Read models: opportunity engine state and stored rows rendered as API schemas."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from app.domain.ingestion import AdvertisementRecord, SnapshotStatus
from app.domain.market import TradeDirection
from app.domain.merchant import score_merchant
from app.domain.opportunity import Leg
from app.domain.opportunity_lifecycle import TrackedOpportunity
from app.domain.profitability import PnlBasis, cost_blockers
from app.domain.provider import DataFreshness, DataMode
from app.schemas.opportunities import (
    CostReadiness,
    LegView,
    MerchantDetailView,
    MerchantSummaryView,
    OpportunityEngineStatus,
    OpportunityView,
)
from app.services.ingestion.views import advertisement_view
from app.services.opportunities.repository import MerchantHistory
from app.services.opportunities.service import FRESH_STATES, OpportunityService


def _leg_view(leg: Leg) -> LegView:
    return LegView(
        direction=leg.direction,
        payment_method_id=leg.payment_method_id,
        observed_at=leg.observed_at,
        advertisement=advertisement_view(leg.ad),
        counterparty=leg.counterparty,
    )


def opportunity_freshness(
    item: TrackedOpportunity, *, now: datetime, stale_after_seconds: int
) -> DataFreshness:
    """Freshness of the older leg. MOCK data is always MOCK, never LIVE."""

    e = item.evaluation
    older = min(e.buy.observed_at, e.sell.observed_at)
    if e.data_mode is DataMode.MOCK:
        return DataFreshness.mock(older)
    return DataFreshness.live(older, stale_after_seconds).evaluated_at(now)


def opportunity_view(
    item: TrackedOpportunity, *, now: datetime, stale_after_seconds: int
) -> OpportunityView:
    """Render an item that ``OpportunityService.present`` has passed through the gate."""

    e = item.evaluation
    return OpportunityView(
        id=item.id,
        state=item.state,
        freshness=opportunity_freshness(item, now=now, stale_after_seconds=stale_after_seconds),
        detected_at=item.detected_at,
        activated_at=item.activated_at,
        last_evaluated_at=item.last_evaluated_at,
        ended_at=item.ended_at,
        end_reason=item.end_reason,
        evaluations=item.evaluations,
        kind=e.kind,
        profitability=e.profitability,
        provider_id=e.provider_id,
        data_mode=e.data_mode,
        pair=e.pair,
        buy=_leg_view(e.buy),
        sell=_leg_view(e.sell),
        quantity=e.quantity,
        fiat_paid=e.fiat_paid,
        fiat_received=e.fiat_received,
        gross_profit=e.gross_profit,
        gross_spread_ratio=e.gross_spread_ratio,
        pnl_basis=PnlBasis.PROJECTED,
        gate=e.gate,
        projection=e.projection,
        capital_required=e.capital_required,
        limits_verified=e.limits_verified,
        size_bound_by=list(e.size_bound_by),
        worst_case_minutes=e.worst_case_minutes,
        warnings=list(e.warnings),
        cost_profile_version=e.cost_profile_version,
    )


def polled_rails(service: OpportunityService) -> tuple[str, ...]:
    return tuple(dict.fromkeys(q.payment_method_id for q in service.ingestion.queries))


def cost_readiness(service: OpportunityService) -> CostReadiness:
    costs, rails = service.costs.current(), polled_rails(service)
    pair = service.ingestion.queries[0].pair if service.ingestion.queries else None
    ready = sum(
        1
        for buy in rails
        for sell in rails
        if pair is not None
        and not cost_blockers(costs, buy, sell, asset=pair.asset, fiat=pair.fiat)
    )
    profile = costs.profile_version
    return CostReadiness(
        ready_rail_pairs=ready,
        total_rail_pairs=len(rails) ** 2,
        settlement_profile_version=profile.version if profile else None,
    )


def engine_status(service: OpportunityService) -> OpportunityEngineStatus:
    state, config = service.state, service.config
    ingestion = service.ingestion
    return OpportunityEngineStatus(
        enabled=config.enabled,
        provider_id=ingestion.provider_id,
        data_mode=ingestion.data_mode,
        costs=cost_readiness(service),
        thresholds=config.thresholds,
        max_per_rail_pair=config.max_per_rail_pair,
        retention_days=config.retention_days,
        evaluations=state.evaluations,
        last_evaluated_at=state.last_evaluated_at,
        fresh_slices=state.fresh_slices,
        total_slices=len(ingestion.queries),
        open_opportunities=len(state.open),
        active_opportunities=len(service.active()),
        detected_total=state.detected_total,
        ended_total=state.ended_total,
        pending_writes=service.pending_writes,
        last_flush_at=state.last_flush_at,
        last_flush_failed=state.last_flush_failed,
    )


def current_merchants(service: OpportunityService) -> list[MerchantSummaryView]:
    """Advertisers in the fresh snapshots held in memory, best score first.

    Statistics come from each advertiser's most recent observation.
    """

    latest: dict[str, tuple[datetime, AdvertisementRecord]] = {}
    listings: dict[str, int] = defaultdict(int)
    directions: dict[str, set[TradeDirection]] = defaultdict(set)
    rails: dict[str, set[str]] = defaultdict(set)
    for query_state in service.ingestion.latest():
        record = query_state.last_ok
        if record is None or record.status is not SnapshotStatus.OK:
            continue
        if service.ingestion.freshness(record).state not in FRESH_STATES:
            continue
        for ad in record.advertisements:
            key = ad.advertiser_key
            if key not in latest or record.observed_at > latest[key][0]:
                latest[key] = (record.observed_at, ad)
            listings[key] += 1
            directions[key].add(record.query.direction)
            rails[key].add(record.query.payment_method_id)
    views = [
        MerchantSummaryView(
            advertiser_key=key,
            is_merchant=ad.is_merchant,
            month_order_count=ad.month_order_count,
            month_completion_ratio=ad.month_completion_ratio,
            positive_feedback_ratio=ad.positive_feedback_ratio,
            score=score_merchant(
                month_order_count=ad.month_order_count,
                month_completion_ratio=ad.month_completion_ratio,
                positive_feedback_ratio=ad.positive_feedback_ratio,
            ),
            listings=listings[key],
            directions=sorted(directions[key]),
            payment_method_ids=sorted(rails[key]),
        )
        for key, (_, ad) in latest.items()
    ]
    return sorted(views, key=lambda v: (-v.score.score, v.advertiser_key))


def merchant_detail(history: MerchantHistory, *, window_days: int) -> MerchantDetailView:
    return MerchantDetailView(
        advertiser_key=history.advertiser_key,
        is_merchant=history.is_merchant,
        month_order_count=history.month_order_count,
        month_completion_ratio=history.month_completion_ratio,
        positive_feedback_ratio=history.positive_feedback_ratio,
        score=score_merchant(
            month_order_count=history.month_order_count,
            month_completion_ratio=history.month_completion_ratio,
            positive_feedback_ratio=history.positive_feedback_ratio,
        ),
        ad_observations=history.ad_observations,
        snapshots=history.snapshots,
        days_observed=history.days_observed,
        first_seen_at=history.first_seen_at,
        last_seen_at=history.last_seen_at,
        directions=[TradeDirection(d) for d in history.directions],
        payment_method_ids=list(history.payment_method_ids),
        history_window_days=window_days,
    )
