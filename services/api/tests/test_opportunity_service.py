"""Opportunity engine wired to real ingestion cycles (fake clock, scripted LIVE provider).

These tests prove detection, lifecycle, freshness gating and batched persistence. They do not
prove that real opportunities exist on Binance.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from itertools import count

import anyio
import pytest
from anyio import to_thread

from app.domain.costs import CostBook, CostProblem
from app.domain.ingestion import plan_queries
from app.domain.market import MarketAdvertisement, TradeDirection
from app.domain.opportunity import Profitability, Thresholds
from app.domain.opportunity_lifecycle import EndReason, OpportunityState, TrackedOpportunity
from app.domain.profitability import BlockerCode, ResolvedCosts
from app.services.costs.repository import CostRepository
from app.services.costs.service import CostService
from app.services.ingestion.service import IngestionService
from app.services.opportunities.repository import OpportunityRepository
from app.services.opportunities.service import OpportunityConfig, OpportunityService
from app.services.opportunities.views import current_merchants, engine_status
from app.services.provider_registry import ProviderRegistry
from tests.cost_helpers import (
    MTN_SEND,
    approved,
    book,
    pending,
    rejected,
    settlement,
    tariffs,
    verified_book,
)
from tests.opportunity_helpers import PAIR, ScriptedProvider, market_ad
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
        self.close_fails = False
        self.purges: list[datetime] = []

    def upsert(self, items: Sequence[TrackedOpportunity]) -> int:
        if self.fail:
            raise ConnectionError("database down")
        for item in items:
            self.rows[item.id] = item
        self.writes.append(len(items))
        return len(items)

    def close_open(self, ended_at: datetime, reason: EndReason) -> int:
        if self.close_fails:
            raise ConnectionError("database down")
        assert not self.writes, "closing after a write could end this process's own rows"
        self.closed.append(reason)
        return 2

    def record_cost_profile(self, costs: ResolvedCosts, loaded_at: datetime) -> bool:
        assert costs.fingerprint is not None
        self.profiles.append(costs.fingerprint)
        return True

    def purge(self, cutoff: datetime) -> int:
        self.purges.append(cutoff)
        return 0


class FakeCostRepository(CostRepository):
    """Serves whatever ``book`` holds, stamped with the time it was read."""

    def __init__(self, stored: CostBook) -> None:
        self.book = stored
        self.fail = False
        self.loads = 0

    def load(self, now: datetime) -> CostBook:
        if self.fail:
            raise ConnectionError("database down")
        self.loads += 1
        return self.book.model_copy(update={"loaded_at": now})


def cost_store(engine: OpportunityService) -> FakeCostRepository:
    assert isinstance(engine.costs.repository, FakeCostRepository)
    return engine.costs.repository


def blockers(item: TrackedOpportunity) -> list[BlockerCode]:
    assert item.evaluation.net_profit is None
    assert item.evaluation.profitability is Profitability.GROSS_ONLY
    return [b.code for b in item.evaluation.gate.blockers]


def build(
    *,
    cost: CostBook | None = None,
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
        costs=CostService(
            FakeCostRepository(cost) if cost is not None else None,
            timezone="Africa/Kampala",
            clock=clock,
        ),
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


async def test_verified_costs_make_it_net_profitable() -> None:
    provider, ingestion, engine, _, _ = build(cost=verified_book())
    profitable_market(provider)
    await ingestion.run_cycle()
    (opportunity,) = engine.active()
    assert opportunity.evaluation.profitability is Profitability.NET_PROFITABLE
    assert opportunity.evaluation.net_profit is not None
    assert opportunity.evaluation.net_profit > 0


async def test_unverified_costs_keep_it_gross_only() -> None:
    items = [pending(t) for t in tariffs()]
    provider, ingestion, engine, repository, _ = build(cost=book(items, [approved(settlement())]))
    profitable_market(provider)
    await ingestion.run_cycle()
    (opportunity,) = engine.active()
    assert blockers(opportunity) == [BlockerCode.TARIFF_UNVERIFIED] * 4
    assert repository.rows[opportunity.id].evaluation.net_profit is None


async def test_a_revoked_tariff_withdraws_the_net_figure_before_the_next_evaluation() -> None:
    provider, ingestion, engine, _, _ = build(cost=verified_book())
    profitable_market(provider)
    await ingestion.run_cycle()
    (before,) = engine.active()
    assert before.evaluation.net_profit is not None

    revoked = [rejected(t) if t.key == MTN_SEND else approved(t) for t in tariffs()]
    cost_store(engine).book = book(revoked, [approved(settlement())])
    await engine.costs.refresh()  # what every cost endpoint does
    (after,) = engine.active()
    assert blockers(after) == [BlockerCode.COSTS_CHANGED]
    found = engine.find(before.id)
    assert found is not None
    assert blockers(found) == [BlockerCode.COSTS_CHANGED]


async def test_an_older_reload_cannot_undo_a_revocation_already_loaded() -> None:
    entered, release = threading.Event(), threading.Event()

    class Stalling(FakeCostRepository):
        """The first load reads the stored book, then stalls before returning it."""

        def load(self, now: datetime) -> CostBook:
            read = super().load(now)
            if self.loads == 1:
                entered.set()
                release.wait(5)
            return read

    store = Stalling(verified_book())
    costs = CostService(store, timezone="Africa/Kampala", clock=FakeClock())
    revoked = [rejected(t) if t.key == MTN_SEND else approved(t) for t in tariffs()]
    async with anyio.create_task_group() as group:
        group.start_soon(costs.refresh)  # reads the approved book
        await to_thread.run_sync(entered.wait, 5)
        store.book = book(revoked, [approved(settlement())])  # the operator revokes
        group.start_soon(costs.refresh)
        await anyio.sleep(0.05)  # an unserialized second reload would install the revocation here
        release.set()  # ...and the first one would then restore the approved copy
    assert isinstance(costs.current().tariff(MTN_SEND), CostProblem)


async def test_costs_that_cannot_be_refreshed_stop_supporting_a_net_figure() -> None:
    provider, ingestion, engine, _, clock = build(cost=verified_book())
    profitable_market(provider)
    await ingestion.run_cycle()
    cost_store(engine).fail = True
    clock.advance(170)  # still within three refresh intervals
    await ingestion.run_cycle()
    assert engine.active()[0].evaluation.net_profit is not None
    clock.advance(60)
    await ingestion.run_cycle()
    assert blockers(engine.active()[0]) == [BlockerCode.COST_DATA_UNAVAILABLE]
    cost_store(engine).fail = False
    clock.advance(60)
    await ingestion.run_cycle()
    assert engine.active()[0].evaluation.net_profit is not None


async def test_stale_and_ended_results_are_shown_without_a_net_figure() -> None:
    provider, ingestion, engine, repository, clock = build(cost=verified_book())
    profitable_market(provider)
    await ingestion.run_cycle()
    (first,) = engine.active()
    clock.advance(400)
    await engine.costs.refresh()
    stale = engine.find(first.id)
    assert stale is not None
    assert blockers(stale) == [BlockerCode.DATA_NOT_FRESH]

    provider.script[(SELL, MTN)] = []
    await ingestion.run_cycle()
    ended = repository.rows[first.id]
    assert not ended.state.is_open
    assert ended.evaluation.net_profit is not None  # the record keeps what was projected then
    assert BlockerCode.NOT_CURRENT in blockers(engine.present(ended))
    # A row another process left open is not trusted either.
    foreign = first.model_copy(update={"id": "00000000-0000-0000-0000-00000000ffff"})
    assert BlockerCode.NOT_CURRENT in blockers(engine.present(foreign))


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


async def test_start_closes_previous_runs_and_the_costs_in_use_are_recorded_once() -> None:
    provider, ingestion, engine, repository, clock = build(cost=verified_book())
    await engine.start()
    assert repository.closed == [EndReason.ENGINE_RESTARTED]
    assert engine.state.restarted_closed == 2
    assert cost_store(engine).loads == 1
    profitable_market(provider)
    for _ in range(2):
        await ingestion.run_cycle()
        clock.advance(60)
    assert repository.profiles == [engine.costs.current().fingerprint]


async def test_counterparty_threshold_filters_and_status_reports() -> None:
    provider, ingestion, engine, _, _ = build(
        thresholds=Thresholds(min_counterparty_score=Decimal("0.99"))
    )
    profitable_market(provider)
    await ingestion.run_cycle()
    assert engine.active() == []  # 0.5*0.98 + 0.3*0.99 + 0.2 = 0.987 < 0.99
    status = engine_status(engine)
    assert status.costs.ready_rail_pairs == 0
    assert status.costs.total_rail_pairs == 4
    assert status.costs.settlement_profile_version is None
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


async def test_closing_the_previous_run_is_retried_before_the_first_write() -> None:
    provider, ingestion, engine, repository, clock = build()
    profitable_market(provider)
    repository.close_fails = True
    await engine.start()
    await ingestion.run_cycle()
    assert repository.closed == []
    assert repository.writes == []  # nothing is stored while old rows may still be open
    assert engine.state.last_flush_failed
    assert engine.pending_writes == 1

    repository.close_fails = False
    clock.advance(60)
    await ingestion.run_cycle()
    clock.advance(60)
    await ingestion.run_cycle()
    assert repository.closed == [EndReason.ENGINE_RESTARTED]  # exactly once
    assert len(repository.rows) == 1
    assert not engine.state.last_flush_failed


async def test_retention_runs_hourly_even_when_nothing_changes() -> None:
    _, ingestion, engine, repository, clock = build()
    await ingestion.run_cycle()  # an empty market: nothing to write
    assert repository.writes == []
    assert len(repository.purges) == 1
    clock.advance(1800)
    await engine.flush()
    assert len(repository.purges) == 1
    clock.advance(1800)
    await engine.flush()
    assert len(repository.purges) == 2


async def test_an_ended_opportunity_is_never_shown_open_while_its_write_waits() -> None:
    provider, ingestion, engine, repository, clock = build(flush_interval=900)
    profitable_market(provider)
    await ingestion.run_cycle()
    (first,) = engine.active()
    profitable_market(provider, sell_price="3690")
    clock.advance(60)
    await ingestion.run_cycle()
    stored = repository.rows[first.id]
    assert stored.state.is_open  # storage lags behind the engine
    found = engine.find(first.id)
    assert found is not None
    assert found.state is OpportunityState.INVALIDATED
    assert engine.present(stored).state is OpportunityState.INVALIDATED


async def test_newer_snapshots_do_not_refresh_an_old_evaluation() -> None:
    provider, ingestion, engine, _, clock = build(cost=verified_book())
    profitable_market(provider)
    await ingestion.run_cycle()
    old = dict(engine.state.open)
    clock.advance(400)  # beyond the stale threshold
    await ingestion.run_cycle()
    engine.state.open = old  # new snapshots have arrived, the engine has not evaluated them yet
    assert engine.active() == []
    (item,) = old.values()
    assert BlockerCode.DATA_NOT_FRESH in blockers(engine.present(item))


async def test_every_cost_set_behind_a_stored_result_is_recorded() -> None:
    provider, ingestion, engine, repository, clock = build(cost=verified_book())
    profitable_market(provider)
    repository.fail = True
    await ingestion.run_cycle()
    first = engine.costs.current().fingerprint
    versions = [approved(t, 2) if t.key == MTN_SEND else approved(t) for t in tariffs()]
    cost_store(engine).book = book(versions, [approved(settlement())])
    clock.advance(60)
    await ingestion.run_cycle()
    second = engine.costs.current().fingerprint
    assert first != second
    repository.fail = False
    await engine.flush()
    assert repository.profiles == [first, second]


async def test_current_merchants_use_fresh_slices_and_the_newest_statistics() -> None:
    provider, ingestion, engine, _, clock = build()

    def listing(method: str, orders: int) -> MarketAdvertisement:
        item = market_ad(f"ad-{method}", BUY, "3700", method, nickname="same-trader")
        statistics = item.merchant.model_copy(update={"month_order_count": orders})
        return item.model_copy(update={"merchant": statistics})

    provider.script = {(BUY, MTN): [listing(MTN, 100)], (BUY, AIRTEL): [listing(AIRTEL, 100)]}
    await ingestion.run_cycle()
    # MTN refreshes, Airtel keeps its older (still fresh) snapshot.
    clock.advance(60)
    provider.script[(BUY, MTN)] = [listing(MTN, 105)]
    mtn_only = next(s for s in ingestion.latest() if s.query.payment_method_id == AIRTEL)
    kept = mtn_only.last_ok
    await ingestion.run_cycle()
    mtn_only.last_ok = kept
    (merchant,) = current_merchants(engine)
    assert merchant.month_order_count == 105
    assert merchant.listings == 2

    clock.advance(400)
    assert current_merchants(engine) == []
