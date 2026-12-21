"""Opportunity storage against an isolated PostgreSQL test database (name ending in _test).

Skipped without TEST_DATABASE_URL. Reuses the migrated-database fixtures of test_database.py.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.database.session import Database
from app.domain.ingestion import pseudonymize_advertiser
from app.domain.opportunity_lifecycle import EndReason, OpportunityState, TrackedOpportunity
from app.domain.provider import DataMode, FreshnessState
from app.services.ingestion.repository import IngestionRepository
from app.services.opportunities.repository import OpportunityRepository
from tests.conftest import client_for, make_settings
from tests.cost_helpers import T0, no_costs, verified_costs
from tests.opportunity_helpers import ad, buy_leg, sell_leg
from tests.test_database import (  # noqa: F401 - pytest fixtures
    KEY,
    OBSERVED,
    migrated,
    ok_snapshot,
    test_database_url,
)
from tests.test_ingestion_service import fixture_handler

pytestmark = pytest.mark.database

ID_1 = "00000000-0000-4000-8000-000000000001"
ID_2 = "00000000-0000-4000-8000-000000000002"


@pytest.fixture
def repository(migrated: Database) -> Iterator[OpportunityRepository]:  # noqa: F811
    def clean() -> None:
        with migrated.transaction() as session:
            session.execute(text("DELETE FROM opportunities"))
            session.execute(text("DELETE FROM cost_profiles"))
            session.execute(text("DELETE FROM market_snapshots"))

    clean()
    yield OpportunityRepository(migrated)
    clean()


def tracked(public_id: str = ID_1, *, cost: bool = True) -> TrackedOpportunity:
    from app.domain.opportunity import evaluate_cycle
    from tests.opportunity_helpers import PAIR

    evaluation = evaluate_cycle(
        buy_leg(ad("b1", price="3700.37", key="b" * 32)),
        sell_leg(ad("s1", price="3760.41", available="800", max_limit="300", key="c" * 32)),
        pair=PAIR,
        provider_id="binance",
        data_mode=DataMode.LIVE,
        freshness=FreshnessState.LIVE,
        costs=verified_costs() if cost else no_costs(),
    )
    assert evaluation is not None
    return TrackedOpportunity(
        id=public_id,
        state=OpportunityState.DETECTED,
        evaluation=evaluation,
        detected_at=T0,
        last_evaluated_at=T0,
    )


def test_opportunities_round_trip_exactly(repository: OpportunityRepository) -> None:
    item = tracked()
    assert repository.upsert([item]) == 1
    stored = repository.get(ID_1)
    assert stored == item  # every Decimal, leg and cost line survives exactly

    later = T0 + timedelta(seconds=78)
    active = item.model_copy(
        update={"state": OpportunityState.ACTIVE, "activated_at": later, "evaluations": 2}
    )
    repository.upsert([active, tracked(ID_2, cost=False)])
    assert repository.get(ID_1) == active
    gross_only = repository.get(ID_2)
    assert gross_only is not None
    assert gross_only.evaluation.net_profit is None
    assert {t.id for t in repository.list_recent(open_only=True, limit=10)} == {ID_1, ID_2}
    assert repository.get("00000000-0000-4000-8000-00000000ffff") is None

    with repository._db.transaction() as session:  # NUMERIC, not float
        row = session.execute(
            text(
                "SELECT fiat_paid, net_profit, net_return_ratio FROM opportunities "
                "WHERE public_id = :id"
            ),
            {"id": ID_1},
        ).one()
    assert row[0] == item.evaluation.fiat_paid
    assert row[1] == item.evaluation.net_profit
    assert isinstance(row[2], Decimal)


def test_close_open_and_retention(repository: OpportunityRepository) -> None:
    repository.upsert([tracked(ID_1), tracked(ID_2)])
    now = T0 + timedelta(hours=1)
    assert repository.close_open(now, EndReason.ENGINE_RESTARTED) == 2
    closed = repository.get(ID_1)
    assert closed is not None
    assert closed.state is OpportunityState.EXPIRED
    assert closed.end_reason is EndReason.ENGINE_RESTARTED
    assert repository.list_recent(open_only=True, limit=10) == []
    assert repository.purge(T0) == 0  # ended after the cutoff: kept
    assert repository.purge(now + timedelta(seconds=1)) == 2
    assert repository.list_recent(open_only=False, limit=10) == []


def test_constraints_guard_profitability_and_lifecycle(repository: OpportunityRepository) -> None:
    repository.upsert([tracked()])
    for statement in (
        "UPDATE opportunities SET net_profit = NULL",  # NET_PROFITABLE needs a net profit
        "UPDATE opportunities SET ended_at = detected_at",  # an open one has not ended
        "UPDATE opportunities SET sell_price = buy_price",  # no spread, no opportunity
        "UPDATE opportunities SET state = 'OPEN'",
    ):
        with pytest.raises(IntegrityError), repository._db.transaction() as session:
            session.execute(text(statement))


def test_cost_profiles_are_recorded_once(repository: OpportunityRepository) -> None:
    assert repository.record_cost_profile(verified_costs(), T0) is True
    assert repository.record_cost_profile(verified_costs(), T0 + timedelta(hours=1)) is False
    with pytest.raises(ValueError, match="approved"):
        repository.record_cost_profile(no_costs(), T0)


def test_merchant_history_aggregates_pseudonymous_observations(
    repository: OpportunityRepository,
    migrated: Database,  # noqa: F811
) -> None:
    snapshots = IngestionRepository(migrated)
    snapshots.insert_snapshots(
        [
            ok_snapshot(OBSERVED, "4313.00", "4314.85"),
            ok_snapshot(OBSERVED + timedelta(days=1), "4313.00"),
        ]
    )
    key = pseudonymize_advertiser(KEY, "binance", "nick-4313.00")
    history = repository.merchant_history(key, provider_id="binance", data_mode=DataMode.LIVE)
    assert history is not None
    assert history.ad_observations == 2
    assert history.snapshots == 2
    assert history.days_observed == 2
    assert history.first_seen_at == OBSERVED
    assert history.directions == ("USER_BUYS_ASSET",)
    assert history.payment_method_ids == ("MTNMobileMoney",)
    assert history.month_completion_ratio == Decimal("0.978")
    for other_key, provider, mode in (
        ("f" * 32, "binance", DataMode.LIVE),
        (key, "binance", DataMode.MOCK),  # simulated and live history never mix
        (key, "mock", DataMode.LIVE),
    ):
        found = repository.merchant_history(other_key, provider_id=provider, data_mode=mode)
        assert found is None


def test_opportunities_end_to_end_with_recorded_binance_data(
    repository: OpportunityRepository,
    test_database_url: str,  # noqa: F811
) -> None:
    """Real Binance adapter on recorded responses: the recorded market has a positive spread
    (best ask 4,313.00, bids up to 4,345.12), so the engine reports gross-only cycles."""

    requests: list[httpx.Request] = []
    settings = make_settings(
        database_url=test_database_url,
        market_data_provider="binance",
        binance_enabled=True,
        mock_data_enabled=False,
        ingestion_enabled=True,
        ingestion_interval_seconds=30,
        ingestion_request_spacing_seconds=0.5,
        advertiser_pseudonym_key="end-to-end-pseudonym-key-0123456789",
    )
    with client_for(settings, httpx.MockTransport(fixture_handler(requests))) as client:
        deadline = time.monotonic() + 30
        engine: dict[str, object] = {}
        while time.monotonic() < deadline:
            engine = client.get("/api/v1/opportunities/engine").json()["data"]
            if int(str(engine["evaluations"])) >= 1:
                break
            time.sleep(0.2)
        assert engine["enabled"] is True
        assert engine["fresh_slices"] == 6

        body = client.get("/api/v1/opportunities").json()
        assert body["meta"]["data_mode"] == "LIVE"
        opportunities = body["data"]
        assert opportunities, "the recorded market has a positive spread"
        first = opportunities[0]
        assert first["profitability"] == "GROSS_ONLY"  # nothing is verified
        assert first["projection"] is None
        assert first["gate"]["status"] == "BLOCKED"
        assert first["gate"]["blockers"][0]["code"] == "PROFILE_MISSING"
        assert first["freshness"]["state"] == "LIVE"
        buy_price = Decimal(first["buy"]["advertisement"]["price"])
        sell_price = Decimal(first["sell"]["advertisement"]["price"])
        assert buy_price in {
            Decimal("4313.0"),
            Decimal("4313.98"),
            Decimal("4313.99"),
            Decimal("4314.0"),
        }
        assert sell_price > buy_price
        # Ranked by profit: the largest executable size wins, not merely the lowest ask.
        assert Decimal(first["gross_profit"]) >= max(
            Decimal(o["gross_profit"]) for o in opportunities
        )
        assert "LIMIT_UNIT_UNVERIFIED" in first["warnings"]
        assert "advertiser_1_01" not in client.get("/api/v1/opportunities").text

        detail = client.get(f"/api/v1/opportunities/{first['id']}").json()["data"]
        assert detail["id"] == first["id"]
        # The evaluation is visible before its write finishes, so wait for the stored row.
        stored: set[str] = set()
        while first["id"] not in stored and time.monotonic() < deadline:
            time.sleep(0.1)
            history = client.get("/api/v1/opportunities", params={"state": "all"}).json()["data"]
            stored = {o["id"] for o in history}
        assert first["id"] in stored

        merchants = client.get("/api/v1/merchants").json()["data"]
        assert merchants
        assert all("nick" not in m["advertiser_key"] for m in merchants)
        key = first["buy"]["advertisement"]["advertiser_key"]
        merchant = client.get(f"/api/v1/merchants/{key}").json()["data"]
        assert merchant["advertiser_key"] == key
        assert merchant["ad_observations"] >= 1
    assert all(r.method == "GET" for r in requests)
