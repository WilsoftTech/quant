"""Phase 06 storage against an isolated PostgreSQL test database (name ending in _test).

Skipped without TEST_DATABASE_URL. Reuses the migrated-database fixtures of test_database.py.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.database.session import Database
from app.domain.ingestion import SnapshotRecord
from app.domain.profitability import ResolvedCosts
from app.domain.provider import DataMode
from app.domain.simulation import TradeOutcome
from app.domain.strategy import ExecutionAssumptions, RunKind
from app.services.ingestion.repository import IngestionRepository
from app.services.simulation.backtest import BacktestRequest, run_and_store, verify
from app.services.simulation.paper import PaperConfig, PaperTradingService
from app.services.simulation.repository import (
    SimulationRepository,
    SimulationStoreError,
    SnapshotStream,
)
from tests.conftest import client_for, make_settings
from tests.cost_helpers import T0, verified_book
from tests.opportunity_helpers import PAIR
from tests.simulation_helpers import STALE_AFTER, recorded, strategy
from tests.test_database import migrated, test_database_url  # noqa: F401 - pytest fixtures

pytestmark = pytest.mark.database
D = Decimal


@pytest.fixture
def repository(migrated: Database) -> Iterator[SimulationRepository]:  # noqa: F811
    def clean() -> None:
        with migrated.transaction() as session:
            session.execute(text("DELETE FROM simulation_runs"))
            session.execute(
                text("ALTER TABLE strategies DISABLE TRIGGER trg_strategies_append_only")
            )
            session.execute(text("DELETE FROM strategies"))
            session.execute(
                text("ALTER TABLE strategies ENABLE TRIGGER trg_strategies_append_only")
            )
            session.execute(text("DELETE FROM market_snapshots"))

    clean()
    yield SimulationRepository(migrated)
    clean()


def store_market(db: Database, minutes: int = 120) -> list[SnapshotRecord]:
    records = recorded(minutes=minutes)
    IngestionRepository(db).insert_snapshots(records)
    return records


def request(repository: SimulationRepository, **overrides: object) -> BacktestRequest:
    repository.add_strategy(strategy(), created_by="Tester", now=T0)
    stored = repository.strategy("test-strategy")
    assert stored is not None
    values: dict[str, object] = {
        "strategy": stored,
        "since": T0,
        "until": T0 + timedelta(minutes=120),
        "seed": 3,
        "assumptions": ExecutionAssumptions.conservative(),
        "stale_after_seconds": STALE_AFTER,
        "created_by": "Tester",
        "sensitivity": False,
    }
    return BacktestRequest(**{**values, **overrides})  # type: ignore[arg-type]


def test_strategies_are_versioned_and_append_only(repository: SimulationRepository) -> None:
    first = repository.add_strategy(strategy(), created_by="Tester", now=T0)
    again = repository.add_strategy(strategy(), created_by="Tester", now=T0)
    changed = repository.add_strategy(strategy(cooldown_seconds=60), created_by="Tester", now=T0)
    assert (first.version, first.created) == (1, True)
    assert (again.version, again.created) == (1, False)
    assert (changed.version, changed.created) == (2, True)
    latest = repository.strategy("test-strategy")
    assert latest is not None
    assert latest.version.version == 2
    assert latest.version.content.cooldown_seconds == 60
    one = repository.strategy("test-strategy", 1)
    assert one is not None
    assert one.version.content == strategy()
    assert repository.strategy("unknown") is None
    assert [s.version.label for s in repository.strategies()] == [
        "test-strategy v1",
        "test-strategy v2",
    ]
    with pytest.raises(SimulationStoreError):
        repository.add_strategy(strategy(), created_by=" ", now=T0)
    with pytest.raises(DBAPIError), repository._db.transaction() as session:
        session.execute(text("UPDATE strategies SET description = 'changed'"))


def test_snapshots_stream_back_exactly(
    repository: SimulationRepository,
    migrated: Database,  # noqa: F811
) -> None:
    records = store_market(migrated, minutes=10)
    stream = SnapshotStream()
    read = list(
        repository.snapshots(
            provider_id="binance",
            pair=PAIR,
            since=T0,
            until=T0 + timedelta(minutes=9),
            stream=stream,
        )
    )
    assert read == records
    assert stream.read == len(records)
    with migrated.transaction() as session:
        session.execute(
            text(
                "DELETE FROM advertisement_snapshots WHERE snapshot_id IN (SELECT id FROM "
                "market_snapshots WHERE observed_at < :cut)"
            ),
            {"cut": T0 + timedelta(minutes=2)},
        )
    stream = SnapshotStream()
    later = list(
        repository.snapshots(
            provider_id="binance",
            pair=PAIR,
            since=T0,
            until=T0 + timedelta(minutes=9),
            stream=stream,
        )
    )
    assert later == records[4:]
    assert stream.skipped_without_ads == 4


def test_backtest_is_stored_and_reproduced_from_its_recorded_inputs(
    repository: SimulationRepository,
    migrated: Database,  # noqa: F811
) -> None:
    store_market(migrated, minutes=180)
    book = verified_book()
    report = run_and_store(
        repository,
        book,
        request(repository, until=T0 + timedelta(minutes=180), sensitivity=True),
        timezone="Africa/Kampala",
        now=lambda: T0 + timedelta(hours=5),
    )
    run = repository.get_run(report.public_id)
    assert run is not None
    assert (run.kind, run.status, run.source_data_mode) == (
        RunKind.BACKTEST,
        "COMPLETED",
        DataMode.LIVE,
    )
    assert run.metrics == report.metrics
    assert run.results_sha256 == report.outcome.results_sha256
    assert run.sensitivity is not None
    assert {s.name for s in run.sensitivity} >= {"frictionless", "base", "latency_2x"}
    stored = repository.run_trades(report.public_id)
    assert tuple(stored) == report.outcome.trades
    assert report.metrics.filled > 0

    check = verify(repository, book, run, timezone="Africa/Kampala")
    assert check.reproduced
    assert check.costs_match

    # A changed input is detected: one snapshot fewer.
    with migrated.transaction() as session:
        session.execute(
            text("DELETE FROM market_snapshots WHERE observed_at = :at"),
            {"at": T0 + timedelta(minutes=30)},
        )
    changed = verify(repository, book, run, timezone="Africa/Kampala")
    assert not changed.inputs_match


def test_only_paper_rows_can_be_stored(
    repository: SimulationRepository,
    migrated: Database,  # noqa: F811
) -> None:
    store_market(migrated, minutes=60)
    report = run_and_store(
        repository,
        verified_book(),
        request(repository, until=T0 + timedelta(minutes=60)),
        timezone="Africa/Kampala",
        now=lambda: T0 + timedelta(hours=2),
    )
    with pytest.raises(IntegrityError), migrated.transaction() as session:
        session.execute(text("UPDATE simulation_runs SET result_mode = 'LIVE'"))
    with pytest.raises(IntegrityError), migrated.transaction() as session:
        session.execute(text("UPDATE paper_trades SET result_mode = 'LIVE'"))
    with pytest.raises(IntegrityError), migrated.transaction() as session:
        session.execute(
            text("UPDATE paper_trades SET net_profit = NULL WHERE outcome = 'COMPLETED'")
        )
    # Money columns are NUMERIC: stored figures equal the domain's exactly.
    with migrated.transaction() as session:
        stored = session.execute(
            text(
                "SELECT net_profit FROM paper_trades WHERE outcome = 'COMPLETED' ORDER BY sequence"
            )
        ).scalars()
        nets = list(stored)
    expected = [t.net_profit for t in report.outcome.trades if t.outcome is TradeOutcome.COMPLETED]
    assert nets == expected


def test_retention_purges_finished_runs_and_their_trades(
    repository: SimulationRepository,
    migrated: Database,  # noqa: F811
) -> None:
    store_market(migrated, minutes=60)
    report = run_and_store(
        repository,
        verified_book(),
        request(repository, until=T0 + timedelta(minutes=60)),
        timezone="Africa/Kampala",
        now=lambda: T0 + timedelta(hours=2),
    )
    assert repository.purge(T0) == 0
    assert repository.purge(T0 + timedelta(days=1)) == 1
    assert repository.get_run(report.public_id) is None
    with migrated.transaction() as session:
        assert session.execute(text("SELECT count(*) FROM paper_trades")).scalar_one() == 0


# --- the forward runner -------------------------------------------------------------------


@dataclass
class _QueryState:
    last_ok: SnapshotRecord | None


@dataclass
class FakeIngestion:
    """The parts of IngestionService the paper runner uses."""

    provider_id: str = "binance"
    data_mode: DataMode = DataMode.LIVE
    states: list[_QueryState] = field(default_factory=list)

    def latest(self) -> list[_QueryState]:
        return self.states


class FakeCosts:
    def __init__(self) -> None:
        self.resolved = ResolvedCosts(verified_book(), T0.date())

    async def refresh_if_due(self) -> None:
        return None

    def current(self) -> ResolvedCosts:
        return self.resolved


@pytest.mark.anyio
async def test_paper_runner_records_a_forward_run(
    repository: SimulationRepository,
    migrated: Database,  # noqa: F811
) -> None:
    repository.add_strategy(strategy(), created_by="Tester", now=T0)
    clock = {"now": T0}
    ingestion = FakeIngestion()
    config = PaperConfig(
        enabled=True,
        strategy_key="test-strategy",
        strategy_version=None,
        seed=1,
        assumptions_file=None,
        stale_after_seconds=STALE_AFTER,
        flush_interval_seconds=0,
        retention_days=180,
    )

    def runner() -> PaperTradingService:
        return PaperTradingService(
            config=config,
            ingestion=ingestion,  # type: ignore[arg-type]
            costs=FakeCosts(),  # type: ignore[arg-type]
            repository=repository,
            clock=lambda: clock["now"],
        )

    first = runner()
    await first.start()
    assert first.active
    previous_run = first.state.run_id
    service = runner()  # a restart: the previous run is closed
    await service.start()
    previous = repository.get_run(previous_run or "")
    assert previous is not None
    assert (previous.status, previous.end_reason) == ("STOPPED", "ENGINE_RESTARTED")

    records = recorded(minutes=90)
    by_minute: dict[datetime, list[SnapshotRecord]] = {}
    for record in records:
        by_minute.setdefault(record.observed_at, []).append(record)
    for moment, batch in by_minute.items():
        clock["now"] = moment
        ingestion.states = [_QueryState(r) for r in batch]
        await service.on_cycle()
    run_id = service.state.run_id
    assert run_id is not None
    assert service.state.trades_total > 0
    assert service.pending_writes == 0
    await service.stop()
    run = repository.get_run(run_id)
    assert run is not None
    assert (run.kind, run.status) == (RunKind.PAPER, "STOPPED")
    assert run.metrics is not None
    assert run.metrics.trades == len(repository.run_trades(run_id))
    assert run.snapshots == len(records)
    assert run.inputs_sha256 is not None


@pytest.mark.anyio
async def test_paper_runner_reports_a_missing_strategy(
    repository: SimulationRepository,
) -> None:
    service = PaperTradingService(
        config=PaperConfig(True, "unknown-strategy", None, 1, None, STALE_AFTER, 0, 180),
        ingestion=FakeIngestion(),  # type: ignore[arg-type]
        costs=FakeCosts(),  # type: ignore[arg-type]
        repository=repository,
    )
    await service.start()
    assert not service.active
    assert service.state.problem == "STRATEGY_NOT_FOUND"


# --- API ----------------------------------------------------------------------------------


def test_simulation_api_reads_runs_and_trades(
    repository: SimulationRepository,
    migrated: Database,  # noqa: F811
    test_database_url: str,  # noqa: F811
) -> None:
    store_market(migrated, minutes=60)
    report = run_and_store(
        repository,
        verified_book(),
        request(repository, until=T0 + timedelta(minutes=60), sensitivity=True),
        timezone="Africa/Kampala",
        now=lambda: T0 + timedelta(hours=2),
    )
    settings = make_settings(database_url=test_database_url)
    with client_for(settings) as client:
        runs = client.get("/api/v1/simulation/runs").json()
        assert [r["id"] for r in runs["data"]] == [report.public_id]
        summary = runs["data"][0]
        assert summary["result_mode"] == "PAPER"
        assert summary["source_data_mode"] == "LIVE"
        assert summary["net_profit"] == format(report.metrics.net_profit, "f")
        assert client.get("/api/v1/simulation/runs?kind=PAPER").json()["data"] == []

        detail = client.get(f"/api/v1/simulation/runs/{report.public_id}")
        assert detail.status_code == 200
        body = detail.json()
        assert body["meta"]["data_mode"] == "LIVE"
        data = body["data"]
        assert data["metrics_final"] is True
        assert data["metrics"]["result_mode"] == "PAPER"
        assert len(data["sensitivity"]) == 8
        assert data["equity"]
        assert any("Past results" in line for line in data["limitations"])
        assert isinstance(data["metrics"]["net_profit"], str)

        cycles = client.get(f"/api/v1/simulation/runs/{report.public_id}/cycles?limit=2").json()
        assert cycles["data"]["total"] == len(report.outcome.trades)
        assert len(cycles["data"]["cycles"]) == 2
        assert cycles["data"]["cycles"][0]["result_mode"] == "PAPER"

        strategies = client.get("/api/v1/simulation/strategies").json()["data"]
        assert [s["key"] for s in strategies] == ["test-strategy"]

        missing = client.get("/api/v1/simulation/runs/00000000-0000-4000-8000-000000000009")
        assert missing.status_code == 404


# --- the operator CLI --------------------------------------------------------------------------


def test_cli_imports_runs_shows_and_verifies(
    repository: SimulationRepository,
    migrated: Database,  # noqa: F811
    test_database_url: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts import simulation

    settings = make_settings(database_url=test_database_url)
    monkeypatch.setattr(simulation, "get_settings", lambda: settings)
    store_market(migrated, minutes=60)
    example = str(Path(__file__).resolve().parents[1] / "strategies" / "example.toml")
    assert simulation.run(["strategy", "import", example, "--by", "Tester"]) == 0
    assert "mtn-same-rail-example v1" in capsys.readouterr().out
    assert simulation.run(["strategy", "import", example, "--by", "Tester"]) == 0
    assert "unchanged" in capsys.readouterr().out
    assert simulation.run(["strategy", "list"]) == 0
    assert simulation.run(["strategy", "show", "mtn-same-rail-example"]) == 0
    assert simulation.run(["strategy", "show", "unknown"]) == 1

    window = ["--from", T0.isoformat(), "--to", (T0 + timedelta(minutes=60)).isoformat()]
    assert simulation.run(["backtest", "mtn-same-rail-example", *window, "--by", "Tester"]) == 0
    out = capsys.readouterr().out
    assert "PAPER" in out
    assert "sensitivity" in out
    # The database holds no verified tariffs: the gate blocks every cycle, and the run says so.
    assert "No verified settlement profile" in out
    (run,) = repository.list_runs(kind=RunKind.BACKTEST, limit=5)
    assert run.trades == 0
    assert simulation.run(["runs"]) == 0
    assert simulation.run(["show", run.public_id]) == 0
    assert simulation.run(["verify", run.public_id]) == 0
    assert "inputs  reproduced" in capsys.readouterr().out
    assert simulation.run(["backtest", "unknown", *window, "--by", "Tester"]) == 1
    naive = ["--from", "2026-12-20T00:00:00"]
    with pytest.raises(SystemExit):
        simulation.run(["backtest", "mtn-same-rail-example", *naive, "--by", "Tester"])
