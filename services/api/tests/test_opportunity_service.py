"""Opportunity engine wired to real ingestion cycles (fake clock, scripted LIVE provider).

These tests prove detection, lifecycle, freshness gating and batched persistence. They do not
prove that real opportunities exist on Binance.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from itertools import count

import pytest

from app.domain.costs import CostProfile
from app.domain.ingestion import plan_queries
from app.domain.market import TradeDirection
from app.domain.opportunity import Profitability, Thresholds
from app.domain.opportunity_lifecycle import EndReason, OpportunityState, TrackedOpportunity
from app.services.ingestion.service import IngestionService
from app.services.opportunities.repository import OpportunityRepository
from app.services.opportunities.service import OpportunityConfig, OpportunityService
from app.services.opportunities.views import current_merchants, engine_status
from app.services.provider_registry import ProviderRegistry
from tests.opportunity_helpers import PAIR, ScriptedProvider, market_ad, profile
from tests.test_ingestion_service import KEY, FakeClock, FakeRepository, FakeSleep, config

pytestmark = pytest.mark.anyio

MTN, AIRTEL = "MTNMobileMoney", "airtelmoney"
METHODS = (MTN, AIRTEL)
BUY, SELL = TradeDirection.USER_BUYS_ASSET, TradeDirection.USER_SELLS_ASSET


class FakeOpportunityRepository(OpportunityRepository):
    def __init__(self) -> None:
        self.rows: dict[str, TrackedOpportunity] = {}
        self.writes: list[int] = []
        self.closed: list[EndReason] = []
        self.profiles: list[str] = []
        self.fail = False

    def upsert(self, items: Sequence[TrackedOpportunity]) -> int:
        if self.fail:
            raise ConnectionError("database down")
        for item in items:
            self.rows[item.id] = item
        self.writes.append(len(items))
        return len(items)

    def close_open(self, ended_at: datetime, reason: EndReason) -> int:
        self.closed.append(reason)
        return 2

    def record_cost_profile(self, profile: CostProfile, loaded_at: datetime) -> bool:
        self.profiles.append(profile.version)
        return True

    def purge(self, cutoff: datetime) -> int:
        return 0


def build(
    *,
    cost: CostProfile | None = None,
    flush_interval: int = 0,
    thresholds: Thresholds | None = None,
) -> tuple[
    ScriptedProvider, IngestionService, OpportunityService, FakeOpportunityRepository, FakeClock
]:
    clock = FakeClock()
    provider = ScriptedProvider(clock)
    registry = ProviderRegistry(
        {provider.provider_id: provider}, provider.provider_id, health_ttl_seconds=60
    )
    ingestion = IngestionService(
        config=config(payment_method_ids=METHODS, flush_interval_seconds=flush_interval),
        registry=registry,
        repository=FakeRepository(),
        queries=plan_queries((PAIR,), METHODS),
        pseudonym_key=KEY,
        clock=clock,
        sleep=FakeSleep(clock),
        random=lambda: 0.5,
    )
    repository = FakeOpportunityRepository()
    counter = count(1)
    engine = OpportunityService(
        config=OpportunityConfig(
            enabled=True,
            thresholds=thresholds or Thresholds(),
            max_per_rail_pair=5,
            retention_days=90,
            flush_interval_seconds=flush_interval,
        ),
        ingestion=ingestion,
        repository=repository,
        profile=cost,
        clock=clock,
        new_id=lambda: f"00000000-0000-0000-0000-{next(counter):012d}",
    )
    ingestion.add_cycle_listener(engine.on_cycle)
    return provider, ingestion, engine, repository, clock


def profitable_market(provider: ScriptedProvider, *, sell_price: str = "3760") -> None:
    provider.script = {
        (BUY, MTN): [market_ad("b1", BUY, "3700", MTN, nickname="nick-zq7")],
        (SELL, MTN): [market_ad("s1", SELL, sell_price, MTN, nickname="nick-xk4")],
        (BUY, AIRTEL): [market_ad("b2", BUY, "3800", AIRTEL)],
        (SELL, AIRTEL): [market_ad("s2", SELL, "3650", AIRTEL)],
    }


async def test_cycle_detects_then_activates_a_gross_only_opportunity_without_costs() -> None:
    provider, ingestion, engine, repository, clock = build()
    profitable_market(provider)

    await ingestion.run_cycle()
    (opportunity,) = engine.active()
    assert opportunity.state is OpportunityState.DETECTED
    assert opportunity.evaluation.profitability is Profitability.GROSS_ONLY
    assert opportunity.evaluation.net_profit is None
    assert opportunity.evaluation.key == f"binance|{MTN}|b1|{MTN}|s1"
    # Advertisers reach the engine only as pseudonyms.
    dumped = opportunity.evaluation.model_dump_json()
    assert "nick-zq7" not in dumped
    assert "nick-xk4" not in dumped
    assert repository.rows[opportunity.id].state is OpportunityState.DETECTED

    clock.advance(60)
    await ingestion.run_cycle()
    (active,) = engine.active()
    assert active.state is OpportunityState.ACTIVE
    assert active.id == opportunity.id
    assert repository.rows[active.id].state is OpportunityState.ACTIVE


async def test_known_costs_make_it_net_profitable() -> None:
    provider, ingestion, engine, _, _ = build(cost=profile())
    profitable_market(provider)
    await ingestion.run_cycle()
    (opportunity,) = engine.active()
    assert opportunity.evaluation.profitability is Profitability.NET_PROFITABLE
    assert opportunity.evaluation.net_profit is not None
    assert opportunity.evaluation.net_profit > 0


async def test_price_move_invalidates_and_disappearing_ad_expires() -> None:
    provider, ingestion, engine, repository, clock = build()
    profitable_market(provider)
    await ingestion.run_cycle()
    (first,) = engine.active()

    profitable_market(provider, sell_price="3690")  # spread gone, both ads still listed
    clock.advance(60)
    await ingestion.run_cycle()
    assert engine.active() == []
    assert repository.rows[first.id].state is OpportunityState.INVALIDATED
    assert repository.rows[first.id].end_reason is EndReason.NO_LONGER_QUALIFIES

    profitable_market(provider)
    clock.advance(60)
    await ingestion.run_cycle()
    (second,) = engine.active()
    assert second.id != first.id  # an ended opportunity never reopens

    provider.script[(SELL, MTN)] = []
    clock.advance(60)
    await ingestion.run_cycle()
    assert repository.rows[second.id].end_reason is EndReason.AD_GONE


async def test_stale_data_hides_then_expires_opportunities() -> None:
    provider, ingestion, engine, repository, clock = build()
    profitable_market(provider)
    await ingestion.run_cycle()
    (opportunity,) = engine.active()

    provider.down = True
    clock.advance(60)
    await ingestion.run_cycle()  # failed cycle: last good data still within 180 s
    assert [o.id for o in engine.active()] == [opportunity.id]

    clock.advance(200)  # older than the stale threshold, before the next evaluation
    assert engine.active() == []  # read-time freshness check hides it immediately
    assert opportunity.id in {o.id for o in engine.state.open.values()}

    await ingestion.run_cycle()
    assert engine.state.open == {}
    assert repository.rows[opportunity.id].state is OpportunityState.EXPIRED
    assert repository.rows[opportunity.id].end_reason is EndReason.DATA_STALE


async def test_unchanged_opportunities_are_not_rewritten_and_writes_are_batched() -> None:
    provider, ingestion, engine, repository, clock = build(flush_interval=900)
    profitable_market(provider)
    await ingestion.run_cycle()  # first flush is immediate
    assert repository.writes == [1]
    for _ in range(3):
        clock.advance(60)
        await ingestion.run_cycle()
    assert repository.writes == [1]  # ACTIVE transition waits for the flush interval
    assert engine.pending_writes == 1
    clock.advance(900)
    await ingestion.run_cycle()
    assert repository.writes == [1, 1]
    assert engine.pending_writes == 0


async def test_failed_flush_keeps_changes() -> None:
    provider, ingestion, engine, repository, _ = build()
    profitable_market(provider)
    repository.fail = True
    await ingestion.run_cycle()
    assert engine.pending_writes == 1
    assert engine.state.last_flush_failed
    repository.fail = False
    await engine.flush()
    assert engine.pending_writes == 0
    assert len(repository.rows) == 1


async def test_start_closes_previous_runs_and_records_the_profile() -> None:
    _, _, engine, repository, _ = build(cost=profile())
    await engine.start()
    assert repository.closed == [EndReason.ENGINE_RESTARTED]
    assert repository.profiles == ["test-1"]
    assert engine.state.restarted_closed == 2


async def test_counterparty_threshold_filters_and_status_reports() -> None:
    provider, ingestion, engine, _, _ = build(
        thresholds=Thresholds(min_counterparty_score=Decimal("0.99"))
    )
    profitable_market(provider)
    await ingestion.run_cycle()
    assert engine.active() == []  # 0.5*0.98 + 0.3*0.99 + 0.2 = 0.987 < 0.99
    status = engine_status(engine)
    assert status.cost_profile is None
    assert status.fresh_slices == 4
    assert status.total_slices == 4
    merchants = current_merchants(engine)
    # Both Airtel ads belong to the nickname "trader": one pseudonym, two listings.
    assert len(merchants) == 3
    assert sorted(m.listings for m in merchants) == [1, 1, 2]
    assert all(len(m.advertiser_key) == 32 for m in merchants)


async def test_a_failing_listener_never_breaks_ingestion() -> None:
    provider, ingestion, _, _, _ = build()
    profitable_market(provider)

    async def broken() -> None:
        raise RuntimeError("bug")

    ingestion.add_cycle_listener(broken)
    report = await ingestion.run_cycle()
    assert report.succeeded == 4
    assert ingestion.state.cycles_completed == 1
